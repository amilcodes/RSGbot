"""The placement solver: fill or clear planned cells with verified motor primitives.

:class:`Builder` keeps a :class:`~rsg.skills.survival.geometry.CellMap` of what perception
established about each cell (probed through the F3 targeted-block line, placed, or broken)
and fills a target cell by choosing a support face it can actually click:

* the support is a face neighbour known to be solid (probed lazily, only when its face
  could be clicked);
* the eye (at the sneaking height the placement primitive clicks with) is on the outer side
  of that face, within block reach, and no known block lies on the line to it;
* the target cell does not intersect the player.

Supports below (an UP face) are tried first, then side faces, then a DOWN face. When no
support works from where the player stands, the builder walks to the nearest allowed
standing cell from which one would, and tries again. The placement primitive clicks while
sneaking, so a click on a chest, bed or crafting table places a block instead of opening it;
every aim is a coarse aim (no move-pause-check pause: pausing would release the sneak key).
The builder walks sneaking too (``sneak``), which keeps the player off every edge.

Cells holding a block that does not seal (grass, flowers, snow layers, torches) are cleared
first. Lava in a planned cell stops the build. Nothing is assumed: a cell is solid only after
an F3 read or a verified placement says so.
"""

from __future__ import annotations

import fnmatch
import math
from typing import Callable, Iterable, Sequence

from rsg.core.units import BlockPos, Vec3
from rsg.motor import MotorAbort, MotorResult
from rsg.motor.context import F3, HUD
from rsg.core.observation import HazardKind
from rsg.motor.geometry import BlockFace, Face, feet_block, hit_face
from rsg.motor.primitives import blocks as mblocks
from rsg.motor.primitives import move as move_primitives
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot

from .base import DEADLY_OR_BLIND, SkillFailure, SurvivalRun
from .common import unsneaked_ok
from .geometry import CellMap, body_cells_at, face_between, face_distance, face_visible_from, neighbours, stand_point

RETRY_REASONS = frozenset(
    {
        "motor.target_occluded",
        "motor.face_not_hit",
        "motor.target_mismatch",
        "motor.out_of_reach",
        "motor.aim_not_converged",
        "motor.place_unverified",
        "motor.place_blocked_by_player",
        # the support under the crosshair would be used, not clicked against: pick another face
        "motor.refused_guarded_block",
        "motor.refused_bed_dimension",
        "motor.refused_respawn_anchor",
    }
)
HIDDEN_REASONS = frozenset({"motor.target_occluded", "motor.face_not_hit", "motor.out_of_reach", "motor.target_mismatch", "motor.aim_not_converged"})
"""Failures that mean "cannot be targeted from here yet" (retried after other work or from elsewhere)."""
MATERIAL_REASONS = frozenset({"motor.item_missing", "motor.select_failed", "motor.no_free_hotbar_slot"})
REACH_MARGIN = 0.15


