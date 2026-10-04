"""OracleDriver: a privileged scripted player used to VALIDATE the simulator.

It decides with ground truth (it reads SimWorld internals freely) but ACTS ONLY through
the Body API (look, move, attack, use, select_slot, GUI clicks, recipe book, chords), so
every mechanic in its loop is the same one an agent's skills would drive. It exists to
prove that scenarios and whole worlds are completable through the body, and to provide a
reference baseline for end-to-end tests. It is never part of the agent: skills must not
import it (it lives in ``rsg.bodies.sim``, which the agent may not import in ruleset runs).
"""

import math
from typing import Any, Callable

from rsg.core.body import KeyState, LookMode, MouseButton
from rsg.core.units import Dimension, Vec3, facing_to, wrap_degrees, yaw_to

from .physics import AABB, has_collision, raycast_blocks
from .world import SimWorld

__all__ = [
    "OracleDriver",
    "OracleFailure",
    "booth_barter",
    "bridge_west_to_island",
    "build_cell",
    "cast_portal_two_buckets",
    "enter_pillar_ring",
    "fight_perched_dragon",
    "portal_scaffold",
    "rebank_irreplaceables",
    "recover_death_items",
    "spawner_bunker",
    "staircase_up_west",
    "throw_eye_and_read",
    "triangulate_and_dig",
    "tunnel_up",
    "two_ray",
]


class OracleFailure(RuntimeError):
    """The scripted driver could not complete a step (a validation failure, with context)."""