class Builder:
    """Fills and clears cells for one skill call (see the module docstring)."""

    def __init__(self, run: SurvivalRun, *, materials: Sequence[str] | None = None, cells: CellMap | None = None, sneak: bool = True, allow_guarded: bool = False) -> None:
        self.run = run
        self.mc = run.mc
        self.cfg = run.cfg
        self.materials: tuple[str, ...] = tuple(materials) if materials is not None else run.cfg.building_blocks
        self.cells = cells if cells is not None else CellMap()
        self.sneak = sneak
        self.allow_guarded = allow_guarded
        """Pass ``allow_guarded`` to the placement primitive (a chest skill that checked for piglins)."""
        self.nonsolid: set[BlockPos] = set()
        self.lava: set[BlockPos] = set()
        self.placed: list[BlockPos] = []
        self.broken: list[BlockPos] = []
        self._exhausted: set[str] = set()
        self.unreachable: set[BlockPos] = set()
        """Stands a placement's walk could not move toward (kept for the whole call: a pad's cells each chose the same
        unreachable stand, 26 walks in the live-like v5 sim)."""
        self.lava_ok: Callable[[list, BlockPos, Vec3], bool] | None = None
        """Lava a break exposed that the caller expects (exposed positions, the cell, the eye -> True): a portal
        frame's own pool beside the work, or a pixel estimate of it; any other exposure stays motor.lava_exposed."""
        self.keep_out: list[tuple[float, float, float, float]] = []
        """Boxes (x0, z0, x1, z1) every walk of ``goto`` goes round (a lava pool grown by the lava margin: a straight
        walk between stands past a pool's corner stopped motor.lava_ahead, live-like portal sims)."""

    # -- state ---------------------------------------------------------------------------------------------
    def solid(self, cell: BlockPos) -> bool | None:
        return self.cells.solid(cell)

    def is_nonsolid_id(self, block_id: str | None) -> bool:
        return block_id is not None and any(fnmatch.fnmatchcase(block_id, p) for p in self.cfg.non_solid_block_patterns)

    def mark(self, cell: BlockPos, solid: bool, block_id: str | None = None) -> None:
        self.cells.set(cell, solid, block_id)
        if solid:
            self.nonsolid.discard(cell)

    async def feet(self) -> tuple[Snapshot, Vec3, BlockPos]:
        s = await self.mc.snap(F3)
        pos = s.position
        if pos is None:
            raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(self.run.evidence))
        return s, pos, feet_block(pos)

    def click_eye(self, feet: Vec3) -> Vec3:
        """Where the eye is when a placement is clicked: the placement primitive presses use while
        sneaking (vanilla then skips the targeted block's own use), so at the sneaking height."""
        return Vec3(feet.x, feet.y + self.mc.facts.eye_height_for(True), feet.z)

    def eye_at(self, stand: BlockPos) -> Vec3:
        """The click eye when standing centred in ``stand``."""
        return self.click_eye(stand_point(stand))

    def body_at(self, feet: Vec3) -> set[BlockPos]:
        return body_cells_at(feet, self.mc.facts.player_width, self.mc.facts.player_height)

    # -- perception ------------------------------------------------------------------------------------------
    async def probe(self, cell: BlockPos, *, refresh: bool = False) -> bool | None:
        """Classify ``cell`` by looking at it (cached). True solid, False passable, None unknown."""
        if not refresh and cell in self.cells.states:
            return self.cells.solid(cell)
        p = await mblocks.probe_cell(self.mc, cell, stepping=False)
        if p.snapshot is not None:
            self.infer_from_ray(p.snapshot)
        if p.state is CellState.SOLID:
            if self.is_nonsolid_id(p.block_id):
                self.nonsolid.add(cell)
                self.mark(cell, False, p.block_id)
                return False
            self.mark(cell, True, p.block_id)
            return True
        if p.state is CellState.FLUID:
            if p.block_id is not None and "lava" in p.block_id:
                self.lava.add(cell)
            self.mark(cell, False, p.block_id)
            return False
        if p.state is CellState.EMPTY:
            self.mark(cell, False, None)
            return False
        if p.state is CellState.OCCLUDED and p.occluder is not None and not self.is_nonsolid_id(p.block_id):
            self.mark(p.occluder, True, p.block_id)
        return None

    def infer_from_ray(self, snap: Snapshot) -> int:
        """What one look shows besides its target: the F3 targeted block is the FIRST block the
        crosshair ray meets, so every cell the ray crossed before it (and before a targeted fluid)
        holds no block. Those cells are marked passable when still unknown (up to
        ``infer_range_blocks``; never cells with lava in view). Returns the number of cells learned."""
        f = snap.f3
        feet = snap.position
        if f is None or feet is None or f.facing is None:
            return 0
        eye = self.mc.eye(feet)
        d = f.facing.direction()
        limit = self.cfg.infer_range_blocks
        tb = f.targeted_block
        if tb is not None:
            hit = hit_face(eye, f.facing, tb)
            if hit is None:
                return 0
            limit = min(limit, hit[0])
            if self.cells.solid(tb) is None:
                bid = f.targeted_block_id
                if self.is_nonsolid_id(bid):
                    self.nonsolid.add(tb)
                    self.mark(tb, False, bid)
                else:
                    self.mark(tb, True, bid)
        tf = snap.targeted_fluid
        if tf is not None:
            hit = hit_face(eye, f.facing, tf[0])
            limit = min(limit, hit[0]) if hit is not None else 0.0
        lava = {BlockPos(math.floor(h.position.x), math.floor(h.position.y), math.floor(h.position.z)) for h in snap.hazards_of(HazardKind.LAVA) if h.position is not None}
        learned = 0
        t = 0.05
        while t < limit - 0.02:
            c = BlockPos(math.floor(eye.x + d.x * t), math.floor(eye.y + d.y * t), math.floor(eye.z + d.z * t))
            if c not in lava and c not in self.lava and self.cells.solid(c) is None:
                self.mark(c, False, None)
                learned += 1
            t += 0.05
        return learned

    # -- materials -------------------------------------------------------------------------------------------
    async def material(self) -> str:
        """The first preferred block held (hotbar first, then the verified inventory)."""
        s = await self.mc.snap(HUD)
        for item in self.materials:
            if item in self._exhausted:
                continue
            n = s.hotbar_count(item)
            if n:
                return item
        inv = self.run.view.inventory
        for item in self.materials:
            if item in self._exhausted:
                continue
            n = inv.count(item)
            if n:
                return item
        raise SkillFailure("survival.not_enough_blocks", f"no {', '.join(self.materials[:3])} ... left", partial=bool(self.run.evidence))

    async def stock(self) -> int:
        """Placeable blocks held across ``materials``: the verified inventory when known (it
        includes the hotbar), else the hotbar alone (never assumed)."""
        s = await self.mc.snap(HUD)
        hot = sum(s.hotbar_count(m) or 0 for m in self.materials)
        inv = self.run.view.inventory
        if inv.known:
            return max(hot, sum(inv.count(m) for m in self.materials))
        return hot

    # -- standing ----------------------------------------------------------------------------------------------
    def path_blocked(self, a: Vec3, b: Vec3) -> bool:
        """A known-solid cell at feet or head level lies on the straight walk from ``a`` to ``b``."""
        d = a.horizontal_distance(b)
        n = max(2, int(d / 0.25))
        fy = math.floor(a.y + 1e-3)
        for i in range(1, n):
            t = i / n
            x, z = a.x + (b.x - a.x) * t, a.z + (b.z - a.z) * t
            for dx in (-0.3, 0.3):
                for dz in (-0.3, 0.3):
                    for dy in (0, 1):
                        if self.cells.solid(BlockPos(math.floor(x + dx), fy + dy, math.floor(z + dz))) is True:
                            return True
        return False

    async def goto(self, stand: BlockPos, *, tol: float = 0.25) -> None:
        """Walk to the centre of ``stand`` (sneaking keeps the player off edges), around known blocks."""
        _, feet, here = await self.feet()
        if here == stand and math.hypot(feet.x - (stand.x + 0.5), feet.z - (stand.z + 0.5)) <= tol + 0.1:
            return
        if here.y < stand.y:
            await self.climb_out(here, stand)
            _, feet, here = await self.feet()
        goal = stand_point(stand)
        legs = [goal]
        if self.keep_out:
            from rsg.skills.overworld.route import route_out_and_around

            legs = route_out_and_around(feet, goal, self.keep_out)
        if len(legs) == 1 and self.path_blocked(feet, goal):
            for wp in (Vec3(goal.x, feet.y, feet.z), Vec3(feet.x, feet.y, goal.z)):
                if not self.path_blocked(feet, wp) and not self.path_blocked(wp, goal) and self.standable(wp.block()):
                    legs = [wp, goal]
                    break
        # a stand below the feet is reached down a step: a held sneak stops the player on the edge (live S2 080804: from
        # a bank one block above the frame sites every walk failed motor.blocked); the gait walks confirmed steps of
        # up to three blocks (no fall damage) upright and keeps its own crouch rules
        down = stand.y < here.y
        for i, leg in enumerate(legs):
            last = i == len(legs) - 1
            # no jumps while building (off a scaffold edge), except up out of a hole to a stand on higher ground (live
            # S2 055517: in a one-deep pool every walk to a site failed motor.blocked)
            r = await self.run.m.move.walk_to(leg, tol if last else 0.35, sneak=None if down else (True if self.sneak else None), allow_jump=here.y < stand.y)
            self.run.keep(r)
            if not r.ok:
                raise SkillFailure.from_motor(r, partial=bool(self.run.evidence))
        _, feet, here = await self.feet()
        if here.x != stand.x or here.z != stand.z:
            raise SkillFailure("motor.no_progress", f"standing in {here}, wanted {stand}", partial=bool(self.run.evidence))

    async def climb_out(self, here: BlockPos, stand: BlockPos) -> None:
        """Feet below the stand's level (a one-deep hole or pool): jump up onto the neighbouring block that leads
        toward the stand, the best-aligned first (live S2 055517: in a one-deep pool every walk to a frame site failed
        motor.blocked: the walk jumps only steps the F3 probe confirmed). Nothing is raised: the walk reports."""
        dx, dz = stand.x - here.x, stand.z - here.z
        sides = sorted(((1, 0), (-1, 0), (0, 1), (0, -1)), key=lambda d: -(d[0] * dx + d[1] * dz))
        for sx, sz in sides:
            up = here.offset(sx, 1, sz)
            step = here.offset(sx, 0, sz)
            # the jump lands on the block beside the feet: only one read as a block (live S2 v2 sim: from a pool's rim
            # the jump toward a frame site one level up went over the pool's open edge, never read, into the lava)
            if self.solid(step) is None:
                await self.probe(step)
            if self.solid(step) is not True or step in self.lava or up in self.lava or self.solid(up) is True or self.solid(up.offset(0, 1, 0)) is True:
                continue
            try:
                await move_primitives.climb_into(self.mc, up)
                self.run.note(f"climbed out of {here.x},{here.y},{here.z} onto {up.x},{up.y},{up.z}")
                return
            except MotorAbort as abort:
                self.run.keep(abort.result)
                continue

    def ray_clear(self, eye: Vec3, point: Vec3, ignore: set[BlockPos]) -> bool:
        """No known block (other than ``ignore``) lies on the segment from the eye to ``point``.

        Non-sealing blocks (leaves, plants) count: they do not seal a shelter but they do stop the
        crosshair ray (the F3 targeted block would be them).
        """
        d = eye.distance(point)
        n = max(2, int(d / 0.1))
        for i in range(1, n):
            t = i / n
            c = BlockPos(math.floor(eye.x + (point.x - eye.x) * t), math.floor(eye.y + (point.y - eye.y) * t), math.floor(eye.z + (point.z - eye.z) * t))
            if c not in ignore and (self.cells.solid(c) is True or c in self.nonsolid):
                return False
        return True

    def face_unobstructed(self, eye: Vec3, bf: BlockFace, target: BlockPos) -> bool:
        """At least one aim point of the face has a clear ray (known blocks only; unknown cells pass)."""
        ignore = {bf.block, target}
        return any(self.ray_clear(eye, p, ignore) for p in bf.aim_points(inset=0.02))

    def _visible_supports(self, cell: BlockPos, eye: Vec3, *, known_only: bool) -> list[BlockFace]:
        reach = self.mc.facts.block_reach - REACH_MARGIN
        out: list[tuple[int, float, BlockFace]] = []
        for n in neighbours(cell):
            st = self.cells.solid(n)
            if st is False or n in self.nonsolid:
                continue
            if known_only and st is not True:
                continue
            bf = BlockFace(n, face_between(n, cell))
            if not face_visible_from(eye, bf):
                continue
            d = face_distance(eye, bf)
            if d > reach:
                continue
            if not self.face_unobstructed(eye, bf, cell):
                continue
            rank = 0 if bf.face is Face.UP else (2 if bf.face is Face.DOWN else 1)
            out.append((rank, d, bf))
        out.sort(key=lambda t: (t[0], t[1]))
        return [bf for _, _, bf in out]

    def _stand_ok(self, cell: BlockPos, stand: BlockPos) -> int:
        """2: a known support is clickable from ``stand``; 1: only unknown neighbours; 0: none."""
        if cell in self.body_at(stand_point(stand)):
            return 0
        eye = self.eye_at(stand)
        if self._visible_supports(cell, eye, known_only=True):
            return 2
        if self._visible_supports(cell, eye, known_only=False):
            return 1
        return 0

    def standable(self, stand: BlockPos) -> bool:
        """Not known to be blocked: feet and head cells not solid, floor not known passable."""
        return (
            self.cells.solid(stand) is not True
            and self.cells.solid(stand.offset(0, 1, 0)) is not True
            and self.cells.solid(stand.offset(0, -1, 0)) is not False
            and stand not in self.lava
        )

    def choose_stand(self, cell: BlockPos, stands: Iterable[BlockPos], here: BlockPos, exclude: set[BlockPos]) -> BlockPos | None:
        best: tuple[int, float, BlockPos] | None = None
        for st in stands:
            if st in exclude or st == here or not self.standable(st):
                continue
            ok = self._stand_ok(cell, st)
            if ok == 0:
                continue
            d = math.hypot(st.x - here.x, st.z - here.z) + abs(st.y - here.y)
            key = (-ok, d, st)
            if best is None or key[:2] < best[:2]:
                best = key
        return None if best is None else best[2]

    # -- actions -------------------------------------------------------------------------------------------------
    async def clear(self, cell: BlockPos, *, tool: str | None = None) -> None:
        """Break whatever is in ``cell`` (refuses lava; stops when a break exposes lava). Refuses while a
        never-hit class (``run.never_hit``: an angry piglin) may be on the crosshair line: holding attack
        to dig hits whatever entity stands in front of the block."""
        if cell in self.lava:
            raise SkillFailure("survival.lava_in_plan", f"lava in {cell}", partial=bool(self.run.evidence))
        await self.dig_guard(cell)
        tool = tool if tool is not None else await self.best_tool()
        r = await self.run.m.blocks.break_target(cell, tool=tool, stepping=False)
        self.run.keep(r)
        if not r.ok:
            raise SkillFailure.from_motor(r, partial=bool(self.run.evidence))
        self.mark(cell, False, None)
        self.nonsolid.discard(cell)
        self.broken.append(cell)
        if r.data.get("lava_exposed"):
            exposed = list(r.data.get("lava") or [])
            if self.lava_ok is not None and not r.data.get("lava_flowing"):
                _, feet, _ = await self.feet()
                if self.lava_ok(exposed, cell, self.mc.eye(feet)):
                    return
            raise SkillFailure("motor.lava_exposed", f"breaking {cell} exposed lava", partial=True, data={"lava": exposed})

    async def dig_guard(self, cell: BlockPos) -> None:
        classes = tuple(getattr(self.run, "never_hit", ()) or ())
        if not classes:
            return
        from rsg.core.observation import ObsChannel

        from .hearing import detections_of

        s = await self.mc.snap(ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)
        if s.detections is not None:
            reach = self.mc.facts.block_reach + 1.5
            near = [d for d in detections_of(s.detections, classes) if d.distance_est is None or d.distance_est <= reach]
            if near:
                raise SkillFailure("survival.dig_refused", f"a {near[0].cls} within {reach:g} blocks: digging {cell} could hit it", partial=bool(self.run.evidence))
            return
        # the view unknown: the mob was heard during this response and may be anywhere near (it snorts
        # every few seconds, not every frame): no digging at all
        raise SkillFailure("survival.dig_refused", f"{', '.join(classes)} heard and the view unknown: digging {cell} could hit it", partial=bool(self.run.evidence))

    async def best_tool(self) -> str | None:
        s = await self.mc.snap(HUD)
        for p in self.cfg.pickaxes:
            if s.hotbar_index_of(p, any_variant=True) is not None:
                return p
        inv = self.run.view.inventory
        for p in self.cfg.pickaxes:
            if inv.count(p):
                return p
        return None

    async def place_all(self, cells: Sequence[BlockPos], *, stands: Sequence[BlockPos] = (), passes: int = 3) -> int:
        """Make every cell solid, retrying cells that had no support yet after the others. Returns the count placed."""
        remaining = list(cells)
        placed = 0
        last: SkillFailure | None = None
        for _ in range(passes):
            progress = False
            for cell in list(remaining):
                try:
                    if await self.place(cell, stands=stands):
                        placed += 1
                    remaining.remove(cell)
                    progress = True
                except SkillFailure as f:
                    if f.reason != "survival.cell_unplaceable":
                        raise
                    last = f
            if not remaining or not progress:
                break
        if remaining:
            raise last or SkillFailure("survival.cell_unplaceable", f"{remaining[0]}", partial=bool(self.run.evidence))
        return placed

    async def place(self, cell: BlockPos, *, stands: Sequence[BlockPos] = (), item: str | None = None, _depth: int = 0) -> bool:
        """Make ``cell`` solid. Returns False if it already was; raises :class:`SkillFailure` if it cannot.

        With no clickable support anywhere, the cell below is filled first (a foundation,
        at most two levels down) and the placement is retried.
        """
        st = self.cells.solid(cell)
        if st is None:
            st = await self.probe(cell)
        if st is True:
            return False
        if cell in self.lava:
            raise SkillFailure("survival.lava_in_plan", f"lava in {cell}", partial=bool(self.run.evidence))
        if cell in self.nonsolid:
            try:
                await self.clear(cell)
            except SkillFailure as f:
                if f.reason not in HIDDEN_REASONS:
                    raise
                # cannot target the plant from here (yet): let place_all come back to it
                raise SkillFailure("survival.cell_unplaceable", f"{cell}: {f.detail}", partial=bool(self.run.evidence)) from None
        tried: set[BlockPos] = set()
        moves = 0
        last: MotorResult | None = None
        for _ in range(self.cfg.max_placement_attempts + self.cfg.max_stand_moves):
            _, feet, here = await self.feet()
            eye = self.click_eye(feet)
            supports = self._visible_supports(cell, eye, known_only=True)
            if not supports:
                # probe unknown neighbours whose faces would be clickable from here
                for bf in self._visible_supports(cell, eye, known_only=False):
                    if self.cells.solid(bf.block) is None:
                        await self.probe(bf.block)
                supports = self._visible_supports(cell, eye, known_only=True)
            if cell in self.body_at(feet):
                supports = []
            for bf in supports:
                use = item or await self.material()
                # already sneaking: the primitive aims once at the sneaking eye height and clicks
                async with self.mc.holding(self.mc.keys.model_copy(update={"sneak": True})):
                    try:
                        r = await self.run.m.blocks.place_on(bf, use, stepping=False, allow_guarded=self.allow_guarded)
                    except MotorAbort as abort:  # pragma: no cover - the facade already maps aborts
                        r = abort.result
                last = r
                if r.ok:
                    self.run.keep(r)
                    self.mark(cell, True, r.data.get("block_id"))
                    self.placed.append(cell)
                    return True
                if r.reason in MATERIAL_REASONS:
                    if item is not None:
                        raise SkillFailure("survival.not_enough_blocks", f"{item}: {r.detail}", partial=bool(self.run.evidence))
                    self._exhausted.add(use)
                    break
                if r.reason == "motor.place_cell_occupied":
                    if await self.probe(cell, refresh=True):
                        return False
                    continue
                if r.reason == "motor.place_unverified":
                    if await self.probe(cell, refresh=True):
                        self.run.keep(r)
                        self.placed.append(cell)
                        return True
                    continue
                if r.reason not in RETRY_REASONS:
                    self.run.keep(r)
                    raise SkillFailure.from_motor(r, partial=bool(self.run.evidence))
            else:
                # every support from here failed (or there was none): move
                if moves >= self.cfg.max_stand_moves:
                    break
                tried.add(here)
                stand = self.choose_stand(cell, stands, here, tried | self.unreachable)
                if stand is None:
                    break
                moves += 1
                try:
                    await self.goto(stand)
                except SkillFailure as f:
                    if f.reason in DEADLY_OR_BLIND:
                        raise
                    tried.add(stand)
                    _, f2, h2 = await self.feet()
                    if h2 == here:
                        self.unreachable.add(stand)  # the walk did not move: no later placement walks there again
                continue
        below = cell.offset(0, -1, 0)
        if _depth < 2 and self.cells.solid(below) is False and below not in self.lava:
            try:
                await self.place(below, stands=stands, item=item, _depth=_depth + 1)
            except SkillFailure as f:
                if f.reason != "survival.cell_unplaceable":
                    raise
            else:
                return await self.place(cell, stands=stands, item=item, _depth=_depth + 1)
        detail = f"no clickable support for {cell}" + (f" (last: {last.reason} {last.detail})" if last is not None else "")
        raise SkillFailure("survival.cell_unplaceable", detail, partial=bool(self.run.evidence), data={"cell": (cell.x, cell.y, cell.z)})

    async def ensure_clear(self, cell: BlockPos) -> bool:
        """Make ``cell`` passable (break solid or non-solid blocks). Returns True if something was broken."""
        st = await self.probe(cell)
        if cell in self.lava:
            raise SkillFailure("survival.lava_in_plan", f"lava in {cell}", partial=bool(self.run.evidence))
        if st is None:
            raise SkillFailure("survival.cell_unknown", f"cannot see {cell}", partial=bool(self.run.evidence))
        if st is True or cell in self.nonsolid:
            await self.clear(cell)
            return True
        return False


async def walk_off(run: SurvivalRun, target: BlockPos, *, tol: float = 0.3, enclosed: bool = False) -> MotorResult:
    """Step down off a one-block pillar to ``target`` (the sneak edge guard would stop the step).

    Unsneaked only when ``enclosed`` (the caller verified a wall ring around the target, so no
    edge or lava is reachable sideways) or when a fresh hazard read shows no lava and no deep
    drop within the edge margin (``gate.edge.sneak_near_edge``); otherwise the primitive sneaks
    and the step may fail, which the caller reports."""
    goal = stand_point(target)
    sneak = False if enclosed or await unsneaked_ok(run, goal) else None
    r = await run.m.move.walk_to(goal, tol, sneak=sneak, allow_jump=False)
    return run.keep(r)


async def center(run: SurvivalRun) -> BlockPos:
    """Centre the player in its cell (best effort: a failed shuffle is noted); returns the cell."""
    r = await run.m.move.center()
    run.keep(r)
    if not r.ok:
        if r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        run.note(f"not centred ({r.reason})")
    s = await run.mc.snap(F3)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(run.evidence))
    return feet_block(s.position)


__all__ = ["Builder", "center", "walk_off"]