class OracleDriver:
    def __init__(self, body: Any, world: SimWorld) -> None:
        self.b = body
        self.w = world
        self.log: list[str] = []

    # ------------------------------------------------------------------------------------------------------------
    # basics
    # ------------------------------------------------------------------------------------------------------------
    @property
    def p(self) -> Any:
        return self.w.player

    @property
    def inv(self) -> Any:
        return self.w.player.inventory

    def note(self, msg: str) -> None:
        self.log.append(f"[{self.w.tick}] {msg}")

    def store(self) -> Any:
        return self.w.store(self.p.dim)

    def block(self, x: int, y: int, z: int) -> str:
        return self.w.block_name(self.p.dim, x, y, z)

    def solid(self, x: int, y: int, z: int) -> bool:
        return self.w.blocks.SOLID[self.store().get(x, y, z)]

    def count(self, item: str, variant: str | None = None) -> int:
        return self.inv.count(item, variant)

    async def look_at(self, x: float, y: float, z: float) -> None:
        f = facing_to(Vec3(*self.p.eye()), Vec3(x, y, z))
        await self.b.look(f.yaw, f.pitch, LookMode.ABS)

    async def look(self, yaw: float, pitch: float) -> None:
        await self.b.look(yaw, pitch, LookMode.ABS)

    async def wait(self, ticks: int) -> None:
        await self.b.wait_ticks(ticks)

    async def select(self, item: str, variant: str | None = None, *, slot: int = 8) -> bool:
        inv = self.inv
        pred: Callable[[Any], bool] = lambda s: s.item == item and (variant is None or s.variant == variant)  # noqa: E731
        idx = inv.find(pred)
        if idx is None:
            return False
        if idx < 9:
            if inv.selected != idx:
                await self.b.select_slot(idx)
            return True
        await self.b.open_inventory()
        await self.b.gui_click(idx)
        await self.b.gui_click(36 + slot)
        if inv.cursor is not None:
            await self.b.gui_click(idx)
        await self.b.close_screen()
        await self.b.select_slot(slot)
        return inv.held is not None and pred(inv.held)

    async def select_tool_for(self, x: int, y: int, z: int) -> None:
        d = self.w.blocks.defs[self.store().get(x, y, z)]
        if d.tool is None:
            return
        best = None
        for s in self.inv.main:
            if s is None:
                continue
            t = self.w.items.get(s.item).tool
            if t is not None and t.kind == d.tool and (best is None or t.mining_speed > best[1]):
                best = (s.item, t.mining_speed)
        if best is not None:
            await self.select(best[0])

    # ------------------------------------------------------------------------------------------------------------
    # blocks
    # ------------------------------------------------------------------------------------------------------------
    def _visible_face(self, x: int, y: int, z: int) -> tuple[float, float, float] | None:
        """A point on a face of block (x, y, z) that the crosshair ray would hit first."""
        eye = self.p.eye()
        st = self.store()
        reg = self.w.blocks
        cands = []
        for (fx, fy, fz) in ((0, 1, 0), (0, -1, 0), (1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1)):
            if reg.SOLID[st.get(x + fx, y + fy, z + fz)] and not reg.FLUID[st.get(x + fx, y + fy, z + fz)]:
                continue
            h = reg.HEIGHT[st.get(x, y, z)] or 1.0
            pt = (x + 0.5 + fx * 0.499, y + (h / 2 if fy == 0 else (h - 0.001 if fy > 0 else 0.001)), z + 0.5 + fz * 0.499)
            if fx:
                pt = (x + (0.999 if fx > 0 else 0.001), y + h / 2, z + 0.5)
            if fz:
                pt = (x + 0.5, y + h / 2, z + (0.999 if fz > 0 else 0.001))
            cands.append((math.dist(eye, pt), pt, (fx, fy, fz)))
        cands.sort()
        for _, pt, face in cands:
            d = (pt[0] - eye[0], pt[1] - eye[1], pt[2] - eye[2])
            dist = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
            if dist > float(self.w.rules.player["block_reach"]) - 0.05:
                continue
            hit = raycast_blocks(st, eye, d, dist + 0.3, lambda b, m: b != 0 and not reg.FLUID[b])
            if hit is not None and (hit.x, hit.y, hit.z) == (x, y, z):
                return pt
        return None

    async def mine(self, x: int, y: int, z: int, *, max_hold: int = 400, _depth: int = 0) -> bool:
        st = self.store()
        reg = self.w.blocks
        if st.get(x, y, z) == 0 or reg.FLUID[st.get(x, y, z)]:
            return True
        await self.settle()
        pt = self._visible_face(x, y, z)
        if pt is None:
            if _depth >= 3:
                return False
            # clear whatever hides the block (leaves, a log, a dirt block ...) and retry
            eye = self.p.eye()
            c = (x + 0.5, y + 0.5, z + 0.5)
            d = (c[0] - eye[0], c[1] - eye[1], c[2] - eye[2])
            hit = raycast_blocks(st, eye, d, math.dist(eye, c), lambda b, m: b != 0 and not reg.FLUID[b])
            if hit is None or (hit.x, hit.y, hit.z) == (x, y, z) or reg.defs[hit.block].unbreakable:
                return False
            if not await self.mine(hit.x, hit.y, hit.z, max_hold=max_hold, _depth=_depth + 1):
                return False
            return await self.mine(x, y, z, max_hold=max_hold, _depth=_depth + 1)
        await self.select_tool_for(x, y, z)
        await self.look_at(*pt)
        hit = self.w.target_block()
        if hit is None or (hit.x, hit.y, hit.z) != (x, y, z):
            return False
        held = self.inv.held
        tool = self.w.items.get(held.item).tool if held else None
        d = self.w.blocks.defs[hit.block]
        if d.unbreakable:
            return False
        harvest, speed = self.w._harvest(d, tool)
        need = 1 if d.hardness == 0 else math.ceil(d.hardness * (30.0 if harvest else 100.0) / speed)
        if not self.p.on_ground:
            need *= 5
        await self.b.attack(min(max_hold, need + 2))
        return self.store().get(x, y, z) == 0

    def can_hit(self, e: Any) -> bool:
        """Would a swing aimed at the entity's centre connect (reach, no block in between)?"""
        from .physics import ray_aabb

        eye = self.p.eye()
        c = e.center()
        d = (c[0] - eye[0], c[1] - eye[1], c[2] - eye[2])
        n = math.sqrt(sum(v * v for v in d)) or 1.0
        t = ray_aabb(*eye, d[0] / n, d[1] / n, d[2] / n, e.box())
        if t is None or t > float(self.w.rules.player["entity_reach"]):
            return False
        reg = self.w.blocks
        blk = raycast_blocks(self.store(), eye, d, t, lambda b, m: b != 0 and not reg.FLUID[b])
        return blk is None

    async def settle(self, max_ticks: int = 20) -> None:
        """Wait until the player stands still on the ground."""
        p = self.p
        for _ in range(max_ticks):
            if p.on_ground and abs(p.vy) < 1e-9 and abs(p.vx) < 1e-3 and abs(p.vz) < 1e-3:
                return
            await self.wait(1)

    def _click_point_for(self, x: int, y: int, z: int) -> tuple[tuple[float, float, float], tuple[int, int, int], tuple[int, int, int]] | None:
        """(aim point, neighbour block, face) whose click targets cell (x, y, z)."""
        st = self.store()
        reg = self.w.blocks
        eye = self.p.eye()
        for (dx, dy, dz) in ((0, -1, 0), (1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0)):
            nx, ny, nz = x + dx, y + dy, z + dz
            nb = st.get(nx, ny, nz)
            if not reg.SOLID[nb] or reg.FLUID[nb]:
                continue
            fx, fy, fz = -dx, -dy, -dz
            h = reg.HEIGHT[nb] or 1.0
            for a, b in ((0.0, 0.0), (0.25, 0.25), (-0.25, -0.25), (0.25, -0.25), (-0.25, 0.25)):
                if fy:
                    pt = (nx + 0.5 + a, ny + (h - 0.001 if fy > 0 else 0.001), nz + 0.5 + b)
                elif fx:
                    pt = (nx + (0.999 if fx > 0 else 0.001), ny + h / 2 + a * h, nz + 0.5 + b)
                else:
                    pt = (nx + 0.5 + a, ny + h / 2 + b * h, nz + (0.999 if fz > 0 else 0.001))
                d = (pt[0] - eye[0], pt[1] - eye[1], pt[2] - eye[2])
                dist = math.sqrt(sum(v * v for v in d))
                if dist > float(self.w.rules.player["block_reach"]) - 0.05:
                    continue
                hit = raycast_blocks(st, eye, d, dist + 0.3, lambda bb, m: bb != 0 and not reg.FLUID[bb])
                if hit is not None and (hit.x, hit.y, hit.z) == (nx, ny, nz) and hit.face == (fx, fy, fz):
                    return pt, (nx, ny, nz), (fx, fy, fz)
        return None

    async def _click_into(self, x: int, y: int, z: int, item: str) -> bool:
        """Use ``item`` on the face whose adjacent cell is (x, y, z), verifying the crosshair first."""
        if not await self.select(item):
            return False
        await self.settle()
        for _ in range(3):
            c = self._click_point_for(x, y, z)
            if c is None:
                return False
            pt, nb, face = c
            await self.look_at(*pt)
            hit = self.w.target_block()
            if hit is not None and (hit.x, hit.y, hit.z) == nb and hit.face == face:
                await self.b.use(1)
                return True
        return False

    async def place(self, x: int, y: int, z: int, item: str) -> bool:
        """Place ``item`` into cell (x, y, z) by clicking a visible face of a solid neighbour."""
        st = self.store()
        reg = self.w.blocks
        if reg.SOLID[st.get(x, y, z)]:
            return False
        if not await self._click_into(x, y, z, item):
            return False
        return reg.SOLID[st.get(x, y, z)] or st.get(x, y, z) != 0

    async def bucket_into(self, x: int, y: int, z: int, item: str) -> bool:
        """Empty a filled bucket into cell (x, y, z) by clicking a neighbour face (fluids ignored)."""
        return await self._click_into(x, y, z, item)

    async def fill_bucket_at(self, x: int, y: int, z: int) -> bool:
        """Scoop the fluid source at (x, y, z), aiming where the bucket's fluid ray hits it."""
        if not await self.select("minecraft:bucket"):
            return False
        await self.settle()
        st = self.store()
        reg = self.w.blocks
        test = lambda b, m: b != 0 and (not reg.FLUID[b] or m == 0)  # noqa: E731
        reach = float(self.w.rules.player["block_reach"])
        for pt in ((x + 0.5, y + 0.95, z + 0.5), (x + 0.5, y + 0.6, z + 0.5), (x + 0.2, y + 0.9, z + 0.8), (x + 0.8, y + 0.9, z + 0.2), (x + 0.8, y + 0.9, z + 0.8), (x + 0.2, y + 0.9, z + 0.2)):
            eye = self.p.eye()
            d = (pt[0] - eye[0], pt[1] - eye[1], pt[2] - eye[2])
            hit = raycast_blocks(st, eye, d, reach, test)
            if hit is not None and (hit.x, hit.y, hit.z) == (x, y, z):
                await self.look_at(*pt)
                before = self.count("minecraft:bucket")
                await self.b.use(1)
                return self.count("minecraft:bucket") < before
        return False

    # ------------------------------------------------------------------------------------------------------------
    # movement
    # ------------------------------------------------------------------------------------------------------------
    def _danger(self, x: float, z: float, fy: int) -> str | None:
        st = self.store()
        reg = self.w.blocks
        bx, bz = math.floor(x), math.floor(z)
        for dy in (0, 1):
            if st.get(bx, fy + dy, bz) == reg.LAVA:
                return "lava"
        if reg.SOLID[st.get(bx, fy, bz)]:
            return None  # a wall or a step up, not a drop
        if not reg.SOLID[st.get(bx, fy - 1, bz)] and any(st.get(bx + dx, fy - 1, bz + dz) == reg.LAVA for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))):
            return "lava"  # a pit beside lava fills with flowing lava
        for depth in range(0, 4):
            b = st.get(bx, fy - 1 - depth, bz)
            if b == reg.LAVA:
                return "lava"
            if reg.SOLID[b] or reg.FLUID[b] == "water":
                return None
        return "drop"

    async def walk_to(self, x: float, z: float, *, tol: float = 0.35, sprint: bool = False, pitch: float = 0.0, max_steps: int = 4000, dig: bool = True, bridge: str | None = None, sneak: bool = False) -> bool:
        p = self.p
        stuck = 0
        bridge_fail = 0
        last = (p.x, p.z)
        for _ in range(max_steps):
            if not p.alive:
                return False
            dx, dz = x - p.x, z - p.z
            dist = math.hypot(dx, dz)
            if dist <= tol:
                return True
            yaw = wrap_degrees(math.degrees(math.atan2(-dx, dz)))
            await self.look(yaw, pitch)
            fx, fz = -math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
            fy = math.floor(p.y + 0.01)
            ahead = (p.x + fx * 0.9, p.z + fz * 0.9)
            danger = self._danger(*ahead, fy)
            in_water = self.w._fluid_state()[0]
            if danger is not None and not in_water and p.on_ground:
                ax, az = math.floor(ahead[0]), math.floor(ahead[1])
                if danger == "drop" and self.solid(ax, fy - 2, az) and not self.solid(ax, fy - 1, az):
                    danger = None  # a one-block step down is fine
                elif danger == "drop" and any(self.solid(ax, fy - 1 - k, az) for k in range(2, 4)):
                    danger = None  # a short drop that does not hurt
                elif danger == "drop" and p.health >= 12.0 and any(self.solid(ax, fy - 1 - k, az) for k in range(4, 6)):
                    danger = None  # a drop worth at most a heart or two (fall-damage formula) beats a detour
            if danger is not None and not in_water and bridge is not None:
                ax, az = math.floor(ahead[0]), math.floor(ahead[1])
                # the block actually carrying the player (sneaking at an edge it may not be the
                # one under the feet' centre); extend it along the travel axes, major axis first
                sups = [(sx_, sz_) for sx_ in (math.floor(p.x - 0.3), math.floor(p.x + 0.3)) for sz_ in (math.floor(p.z - 0.3), math.floor(p.z + 0.3)) if self.solid(sx_, fy - 1, sz_)]
                cells = [(ax, az)]
                if sups:
                    sx_, sz_ = min(sups, key=lambda c: math.hypot(c[0] + 0.5 - p.x, c[1] + 0.5 - p.z))
                    axes = sorted([(1 if fx > 0 else -1, 0), (0, 1 if fz > 0 else -1)], key=lambda d: -abs(fx if d[0] else fz))
                    cells += [(sx_ + dx_, sz_ + dz_) for dx_, dz_ in axes if abs(fx if dx_ else fz) > 0.05]
                placed = False
                for cx_, cz_ in cells:
                    if self.solid(cx_, fy - 1, cz_):
                        continue
                    if await self.place(cx_, fy - 1, cz_, bridge):
                        placed = True
                        break
                if not placed and not await self._edge_place(ax, fy - 1, az, bridge, yaw):
                    bridge_fail += 1
                    if bridge_fail >= 6:
                        self.note(f"walk_to could not bridge at {(round(p.x, 1), round(p.y, 1), round(p.z, 1))}")
                        return False
                else:
                    bridge_fail = 0
                continue
            if danger is not None and not in_water:
                self.note(f"walk_to stopped before {danger} at {(round(p.x, 1), round(p.z, 1))}")
                return False
            steps = max(1, min(8, int(dist / 0.21)))
            sneaking = sneak or bridge is not None  # bridging walks sneaking: the edge guard holds
            if bridge is not None:
                steps = min(steps, 4)
            keys = KeyState(forward=True, sprint=sprint and dist > 3 and not sneaking, sneak=sneaking, jump=in_water)
            await self.b.move(keys, steps)
            moved = math.hypot(p.x - last[0], p.z - last[1])
            last = (p.x, p.z)
            if moved < 0.05 * steps:
                stuck += 1
                fx_i, fz_i = math.floor(p.x + fx * 0.8), math.floor(p.z + fz * 0.8)
                fy = math.floor(p.y + 0.01)
                px_i, pz_i = math.floor(p.x), math.floor(p.z)
                step_up = self.solid(fx_i, fy, fz_i) and not self.solid(fx_i, fy + 1, fz_i)
                if step_up and dig:
                    for (cx, cy, cz) in ((fx_i, fy + 2, fz_i), (px_i, fy + 2, pz_i)):
                        if self.solid(cx, cy, cz):
                            await self.mine(cx, cy, cz)
                if step_up and not self.solid(fx_i, fy + 2, fz_i) and not self.solid(px_i, fy + 2, pz_i):
                    await self.b.move(KeyState(forward=True, jump=True), 8)
                elif dig:
                    for (cx, cy, cz) in self._blockers(fx, fz):
                        await self.mine(cx, cy, cz)
                if stuck % 6 == 5:
                    await self.b.move(KeyState(left=(stuck // 6) % 2 == 0, right=(stuck // 6) % 2 == 1, jump=True), 6)
                if stuck > 40:
                    self.note(f"walk_to stuck at {(round(p.x, 1), round(p.y, 1), round(p.z, 1))}")
                    return False
            else:
                stuck = 0
        return False

    def _blockers(self, fx: float, fz: float) -> list[tuple[int, int, int]]:
        """Solid blocks (above the floor) that the player's box would hit moving 0.6 forward."""
        p = self.p
        box = p.box().offset(fx * 0.6, 0.0, fz * 0.6)
        st = self.store()
        reg = self.w.blocks
        out = []
        for x in range(math.floor(box.minx), math.floor(box.maxx - 1e-7) + 1):
            for z in range(math.floor(box.minz), math.floor(box.maxz - 1e-7) + 1):
                for y in range(math.floor(box.miny + 0.01), math.floor(box.maxy - 1e-7) + 1):
                    b = st.get(x, y, z)
                    if reg.SOLID[b] and not reg.defs[b].unbreakable and reg.defs[b].hardness < 20.0:
                        out.append((x, y, z))  # never tunnel through obsidian: walk around it
        out.sort(key=lambda c: (-c[1], math.dist(p.eye(), (c[0] + 0.5, c[1] + 0.5, c[2] + 0.5))))
        return out

    async def _edge_place(self, x: int, y: int, z: int, item: str, yaw: float) -> bool:
        """Sneak to the edge and place against the side face of the block underfoot (bridging)."""
        p = self.p
        await self.b.move(KeyState(forward=True, sneak=True), 6)
        bx, by, bz = math.floor(p.x), math.floor(p.y - 0.01), math.floor(p.z)
        await self.b.set_keys(KeyState(sneak=True))
        ok = await self.place(x, y, z, item)
        await self.b.set_keys(KeyState())
        return ok

    async def center_on(self, x: float, z: float, *, tol: float = 0.15, max_ticks: int = 40) -> bool:
        """Shuffle (sneaking, so never off an edge) until the feet are within ``tol`` of (x, z)."""
        p = self.p
        for _ in range(max_ticks):
            dx, dz = x - p.x, z - p.z
            if math.hypot(dx, dz) <= tol:
                await self.b.set_keys(KeyState())
                return True
            await self.look(wrap_degrees(math.degrees(math.atan2(-dx, dz))), p.pitch)
            await self.b.move(KeyState(forward=True, sneak=True), 1)
        await self.b.set_keys(KeyState())
        return math.hypot(x - p.x, z - p.z) <= tol

    async def pillar_up(self, n: int, item: str) -> int:
        """Jump-place ``n`` blocks under the feet. Returns how many were placed."""
        p = self.p
        done = 0
        for _ in range(n):
            if not await self.select(item):
                break
            y0 = p.y
            bx, by, bz = math.floor(p.x), math.floor(p.y + 0.01), math.floor(p.z)
            await self.look(p.yaw, 90.0)
            await self.b.set_keys(KeyState(jump=True))
            for _ in range(10):
                await self.wait(1)
                if p.y >= y0 + 1.05:
                    break
            await self.b.set_keys(KeyState())
            await self.b.use(1)
            await self.wait(8)
            if self.solid(bx, by, bz):
                done += 1
            else:
                break
        return done

    async def descend_two_columns(self, target_y: int, *, stop_on_air: bool = True, max_steps: int = 200) -> str:
        """Safe descent: alternate between two columns, never mining the block underfoot.
        Returns "reached", "opening" (broke into an air pocket), "hazard" or "blocked"."""
        p = self.p
        x0, z0 = math.floor(p.x), math.floor(p.z)
        cols = [(x0, z0), (x0 + 1, z0)]
        cur = 0
        reg = self.w.blocks
        for _ in range(max_steps):
            fy = math.floor(p.y + 0.01)
            if fy <= target_y:
                return "reached"
            nx, nz = cols[1 - cur]
            for yy in (fy + 1, fy, fy - 1):
                b = self.store().get(nx, yy, nz)
                if b == reg.LAVA or self.store().get(nx, yy - 1, nz) == reg.LAVA:
                    return "hazard"
                if reg.SOLID[b]:
                    if not await self.mine(nx, yy, nz):
                        return "blocked"
            below = self.store().get(nx, fy - 2, nz)
            opening = not reg.SOLID[below]
            await self.walk_to(nx + 0.5, nz + 0.5, tol=0.25, dig=False)
            await self.wait(6)
            cur = 1 - cur
            if opening and stop_on_air:
                await self.wait(20)
                return "opening"
        return "blocked"

    # ------------------------------------------------------------------------------------------------------------
    # survival helpers
    # ------------------------------------------------------------------------------------------------------------
    async def eat_if_needed(self, threshold: int = 16) -> bool:
        p = self.p
        if p.hunger > threshold:
            return False
        for food in ("minecraft:cooked_beef", "minecraft:cooked_porkchop", "minecraft:bread", "minecraft:cooked_mutton", "minecraft:baked_potato", "minecraft:cooked_chicken", "minecraft:apple"):
            if self.count(food):
                await self.select(food)
                await self.b.use(int(self.w.rules.hunger["eat_ticks"]) + 2)
                return True
        return False

    async def collect_items(self, center: tuple[float, float, float], radius: float, items: set[str] | None = None, *, max_rounds: int = 40) -> int:
        """Walk over the item entities near ``center`` (nearest first); an item lying below the
        feet (under a block) is dug down to. Returns how many entities were picked up."""
        from .entities import ItemEntity

        got = 0
        tries: dict[int, int] = {}
        p = self.p
        for _ in range(max_rounds):
            cands = [e for e in self.w.entities_near(p.dim, center, radius) if isinstance(e, ItemEntity) and not e.removed and (items is None or e.stack.item in items) and tries.get(e.id, 0) < 3]
            if not cands:
                break
            e = min(cands, key=lambda e: math.hypot(e.x - p.x, e.z - p.z) + abs(e.y - p.y))
            tries[e.id] = tries.get(e.id, 0) + 1
            await self.walk_to(e.x, e.z, tol=0.4, max_steps=200)
            await self.wait(12)
            if not e.removed and e.y < p.y - 0.75 and math.hypot(e.x - p.x, e.z - p.z) < 1.2:
                fy = math.floor(p.y + 0.01)
                for y in range(fy - 1, math.floor(e.y) - 1, -1):
                    cx, cz = math.floor(e.x), math.floor(e.z)
                    if self.solid(cx, y, cz):
                        await self.mine(cx, y, cz)
                await self.walk_to(e.x, e.z, tol=0.3, max_steps=60)
                await self.wait(12)
            if e.removed:
                got += 1
        return got

    async def walk_far(self, x: float, z: float, *, tol: float = 2.0, detours: int = 4) -> bool:
        """Long walk with detours: when stuck, side-step 16 blocks (alternating sides) and retry."""
        p = self.p
        for k in range(detours + 1):
            if await self.walk_to(x, z, tol=tol, sprint=True):
                return True
            if not p.alive:
                return False
            dx, dz = x - p.x, z - p.z
            n = math.hypot(dx, dz) or 1.0
            sgn = 1.0 if k % 2 == 0 else -1.0
            await self.walk_to(p.x - dz / n * 16.0 * sgn * (1 + k // 2), p.z + dx / n * 16.0 * sgn * (1 + k // 2), tol=2.0, sprint=True, max_steps=400)
        return False

    async def respawn_if_dead(self) -> bool:
        if self.p.alive:
            return False
        await self.b.click_widget("death.respawn")
        return True


# --------------------------------------------------------------------------------------------------------------------
# set pieces
# --------------------------------------------------------------------------------------------------------------------


def portal_scaffold(w: SimWorld, x0: int, gy: int, zf: int) -> dict[str, Any]:
    """Pre-build the dirt scaffolding the cast clicks against (test set-up only).

    Frame plane z = zf, columns x0 and x0+3, bottom row at gy-1 (a trench in the floor), top
    row at gy+3. Pillars at x0-1 and x0+4 (z = zf) up to gy+4 and a lintel at gy+4 above the
    frame give faces to click; the driver stands on the floor in front (z = zf-2).
    """
    from .scenarios import _fill

    d = Dimension.OVERWORLD
    for x in (x0 - 1, x0 + 4):
        _fill(w, d, x, gy, zf, x, gy + 4, zf, "minecraft:dirt")
    _fill(w, d, x0 - 1, gy + 4, zf, x0 + 4, gy + 4, zf, "minecraft:dirt")
    return {"x0": x0, "gy": gy, "zf": zf}


async def _lava_trip(o: "OracleDriver", pool: list[tuple[int, int, int]]) -> bool:
    """Walk next to the nearest reachable lava source of ``pool`` and scoop it."""
    st = o.store()
    reg = o.w.blocks
    p = o.p
    src = sorted((c for c in pool if st.get(*c) == reg.LAVA and st.get_meta(*c) == 0), key=lambda c: math.hypot(c[0] + 0.5 - p.x, c[2] + 0.5 - p.z))
    for c in src:
        spots = []
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ax, az = c[0] + dx, c[2] + dz
            ay = c[1] + 1  # on the rim only: an emptied pool cell refills with flowing lava
            if reg.SOLID[st.get(ax, ay - 1, az)] and not reg.SOLID[st.get(ax, ay, az)] and not reg.SOLID[st.get(ax, ay + 1, az)] and st.get(ax, ay, az) != reg.LAVA:
                spots.append((math.hypot(ax + 0.5 - p.x, az + 0.5 - p.z), ax, az))
        if not spots:
            continue
        _, ax, az = min(spots)
        await o.walk_to(ax + 0.5 - (c[0] - ax) * 0.2, az + 0.5 - (c[2] - az) * 0.2, tol=0.3, dig=False)
        if await o.fill_bucket_at(*c):
            # plug the hole at once: the rest of the pool would flow into it and cut the rim
            if o.count("minecraft:cobblestone"):
                await o.place(*c, "minecraft:cobblestone")
            return True
    return False


async def cast_portal_two_buckets(o: "OracleDriver", pool: list[tuple[int, int, int]], sc: dict[str, Any]) -> bool:
    """Cast the 10-obsidian frame: per cell, pour lava, then at once pour water into a touching
    cell (the mixing rule makes obsidian before either fluid flows) and scoop the water back.
    Needs one water bucket and one empty bucket; then lights the frame with flint and steel."""
    x0, gy, zf = sc["x0"], sc["gy"], sc["zf"]
    x1, x2, x3 = x0 + 1, x0 + 2, x0 + 3
    W, L = "minecraft:water_bucket", "minecraft:lava_bucket"
    stand = lambda x: (x + 0.5, zf - 1.5)  # noqa: E731
    await o.walk_to(*stand(x1), tol=0.3, dig=False)
    for x in (x0, x1, x2, x3):
        if not await o.mine(x, gy - 1, zf):
            raise OracleFailure(f"could not dig trench cell {(x, gy - 1, zf)}")
    plan = [
        ((x1, gy - 1, zf), (x0, gy - 1, zf), x1),
        ((x2, gy - 1, zf), (x3, gy - 1, zf), x2),
        ((x0, gy, zf), (x0, gy + 1, zf), x1),
        ((x0, gy + 1, zf), (x0, gy + 2, zf), x1),
        ((x0, gy + 2, zf), (x0, gy + 3, zf), x1),
        ((x1, gy + 3, zf), (x0, gy + 3, zf), x1),
        ((x3, gy, zf), (x3, gy + 1, zf), x2),
        ((x3, gy + 1, zf), (x3, gy + 2, zf), x2),
        ((x3, gy + 2, zf), (x3, gy + 3, zf), x2),
        ((x2, gy + 3, zf), (x3, gy + 3, zf), x2),
    ]
    for cell, water, sx in plan:
        if o.count(L) == 0 and not await _lava_trip(o, pool):
            raise OracleFailure(f"lava trip failed for {cell}")
        if not await o.walk_to(*stand(sx), tol=0.3, dig=False):
            raise OracleFailure(f"could not walk back to the frame from {o.p.pos} ({o.log[-1:]})")
        if not await o.bucket_into(*cell, L):
            raise OracleFailure(f"could not pour lava into {cell} from {o.p.pos}")
        if not await o.bucket_into(*water, W):
            raise OracleFailure(f"could not pour water into {water}")
        if o.block(*cell) != "minecraft:obsidian":
            raise OracleFailure(f"cell {cell} is {o.block(*cell)}")
        if not await o.fill_bucket_at(*water):
            raise OracleFailure(f"could not scoop the water back from {water}")
    await o.wait(40)
    if not await o.select("minecraft:flint_and_steel"):
        raise OracleFailure("no lighter")
    await o.walk_to(*stand(x1), tol=0.3, dig=False)
    await o.settle()
    await o.look_at(x1 + 0.5, gy - 0.02, zf + 0.5)
    await o.b.use(1)
    return any(r.dim is Dimension.OVERWORLD for r in o.w.portals)


_SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))


async def build_cell(o: "OracleDriver", *, opening: tuple[int, int] | None, window: tuple[int, int] | None, block: str = "minecraft:cobblestone") -> bool:
    """Wall the player's cell 2 high on four sides and roof it.

    ``opening`` leaves a full 1x2 doorway on that side; ``window`` leaves only the head-height
    block open. The roof goes on by first placing one block at head+1 on a wall (jumping to see
    its top face), then clicking that block's inner face from the floor.
    """
    p = o.p
    bx, by, bz = math.floor(p.x), math.floor(p.y + 0.01), math.floor(p.z)
    await o.walk_to(bx + 0.5, bz + 0.5, tol=0.15, dig=False)
    await o.settle()
    for dx, dz in _SIDES:
        if (dx, dz) == opening:
            continue
        cx, cz = bx + dx, bz + dz
        if not o.solid(cx, by, cz):
            await o.place(cx, by, cz, block)
        if (dx, dz) != window and not o.solid(cx, by + 1, cz):
            await o.place(cx, by + 1, cz, block)
    support = next(((dx, dz) for dx, dz in _SIDES if (dx, dz) not in (opening, window) and o.solid(bx + dx, by + 1, bz + dz)), None)
    if support is None:
        return False
    sx, sz = bx + support[0], bz + support[1]
    if not o.solid(sx, by + 2, sz):
        await o.select(block)
        await o.look_at(sx + 0.5, by + 2.0 - 0.001, sz + 0.5)
        await o.b.set_keys(KeyState(jump=True))
        for _ in range(8):
            await o.wait(1)
            if p.y >= by + 1.0:
                break
        await o.look_at(sx + 0.5 - support[0] * 0.3, by + 2.0 - 0.001, sz + 0.5 - support[1] * 0.3)
        await o.b.use(1)
        await o.b.set_keys(KeyState())
        await o.wait(10)
    if not o.solid(bx, by + 2, bz):
        await o.place(bx, by + 2, bz, block)
    walls = sum(1 for dx, dz in _SIDES if o.solid(bx + dx, by, bz + dz))
    return o.solid(bx, by + 2, bz) and walls >= (3 if opening else 4)


async def booth_barter(o: "OracleDriver", group: tuple[float, float, float], *, batch: int = 4, max_rounds: int = 60) -> dict[str, Any]:
    """Booth barter: roofed 1x1 cobblestone cell with a head-height window toward the piglins,
    drop gold in small batches through the window, then break out and collect."""
    p = o.p
    gx, _, gz = group
    dx, dz = gx - p.x, gz - p.z
    window = (1 if dx > 0 else -1, 0) if abs(dx) >= abs(dz) else (0, 1 if dz > 0 else -1)
    if not await build_cell(o, opening=None, window=window):
        raise OracleFailure("could not build the booth")
    bx, by, bz = math.floor(p.x), math.floor(p.y + 0.01), math.floor(p.z)
    win = (bx + window[0] + 0.5, by + 1.5, bz + window[1] + 0.5)
    for _ in range(max_rounds):
        if o.count("minecraft:gold_ingot") == 0:
            break
        await o.select("minecraft:gold_ingot")
        await o.look_at(win[0] + window[0] * 2, by + 1.3, win[2] + window[1] * 2)
        for _ in range(batch):
            if o.inv.held is None or o.inv.held.item != "minecraft:gold_ingot":
                break
            await o.b.drop(False)
        await o.wait(int(o.w.rules.barter_examine_ticks) + 40)
    await o.wait(200)
    # break out through the window side and collect around the booth
    await o.mine(bx + window[0], by, bz + window[1])
    await o.collect_items((bx + 0.5, by, bz + 0.5), 10.0)
    return {"pearls": o.count("minecraft:ender_pearl"), "gold_left": o.count("minecraft:gold_ingot")}


async def spawner_bunker(o: "OracleDriver", spawner: tuple[int, int, int], *, rods: int = 7, max_ticks: int = 24000) -> int:
    """Walk under cover to the spawner, build a cell 1-2 blocks from it with a 1x2 doorway
    facing it, drink fire resistance if carried, then hold the shield toward the doorway and
    lower it only to hit a blaze in reach with a full-cooldown axe swing."""
    from .mobs import Blaze

    p = o.p
    sx, sy, sz = spawner
    approach = (1 if p.x < sx else -1, 0)
    await o.walk_to(sx - approach[0] * 2 + 0.5, sz + 0.5, tol=0.3, dig=True)
    if not await build_cell(o, opening=approach, window=None):
        await o.wait(20)
        if not await build_cell(o, opening=approach, window=None):
            raise OracleFailure("could not build the bunker")
    if o.count("minecraft:potion", "fire_resistance"):
        await o.select("minecraft:potion", "fire_resistance")
        await o.b.use(int(o.w.rules.hunger["eat_ticks"]) + 2)
    await o.select("minecraft:stone_axe")
    shield = o.inv.offhand is not None and o.inv.offhand.item == "minecraft:shield"
    cool = o.w.rules.ticks(o.w.rules.num("axe.stone.cooldown_s"))
    door_yaw = math.degrees(math.atan2(-(sx + 0.5 - p.x), sz + 0.5 - p.z))
    start = o.w.tick

    async def guard() -> None:
        await o.look(door_yaw, -10.0)
        await o.b.set_keys(KeyState(use=shield))

    await guard()
    home_cell = (math.floor(p.x), math.floor(p.y + 0.01), math.floor(p.z))
    door_cells = [(home_cell[0] + approach[0], home_cell[1] + dy, home_cell[2] + approach[1]) for dy in (0, 1)]
    while o.count("minecraft:blaze_rod") < rods and o.w.tick - start < max_ticks and p.alive:
        await o.wait(4)
        if p.health < 10:
            # playbook fallback: seal the cell, eat to full, reopen
            await o.b.set_keys(KeyState())
            for c in door_cells:
                await o.place(*c, "minecraft:cobblestone")
            for _ in range(80):
                if p.health >= p.max_health - 0.5:
                    break
                if p.hunger < 20:
                    await o.eat_if_needed(19)
                await o.wait(10)
            for c in reversed(door_cells):
                await o.mine(*c)
            await o.select("minecraft:stone_axe")
            await guard()
            continue
        if p.hunger <= 17:
            await o.b.set_keys(KeyState())
            await o.eat_if_needed(17)
            await o.select("minecraft:stone_axe")
            await guard()
            continue
        targets = [e for e in o.w.entities_near(p.dim, p.eye(), 3.6) if isinstance(e, Blaze) and not e.removed and o.can_hit(e)]
        if targets and p.since_swing >= cool:
            t = min(targets, key=lambda e: math.dist(e.center(), p.eye()))
            await o.b.set_keys(KeyState())
            await o.look_at(*t.center())
            hit = o.w.target_entity()
            if hit is not None and hit[0][0] is t:
                await o.b.attack(1)
            await guard()
            continue
        drops = [e for e in o.w.entities_near(p.dim, p.pos, 4.5) if getattr(e, "kind", "") == "item" and e.stack.item == "minecraft:blaze_rod" and e.pickup_delay <= 0]
        if drops:
            # step into the doorway with the shield up, let pickup range reach the rods, step back
            home = (p.x, p.z)
            door = (home[0] + approach[0] * 1.0, home[1] + approach[1] * 1.0)
            rod = min(drops, key=lambda e: math.hypot(e.x - p.x, e.z - p.z))
            await o.b.set_keys(KeyState())
            await o.walk_to(*door, tol=0.3, dig=False, max_steps=6)
            await o.walk_to(rod.x, rod.z, tol=0.6, dig=False, max_steps=8)
            await o.wait(2)
            await o.walk_to(*door, tol=0.3, dig=False, max_steps=8)
            await o.walk_to(*home, tol=0.2, dig=False, max_steps=8)
            await guard()
    await o.b.set_keys(KeyState())
    return o.count("minecraft:blaze_rod")


async def fight_perched_dragon(o: "OracleDriver", *, max_ticks: int = 30000) -> bool:
    """Axe the head of a perched dragon at full cooldown from beside the head (out of the
    breath cloud's footprint), step out of any cloud, retreat beyond breath range to eat and
    heal when low, never jump; after the death animation walk into the exit portal."""
    from .entities import AreaCloud

    w = o.w
    p = o.p
    cfg = w.rules.table("dragon")
    cool = w.rules.ticks(w.rules.num("axe.stone.cooldown_s"))
    breath_r = float(cfg["breath_radius"])
    breath_range = float(cfg["breath_range_blocks"])
    start = w.tick
    fx, fy, fz = w.end_gen.fountain
    last_tick = -1

    def stance(d: Any) -> list[tuple[float, float]]:
        hx, _, hz = d.head_pos()
        f = d.facing
        perp = (-f[1], f[0])
        out = []
        for sgn in (1.0, -1.0):
            out.append((hx - f[0] * 0.5 + perp[0] * 2.4 * sgn, hz - f[1] * 0.5 + perp[1] * 2.4 * sgn))
        out.sort(key=lambda q: math.hypot(q[0] - p.x, q[1] - p.z))
        return out

    async def escape(c: Any) -> None:
        ax, az = p.x - c.x, p.z - c.z
        base = math.atan2(az, ax) if math.hypot(ax, az) > 1e-3 else 0.0
        for k in (0, 1, -1, 2, -2, 3, -3, 4):
            ang = base + k * math.pi / 4
            tx, tz = c.x + math.cos(ang) * (c.radius + 1.6), c.z + math.sin(ang) * (c.radius + 1.6)
            if await o.walk_to(tx, tz, tol=0.5, dig=False, max_steps=12):
                return

    while w.tick - start < max_ticks and p.alive:
        d = w.dragon
        if d is None or w.dragon_killed:
            break
        if w.tick == last_tick:
            await o.wait(2)  # a refused walk or look must not spin without game time passing
        last_tick = w.tick
        clouds = [c for c in w.entities.values() if isinstance(c, AreaCloud) and not c.removed and math.hypot(c.x - p.x, c.z - p.z) <= c.radius + 1.0]
        if clouds:
            await escape(clouds[0])
            continue
        if p.health <= 8.0:
            # retreat beyond breath range, eat, wait for regeneration
            ux, uz = p.x - fx, p.z - fz
            n = math.hypot(ux, uz) or 1.0
            await o.walk_to(fx + ux / n * (breath_range + 4), fz + uz / n * (breath_range + 4), tol=1.0, dig=False, max_steps=200)
            for _ in range(40):
                if p.health >= 18.0 or not p.alive:
                    break
                if not await o.eat_if_needed(19):
                    await o.wait(20)
            continue
        await o.eat_if_needed(14)
        if d.phase == "perched":
            due = d.next_breath - d.phase_ticks
            spots = stance(d)
            hx, hy, hz = d.head_pos()
            cloud_at = (hx + d.facing[0] * 2.0, hz + d.facing[1] * 2.0)
            if math.hypot(p.x - cloud_at[0], p.z - cloud_at[1]) <= breath_r + 0.4 or math.dist(p.eye(), (hx, hy, hz)) > 3.2:
                moved = False
                for sx, sz in spots:
                    if await o.walk_to(sx, sz, tol=0.35, dig=False, max_steps=30):
                        moved = True
                        break
                if not moved and due <= 15:
                    ux, uz = p.x - cloud_at[0], p.z - cloud_at[1]
                    n = math.hypot(ux, uz) or 1.0
                    await o.walk_to(cloud_at[0] + ux / n * (breath_r + 1.5), cloud_at[1] + uz / n * (breath_r + 1.5), tol=0.5, dig=False, max_steps=20)
                continue
            if p.since_swing >= cool:
                await o.select("minecraft:stone_axe")
                await o.look_at(hx, hy, hz)
                await o.b.attack(1)
            else:
                await o.wait(max(1, min(5, cool - p.since_swing)))
        else:
            # wait in the open off the landing line, within breath range of the fountain
            # (the first vision check is reused for later perches)
            dist = math.hypot(p.x - fx, p.z - fz)
            if dist > 14 or dist < 9:
                await o.walk_to(fx + 11.5, fz + 0.5, tol=1.0, dig=False, max_steps=60)
            await o.wait(10)
    if not w.dragon_killed:
        return False
    await o.wait(int(w.rules.num("dragon.death_animation_ticks")) // 4)
    for _ in range(60):
        if p.credits_seen:
            return True
        await o.walk_to(fx + 1.5, fz + 0.5, tol=0.3, dig=False, max_steps=40)
        await o.wait(5)
    return p.credits_seen


def two_ray(p1: tuple[float, float], y1: float, p2: tuple[float, float], y2: float) -> tuple[float, float] | None:
    """The safe report's two-ray formula (F3 yaw convention), snapped to (16i + 8, 16j + 8)."""
    t1, t2 = math.radians(y1), math.radians(y2)
    den = math.sin(t2 - t1)
    if abs(den) < 1e-6:
        return None
    s = ((p2[0] - p1[0]) * math.cos(t2) + (p2[1] - p1[1]) * math.sin(t2)) / den
    x, z = p1[0] - s * math.sin(t1), p1[1] + s * math.cos(t1)
    return (math.floor(x / 16) * 16 + 8.0, math.floor(z / 16) * 16 + 8.0)


async def throw_eye_and_read(o: "OracleDriver") -> tuple[tuple[float, float], float, str] | None:
    """Throw an eye, align on the hovering eye's detection and return (position, yaw, behaviour)."""
    from rsg.core.observation import ObsChannel

    if not await o.select("minecraft:ender_eye"):
        return None
    p = o.p
    await o.look(p.yaw, -20.0)
    pos = (p.x, p.z)
    await o.b.use(1)
    best = None
    for _ in range(14):
        await o.wait(5)
        obs = await o.b.capture()
        dets = [d for d in (obs.get(ObsChannel.DETECTIONS).value or ()) if d.cls == "eye_of_ender"]
        if dets:
            best = dets[0]
            await o.look(best.world_yaw, p.pitch + (best.pitch_offset_deg or 0.0))
        elif best is None:
            await o.look(p.yaw + 60.0, -20.0)  # not in view yet: sweep around for it
    eye = obs.get(ObsChannel.EYE_TRACK).value
    behaviour = eye.behaviour.value if eye is not None else "unknown"
    if best is None:
        return None
    await o.wait(40)
    await o.collect_items((p.x, p.y, p.z), 14.0, {"minecraft:ender_eye"}, max_rounds=3)
    return pos, best.world_yaw, behaviour


async def triangulate_and_dig(o: "OracleDriver", *, baseline: float = 300.0) -> bool:
    """Two throws ~300 blocks apart across the bearing, solve, walk to the dig spot (3, 3) of the
    target chunk, confirm with a sinking eye, then descend safely into the stronghold."""
    r1 = await throw_eye_and_read(o)
    if r1 is None:
        raise OracleFailure("first eye not seen")
    (x1, z1), yaw1, _ = r1
    for turn in (90.0, -90.0):  # if one side is impassable, try the other
        side = math.radians(yaw1 + turn)
        if await o.walk_to(x1 - math.sin(side) * baseline, z1 + math.cos(side) * baseline, tol=2.0, sprint=True):
            break
        if math.hypot(o.p.x - x1, o.p.z - z1) >= baseline * 0.5:
            break  # far enough along for a usable second bearing
    r2 = await throw_eye_and_read(o)
    if r2 is None:
        raise OracleFailure("second eye not seen")
    (x2, z2), yaw2, _ = r2
    est = two_ray((x1, z1), yaw1, (x2, z2), yaw2)
    if est is None:
        raise OracleFailure("parallel throws")
    cx, cz = math.floor(est[0] / 16), math.floor(est[1] / 16)
    ox, oz = o.w.rules.stronghold_offsets["dig_at"]
    tx, tz = cx * 16 + ox + 0.5, cz * 16 + oz + 0.5
    if not await o.walk_far(tx + 8, tz + 8, tol=1.5):
        raise OracleFailure("could not reach the estimate")
    r3 = await throw_eye_and_read(o)
    if r3 is None or r3[2] != "sinking":
        raise OracleFailure(f"confirmation eye did not sink: {r3}")
    from .truth import SimTruthView

    truth = SimTruthView(o.w)
    await o.walk_to(tx, tz, tol=0.3)
    result = "blocked"
    for _ in range(6):
        # a cave is not the stronghold: keep descending (the oracle may peek at truth here)
        result = await o.descend_two_columns(0)
        o.note(f"descent: {result} at y={o.p.y:.1f}")
        if result != "opening" or truth.stronghold_room(0) is not None:
            break
    return truth.stronghold_room(0) is not None


async def enter_pillar_ring(o: "OracleDriver", *, block: str = "minecraft:cobblestone") -> bool:
    """Walk inside the pillar ring through the gap between the two pillars nearest to the
    player's bearing (never through a pillar), bridging over any void on the way."""
    p = o.p
    ring = float(o.w.rules.end_pillars["ring_radius"])
    pillars = list(o.w.end_gen.pillars)
    angs = sorted(math.atan2(q["z"], q["x"]) for q in pillars)
    mids = [((angs[i] + angs[(i + 1) % len(angs)] + (2 * math.pi if i == len(angs) - 1 else 0.0)) / 2.0) for i in range(len(angs))]
    me = math.atan2(p.z, p.x)
    mid = min(mids, key=lambda m: abs(math.remainder(m - me, 2 * math.pi)))
    outer = (ring + 7.0) * math.cos(mid), (ring + 7.0) * math.sin(mid)
    inner = (ring - 10.0) * math.cos(mid), (ring - 10.0) * math.sin(mid)
    if math.hypot(p.x, p.z) > ring + 7.5:
        await o.walk_to(*outer, tol=1.5, pitch=35.0, bridge=block)
    await o.walk_to(*inner, tol=1.5, pitch=35.0, bridge=block)
    return p.alive and math.hypot(p.x, p.z) < ring


async def bridge_west_to_island(o: "OracleDriver", *, block: str = "minecraft:cobblestone") -> bool:
    """From the End platform: sneak-bridge due west along z = 0 with the camera pitched down;
    where the bridge runs under the island's overhang, stair up through it to open sky; then
    walk inside the pillar ring between two pillars."""
    p = o.p
    ring = float(o.w.rules.end_pillars["ring_radius"])
    await o.walk_to(ring + 7.0, p.z, tol=1.0, pitch=35.0, bridge=block)
    if not p.alive:
        return False
    if math.hypot(p.x, p.z) > ring + 9.0:
        await tunnel_up(o, block=block)
    return await enter_pillar_ring(o, block=block)


async def tunnel_up(o: "OracleDriver", *, block: str = "minecraft:cobblestone", max_steps: int = 30) -> bool:
    """Tower straight up through an overhang: centre on the block, mine the cell above the
    head, jump-place underfoot; stop at open sky. Returns whether open sky was reached."""
    p = o.p
    by0 = math.floor(p.y - 0.01)
    bx, bz = math.floor(p.x), math.floor(p.z)
    if not o.solid(bx, by0, bz):  # sneaking at an edge: centre over the supporting block instead
        cands = [(x, z) for x in (bx - 1, bx, bx + 1) for z in (bz - 1, bz, bz + 1) if o.solid(x, by0, z)]
        if cands:
            bx, bz = min(cands, key=lambda c: math.hypot(c[0] + 0.5 - p.x, c[1] + 0.5 - p.z))
    await o.center_on(bx + 0.5, bz + 0.5)
    for _ in range(max_steps):
        if not p.alive:
            return False
        by = math.floor(p.y + 0.01)
        west_clear = not any(o.solid(bx - 1, y, bz) for y in range(by + 1, by + 14))
        if west_clear and not any(o.solid(bx, y, bz) for y in range(by + 2, by + 14)):
            return True
        for y in (by + 2, by + 3):
            if o.solid(bx, y, bz):
                await o.mine(bx, y, bz)
        if await o.pillar_up(1, block) == 0:
            o.note(f"tunnel_up could not pillar at {(bx, by, bz)}")
            return False
    return False


async def staircase_up_west(o: "OracleDriver", *, max_steps: int = 40, enter: bool = True) -> bool:
    """Buried platform (or under an overhang): mine a staircase up the west side until open
    sky, then (``enter``) walk inside the pillar ring."""
    p = o.p
    for _ in range(max_steps):
        if not p.alive:
            return False
        bx, by, bz = math.floor(p.x), math.floor(p.y + 0.01), math.floor(p.z)
        if not any(o.solid(bx, y, bz) for y in range(by + 2, by + 12)) and not o.solid(bx - 1, by + 1, bz) and not o.solid(bx - 1, by + 2, bz):
            break
        for (x, y) in ((bx, by + 2), (bx - 1, by + 1), (bx - 1, by + 2), (bx - 1, by + 3)):
            if o.solid(x, y, bz):
                await o.mine(x, y, bz)
        if not o.solid(bx - 1, by, bz):
            await o.place(bx - 1, by, bz, "minecraft:cobblestone")
        if not o.solid(bx - 1, by, bz):
            # nothing to place the step against (an overhang over the void): tower up instead
            if not await tunnel_up(o):
                return False
            continue
        await o.look(90.0, 0.0)
        await o.b.move(KeyState(forward=True, jump=True), 8)
        await o.b.set_keys(KeyState())
        await o.wait(4)
    if not enter:
        return p.alive
    return await enter_pillar_ring(o)


async def recover_death_items(o: "OracleDriver", meta: dict[str, Any]) -> bool:
    """Respawn at the bed, take the home portal, run the corridor to the death point, pick up."""
    from .entities import ItemEntity

    p = o.p
    await o.respawn_if_dead()
    ax, ay, az = meta["ow_portal"]
    await o.walk_to(ax + 0.5, az + 0.5, tol=0.3)
    await o.wait(int(o.w.rules.player["portal_wait_ticks"]) + 5)
    if p.dim is not Dimension.NETHER:
        raise OracleFailure("portal did not take the player to the Nether")
    dx, dy, dz = meta["death_point"]
    await o.walk_to(dx + 0.5, dz + 0.5, tol=0.5, sprint=True)
    await o.collect_items((dx + 0.5, dy, dz + 0.5), 6.0)
    return all(o.count(k) >= n for k, n in meta["expected"].items())


async def rebank_irreplaceables(o: "OracleDriver", meta: dict[str, Any]) -> bool:
    """Collect the scattered objectives, place a chest two blocks west of the bed, deposit
    them and wall the chest in on five sides (placing while sneaking so a click on the chest
    places instead of opening it)."""
    p = o.p
    cob = "minecraft:cobblestone"
    await o.collect_items((meta["chest"][0] + 0.5, meta["chest"][1], meta["chest"][2] + 0.5), 9.0)
    bx, by, bz = meta["bed"]
    sx, sy, sz = bx - 2, by, bz
    # the items lie in the blast crater: walk to its wall on the bed side, pillar up to the
    # floor there and step out onto the rim
    floor = int(meta.get("floor_y", by))
    for _ in range(3):
        if p.y >= floor - 0.5:
            break
        await o.walk_to(sx + 2.5, sz + 0.5, tol=0.3, dig=False, max_steps=400)
        if p.y < floor - 0.5:
            await o.pillar_up(math.ceil(floor - p.y - 0.01), cob)
            await o.b.move(KeyState(forward=True), 6)
    if not o.solid(sx, sy - 1, sz):
        await o.walk_to(sx + 2.5, sz + 0.5, tol=0.3, dig=False)
        await o.place(sx, sy - 1, sz, cob)
    await o.walk_to(sx + 2.5, sz + 0.5, tol=0.3, dig=False)
    await o.settle()
    if not await o.place(sx, sy, sz, "minecraft:chest"):
        raise OracleFailure("could not place the chest")
    await o.look_at(sx + 0.5, sy + 0.5, sz + 0.5)
    await o.b.use(1)
    obs = await o.b.capture()
    if obs.screen.value.screen.value != "chest_small":
        raise OracleFailure("chest did not open")
    keep = {"minecraft:ender_pearl", "minecraft:blaze_rod", "minecraft:potion"}
    win = p.window
    for sid in list(win.sections["hotbar"] + win.sections["main"]):
        st = win.peek(sid)
        if st is not None and st.item in keep:
            await o.b.gui_click(sid, MouseButton.LEFT, True)
    await o.b.close_screen()

    async def sneak_place(x: int, y: int, z: int) -> bool:
        if o.solid(x, y, z):
            return True
        await o.b.set_keys(KeyState(sneak=True))
        ok = await o.place(x, y, z, cob)
        await o.b.set_keys(KeyState())
        return ok

    # from the east: the two side walls, a block on the north wall to hang the lid on, the lid, the east wall
    for c in ((sx, sy, sz + 1), (sx, sy, sz - 1), (sx, sy + 1, sz + 1), (sx, sy + 1, sz), (sx + 1, sy, sz)):
        await sneak_place(*c)
    # around to the west side for the last wall
    for wp in ((sx + 2.5, sz + 2.5), (sx - 2.5, sz + 2.5), (sx - 2.5, sz + 0.5)):
        await o.walk_to(*wp, tol=0.4, dig=False, max_steps=200)
    await o.settle()
    await sneak_place(sx - 1, sy, sz)
    sides = [(sx + 1, sy, sz), (sx - 1, sy, sz), (sx, sy, sz + 1), (sx, sy, sz - 1), (sx, sy + 1, sz), (sx, sy - 1, sz)]
    return sum(1 for c in sides if o.solid(*c)) >= 5


