"""The portal room, in the playbook's order (``endgame.portal_room``) and INV-B
(``endgame.fill_frames_but_one``).

``endgame.portal_room``
    1. break the silverfish spawner (silverfish in reach are axed first; an axe one-shots
       them);
    2. place blocks in the lava under the portal (from on top of a frame, against the pool
       floor; then from inside), so a knock-back or a misstep never lands in lava;
    3. fill all frames but one (:func:`fill_frames`, INV-B);
    4. click a bed placed by the portal and read "Respawn point set" (``survival.set_respawn``);
    5. place a chest with spare blocks, food, a tool and a bed (``survival.place_spare_kit``);
    6. place the last eye; the portal blocks (F3 / detections / the portal subtitle) are the
       evidence; with ``enter`` the player then steps into the portal (the End's F3 is the
       evidence).

Reading the frame ring: frame detections (with their ``filled`` / ``empty`` tags) give
directions; the crosshair along each direction pins the cell from the F3 targeted block; the
ring is fitted from the pinned cells (:func:`~.geometry.fit_frame_ring`) and every ring cell's
state is read from the detection nearest its direction (``frame_match_deg``). A frame whose
state is unknown is never clicked: an eye used on a filled frame would be thrown.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict

from rsg.core.ledger import CoordKind
from rsg.core.body import KeyState
from rsg.core.observation import Detection, ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import BlockFace, Face, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot
from rsg.skills.survival import PLACE_SPARE_KIT, SET_RESPAWN

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .careful import careful_step, walk_cells
from .combat import clear_silverfish
from .common import ENDER_EYE, PICKAXES, detection_position, hotbar_or_inventory, position, propose, require_dimension
from .events import PortalActivated, PortalFramesRead
from .geometry import angle_between, bearing_to, fit_frame_ring, frame_ring, point_along, ring_interior
from .memory import memory_for
from .signals import latest_entry
from .stronghold import FRAME_CLS, PORTAL_CLS, SPAWNER_CLS

NAME_PORTAL_ROOM = "endgame.portal_room"
NAME_FILL_FRAMES = "endgame.fill_frames_but_one"
FRAME_ID = "minecraft:end_portal_frame"
PORTAL_ID = "minecraft:end_portal"
SPAWNER_ID = "minecraft:spawner"
PORTAL_SUBTITLE = "subtitles.block.end_portal.spawn"


@dataclass
class FrameRing:
    """The frame ring as read: centre, level, and each cell's state (True filled, False empty, None unknown)."""

    center: tuple[int, int]
    y: int
    states: dict[BlockPos, bool | None] = field(default_factory=dict)

    @property
    def cells(self) -> list[BlockPos]:
        return frame_ring(self.center, self.y)

    @property
    def filled(self) -> int:
        return sum(1 for v in self.states.values() if v is True)

    @property
    def empty(self) -> list[BlockPos]:
        return [c for c, v in self.states.items() if v is False]

    @property
    def unknown(self) -> list[BlockPos]:
        return [c for c, v in self.states.items() if v is None]

    @property
    def interior(self) -> list[BlockPos]:
        return ring_interior(self.center, self.y)

    @property
    def forbidden(self) -> set[tuple[int, int]]:
        """Columns never walked through: the frames and the portal interior."""
        return {(c.x, c.z) for c in self.cells} | {(c.x, c.z) for c in self.interior}

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        """The platform around the ring (three cells out from the centre)."""
        return self.center[0] - 3, self.center[1] - 3, self.center[0] + 3, self.center[1] + 3

    def side_of(self, cell: BlockPos) -> tuple[int, int]:
        """Unit (dx, dz) of the ring side cell belongs to."""
        dx, dz = cell.x - self.center[0], cell.z - self.center[1]
        return (int(math.copysign(1, dx)), 0) if abs(dx) == 2 else (0, int(math.copysign(1, dz)))

    def side_spot(self, side: tuple[int, int]) -> tuple[int, int]:
        """The platform column facing the middle frame of side, one cell outside the ring."""
        return self.center[0] + 3 * side[0], self.center[1] + 3 * side[1]


# --- reading the ring --------------------------------------------------------------------------------------------


def _det_dir(snap: Snapshot, d: Detection) -> tuple[float, float] | None:
    f = snap.facing
    if f is None or d.yaw_offset_deg is None or d.pitch_offset_deg is None:
        return None
    yaw = d.world_yaw if d.world_yaw is not None else wrap_degrees(f.yaw + d.yaw_offset_deg)
    return yaw, f.pitch + d.pitch_offset_deg


async def _sweep(run: EndgameRun, classes: tuple[str, ...], *, pitches: tuple[float, ...] | None = None) -> list[tuple[Detection, Snapshot]]:
    out: list[tuple[Detection, Snapshot]] = []
    s, pos = await position(run)
    base = s.facing.yaw if s.facing else 0.0
    for pitch in pitches or run.ecfg.portal_room_sweep_pitches:
        for k in range(8):
            await run.m.aim.look_to(Facing(wrap_degrees(base + 45.0 * k), pitch), tol_deg=3.0, stepping=False)
            snap = await run.snap(F3, ObsChannel.DETECTIONS)
            for d in snap.detections or ():
                if d.cls in classes:
                    out.append((d, snap))
    return out


async def _pin(run: EndgameRun, direction: tuple[float, float], want: str, *, estimate: Vec3 | None = None) -> BlockPos | None:
    """The F3-confirmed cell of a ``want`` block seen along ``direction``: the direction itself,
    a little higher (over a frame in the way), then the top faces of the cells around the
    detection's position estimate."""
    yaw, pitch = direction
    for dp in (0.0, -2.0, -4.0, -7.0, 2.0):
        r = await run.m.aim.look_to(Facing(wrap_degrees(yaw), max(-90.0, min(90.0, pitch + dp))), tol_deg=0.5, stepping=False)
        if not r.ok:
            continue
        s = await run.snap(F3)
        if s.targeted_block_id == want:
            return s.targeted_block
    if estimate is not None:
        base = BlockPos(math.floor(estimate.x), math.floor(estimate.y), math.floor(estimate.z))
        cands = sorted({base.offset(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0) for dz in (-1, 0, 1)}, key=lambda c: math.dist((c.x + 0.5, c.y + 0.5, c.z + 0.5), (estimate.x, estimate.y, estimate.z)))
        for c in cands[:10]:
            await run.m.aim.look_at_point(Vec3(c.x + 0.5, c.y + 0.95, c.z + 0.5))
            s = await run.snap(F3)
            if s.targeted_block == c and s.targeted_block_id == want:
                return c
    return None


def _cell_direction(run: EndgameRun, pos: Vec3, cell: BlockPos) -> tuple[float, float]:
    eye = run.mc.eye(pos)
    c = Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)
    yaw = bearing_to(eye.x, eye.z, c.x, c.z)
    pitch = math.degrees(math.atan2(eye.y - c.y, math.hypot(c.x - eye.x, c.z - eye.z)))
    return yaw, pitch


def _state_of(det: Detection) -> bool | None:
    if "filled" in det.tags:
        return True
    if "empty" in det.tags:
        return False
    return None


async def _pin_frames(run: EndgameRun, cells: set[BlockPos]) -> tuple[list[tuple[Detection, Snapshot]], list[Vec3]]:
    """One sweep: pin up to eight frame cells into ``cells`` (one pin per distinct direction,
    nearest first: the same frame is seen in several frames of the sweep); returns the
    detections and the frames' estimated positions (for walking closer when too few were pinned)."""
    dets = await _sweep(run, (FRAME_CLS, PORTAL_CLS))
    estimates: list[Vec3] = []
    tried: list[tuple[float, float]] = []
    pinned = 0
    for d, snap in sorted(dets, key=lambda t: t[0].distance_est or 99.0):
        if d.cls != FRAME_CLS:
            continue
        est = detection_position(run, snap, d)
        if est is not None:
            estimates.append(est)
        dr = _det_dir(snap, d)
        if dr is None or pinned >= 8 or any(angle_between(dr[0], t[0]) < 3.0 and abs(dr[1] - t[1]) < 3.0 for t in tried):
            continue
        tried.append(dr)
        c = await _pin(run, dr, FRAME_ID, estimate=est)
        if c is not None and c not in cells:
            cells.add(c)
            pinned += 1
    return dets, estimates


async def read_ring(run: EndgameRun, *, hint: tuple[float, float] | None = None) -> FrameRing:
    """Find the twelve frames and read which hold an eye (module docstring). ``hint`` is a
    point known to be inside the ring (a recorded centre); without it, lit-portal detections
    serve. The player's own column is never inside the fitted ring. With fewer than three
    frames pinned (seen from a doorway below the platform, behind the spawner), the player
    walks a few blocks toward the frames (stopping at the lava margin) and sweeps again."""
    cells: set[BlockPos] = set()
    stood: set[tuple[int, int]] = set()
    all_dets: list[tuple[Detection, Snapshot]] = []
    fit = None
    for attempt in range(2):
        s0, here = await position(run)
        stood.add((math.floor(here.x), math.floor(here.z)))
        dets, estimates = await _pin_frames(run, cells)
        all_dets.extend(dets)
        if not all_dets:
            raise SkillFailure("endgame.portal_room_not_found", "no end portal frame in view")
        prefer = hint
        if prefer is None:
            inside = [p for p in (detection_position(run, snap, d) for d, snap in all_dets if d.cls == PORTAL_CLS) if p is not None]
            if inside:
                prefer = (sum(p.x for p in inside) / len(inside), sum(p.z for p in inside) / len(inside))
        s1, pos = await position(run)
        stood.add((math.floor(pos.x), math.floor(pos.z)))
        fit = fit_frame_ring(cells, outside=stood, prefer=prefer, viewer=(pos.x, pos.z))
        if (fit is not None and fit[2] >= 3) or attempt == 1:
            break
        pts = estimates or [Vec3(c.x + 0.5, float(c.y), c.z + 0.5) for c in cells]
        if not pts:
            break
        tx, tz = sum(p.x for p in pts) / len(pts), sum(p.z for p in pts) / len(pts)
        if hint is not None:
            tx, tz = hint
        r = await run.m.move.walk_to(Vec3(tx, pos.y, tz), 3.5)
        run.keep(r)
        run.note(f"{len(cells)} frame cells pinned: walked closer ({r.reason})")
        if not r.ok and r.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    if fit is None or fit[2] < 3:
        raise SkillFailure("endgame.frames_unreadable", f"only {len(cells)} frame cells pinned", partial=bool(run.evidence))
    center, y, _ = fit
    ring = FrameRing(center, y)
    ring.states = {c: None for c in ring.cells}
    return ring


def assign_frame_states(run: EndgameRun, ring: FrameRing, snap: Snapshot, pos: Vec3) -> int:
    """Give each frame detection in ``snap`` to the ring cell whose direction it matches,
    only when unambiguous (the next-nearest cell is at least twice as far off, and the match
    is within ``frame_match_deg``); returns the cells updated."""
    tol = run.ecfg.frame_match_deg
    dirs = {c: _cell_direction(run, pos, c) for c in ring.cells}
    n = 0
    for d in snap.detections_of(FRAME_CLS):
        st = _state_of(d)
        dr = _det_dir(snap, d)
        if st is None or dr is None:
            continue
        errs = sorted(((math.hypot(wrap_degrees(dr[0] - y), dr[1] - p), c) for c, (y, p) in dirs.items()), key=lambda t: t[0])
        best_err, best = errs[0]
        second = errs[1][0] if len(errs) > 1 else math.inf
        if best_err <= tol and second >= 2.0 * best_err + 1.0:
            ring.states[best] = st
            n += 1
    return n


async def refresh_states(run: EndgameRun, ring: FrameRing) -> None:
    """Re-read every ring cell's eye state, looking at each cell in turn (module docstring)."""
    for c in ring.cells:
        s, pos = await position(run)
        yaw, pitch = _cell_direction(run, pos, c)
        await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=1.0, stepping=False)
        snap = await run.snap(F3, ObsChannel.DETECTIONS)
        if snap.position is not None:
            assign_frame_states(run, ring, snap, snap.position)
    run.emit(PortalFramesRead, visible=True, filled=ring.filled, total=run.efacts.frame_count, center=(ring.center[0], ring.y, ring.center[1]))


def portal_block_dets(snap: Snapshot) -> list[Detection]:
    """Lit-portal block detections (exact class: ``end_portal_frame`` detections share the
    ``end_portal`` prefix and are not portal blocks)."""
    return [d for d in snap.detections or () if d.cls == PORTAL_CLS]


async def interior_is_portal(run: EndgameRun, ring: FrameRing, cell: BlockPos | None = None) -> Snapshot | None:
    """Look at an interior cell of the ring (default the centre): the snapshot when the F3
    targeted block there reads ``minecraft:end_portal``, else ``None``."""
    target = cell or BlockPos(ring.center[0], ring.y, ring.center[1])
    s2, pos = await position(run)
    yaw, pitch = _cell_direction(run, pos, target)
    await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=1.0, stepping=False)
    s = await run.snap(F3, ObsChannel.DETECTIONS)
    if s.targeted_block_id == PORTAL_ID and (s.targeted_block is None or (s.targeted_block.x, s.targeted_block.z) in {(c.x, c.z) for c in ring.interior}):
        return s
    return None


async def portal_active(run: EndgameRun, ring: FrameRing | None) -> Snapshot | None:
    """Portal blocks seen: the End's F3 (already through), the portal subtitle, a portal-block
    detection (exact class), or the F3 targeted block on an interior cell. From below the
    platform the frames hide the portal's top: the interior is looked at again from the
    platform spot of the nearest side (careful steps, never onto the ring)."""
    s = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)
    if s.dimension is Dimension.END:
        return s
    if s.subtitle(PORTAL_SUBTITLE) is not None or portal_block_dets(s):
        return s
    if ring is None:
        return None
    for attempt in range(2):
        s0, pos = await position(run)
        side = _nearest_side(ring, pos)
        inner = BlockPos(ring.center[0] + side[0], ring.y, ring.center[1] + side[1])
        for cell in (inner, BlockPos(ring.center[0], ring.y, ring.center[1])):
            got = await interior_is_portal(run, ring, cell)
            if got is not None:
                return got
        s = await run.snap(F3, ObsChannel.DETECTIONS)
        if portal_block_dets(s):
            return s
        if attempt == 0 and not await go_side(run, ring, side):
            break
    return None


# --- the steps -----------------------------------------------------------------------------------------------------


SPAWNER_EXTRA_PITCHES: tuple[float, ...] = (30.0, 40.0)
"""Extra sweep pitches for the spawner (it sits on the stair landing below the platform)."""


async def _find_spawner(run: EndgameRun, ring: "FrameRing | None") -> tuple[Detection, Snapshot] | None:
    """The nearest spawner detection: a sweep from here (the room's sweep pitches, then a
    steeper one down to the stair landing), then the same from the far side of the ring."""
    pitches = tuple(run.ecfg.portal_room_sweep_pitches) + SPAWNER_EXTRA_PITCHES
    dets = await _sweep(run, (SPAWNER_CLS,), pitches=pitches)
    if not dets and ring is not None:
        s, pos = await position(run)
        side = _nearest_side(ring, pos)
        if await go_side(run, ring, (-side[0], -side[1])):
            dets = await _sweep(run, (SPAWNER_CLS,), pitches=pitches)
    return min(dets, key=lambda t: t[0].distance_est or 99.0) if dets else None


async def break_spawner(run: EndgameRun, ring: "FrameRing | None" = None) -> bool:
    """Axe the silverfish in reach, then break the spawner with the pickaxe (F3-verified).

    True when broken now or by an earlier call of this run (``EndgameMemory.spawner_broken``);
    a spawner never found fails closed (``endgame.spawner_not_broken``): playbook step 1 is
    never skipped silently."""
    await clear_silverfish(run, sweep=True)
    mem = memory_for(run)
    found = await _find_spawner(run, ring)
    if found is None:
        if mem.spawner_broken:
            run.note("no spawner in view: broken by an earlier call")
            return True
        raise SkillFailure("endgame.spawner_not_broken", "no spawner seen from either side of the ring", partial=bool(run.evidence))
    d, snap = found
    dr = _det_dir(snap, d)
    est = detection_position(run, snap, d)
    cell = await _pin(run, dr, SPAWNER_ID, estimate=est) if dr is not None else None
    if cell is None:
        raise SkillFailure("endgame.spawner_not_broken", "the spawner could not be pinned by F3", partial=bool(run.evidence))
    s, pos = await position(run)
    if run.mc.eye(pos).distance(Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)) > run.efacts.block_reach - 0.5 and ring is not None:
        # walk the platform band (careful steps) to a cell next to the spawner
        nbrs = [(cell.x + dx, cell.z + dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)) if (cell.x + dx, cell.z + dz) not in ring.forbidden]
        for nb in sorted(nbrs, key=lambda c: math.hypot(c[0] + 0.5 - pos.x, c[1] + 0.5 - pos.z)):
            if await walk_cells(run, nb, forbidden=ring.forbidden | {(cell.x, cell.z)}, bounds=ring.bounds):
                break
    await clear_silverfish(run, sweep=True)
    hud = await run.snap(HUD)
    tool = next((p for p in PICKAXES if hud.hotbar_index_of(p, any_variant=True) is not None), None)
    for _ in range(3):
        r = run.keep(await run.m.blocks.break_target(cell, tool=tool, expect_id=None))
        if r.ok:
            mem.spawner_broken = True
            return True
        await clear_silverfish(run)
    raise SkillFailure("endgame.spawner_not_broken", f"spawner at {cell} still there", partial=bool(run.evidence))


async def _building_block(run: EndgameRun) -> str | None:
    s = await run.snap(HUD)
    for b in run.cfg.building_blocks:
        if s.hotbar_index_of(b, any_variant=True) is not None:
            return b
    from .common import first_owned

    return await first_owned(run, run.cfg.building_blocks)


def _nearest_side(ring: FrameRing, pos: Vec3) -> tuple[int, int]:
    dx, dz = pos.x - (ring.center[0] + 0.5), pos.z - (ring.center[1] + 0.5)
    return (int(math.copysign(1, dx)), 0) if abs(dx) >= abs(dz) else (0, int(math.copysign(1, dz)))


async def go_side(run: EndgameRun, ring: FrameRing, side: tuple[int, int]) -> bool:
    """Stand on the platform facing ``side``'s middle frame (careful steps: lava lies under the
    portal, behind the frames)."""
    s, pos = await position(run)
    spot = ring.side_spot(side)
    here = feet_block(pos)
    if (here.x, here.z) == spot:
        return True
    if math.hypot(here.x - spot[0], here.z - spot[1]) > 2.5:
        r = await run.m.move.walk_to(Vec3(spot[0] + 0.5, pos.y, spot[1] + 0.5), 0.5)
        run.keep(r)
        if not r.ok and r.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    return await walk_cells(run, spot, forbidden=ring.forbidden, bounds=ring.bounds)


async def cover_lava(run: EndgameRun, ring: FrameRing) -> int:
    """Stand on the frame in front, place blocks into the lava under the portal (against the
    pool floor, through the lava), step back down. Returns the pool cells in reach verified
    solid afterwards (placed now or already covered); 0 means nothing is verified covered."""
    block = await _building_block(run)
    if block is None:
        run.note("no block to cover the lava")
        return 0
    s, pos = await position(run)
    side = _nearest_side(ring, pos)
    if not await go_side(run, ring, side):
        return 0
    s, pos = await position(run)
    spot = feet_block(pos)
    frame = BlockPos(ring.center[0] + 2 * side[0], ring.y, ring.center[1] + 2 * side[1])
    if not await careful_step(run, frame.offset(0, 1, 0)):
        run.note("could not step onto the frame")
        return 0
    lava_y = ring.y - 1
    covered = 0
    for c in sorted((BlockPos(i.x, lava_y, i.z) for i in ring.interior), key=lambda c: math.hypot(c.x - frame.x, c.z - frame.z)):
        s, pos = await position(run)
        if run.mc.eye(pos).distance(Vec3(c.x + 0.5, c.y, c.z + 0.5)) > run.efacts.block_reach - 0.3:
            continue
        pr = await run.m.blocks.probe(c)
        if pr.state is CellState.SOLID:
            covered += 1
            continue
        r = await run.m.blocks.place_on(BlockFace(c.offset(0, -1, 0), Face.UP), block)
        run.keep(r)
        if r.ok:
            covered += 1
    await careful_step(run, spot, max_down=1)
    return covered


async def _reach_frame(run: EndgameRun, ring: FrameRing, cell: BlockPos) -> None:
    """Stand on the platform facing ``cell``'s side of the ring."""
    s, pos = await position(run)
    top = Vec3(cell.x + 0.5, cell.y + 1.0, cell.z + 0.5)
    if run.mc.eye(pos).distance(top) <= run.efacts.block_reach - 0.6 and (feet_block(pos).x, feet_block(pos).z) not in ring.forbidden:
        return
    if not await go_side(run, ring, ring.side_of(cell)):
        raise SkillFailure("endgame.frame_fill_failed", f"could not reach the side of the frame at {cell}", partial=bool(run.evidence))


async def place_eye(run: EndgameRun, ring: FrameRing, cell: BlockPos) -> bool:
    """Use an eye on ``cell`` (an empty frame); verified by the hotbar count."""
    await _reach_frame(run, ring, cell)
    sel = run.keep(await run.m.items.select(ENDER_EYE))
    if not sel.ok:
        return False
    await run.m.aim.look_at_point(Vec3(cell.x + 0.5, cell.y + 0.8, cell.z + 0.5))
    s = await run.snap(F3)
    if s.targeted_block != cell or s.targeted_block_id != FRAME_ID:
        run.note(f"frame {cell} not targeted ({s.targeted_block_id} at {s.targeted_block})")
        return False
    r = run.keep(await run.m.items.use(1, expect_count_delta=-1))
    if r.ok:
        ring.states[cell] = True
    return r.ok


async def refresh_side(run: EndgameRun, ring: FrameRing, side: tuple[int, int]) -> None:
    """Read the three frames of ``side`` from up close (one look at each)."""
    for c in [c for c in ring.cells if ring.side_of(c) == side]:
        s, pos = await position(run)
        yaw, pitch = _cell_direction(run, pos, c)
        await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=1.0, stepping=False)
        snap = await run.snap(F3, ObsChannel.DETECTIONS)
        if snap.position is not None:
            assign_frame_states(run, ring, snap, snap.position)


async def fill_frames(run: EndgameRun, ring: FrameRing, *, leave: int) -> int:
    """Fill empty frames until ``leave`` remain empty, side by side; frames whose state is
    unknown are re-read first and never clicked blind."""
    total = run.efacts.frame_count
    eyes = await hotbar_or_inventory(run, ENDER_EYE)
    if eyes < len(ring.empty):
        run.note(f"{eyes} eyes for {len(ring.empty)} empty frames")
    filled = 0
    s, pos = await position(run)
    first = _nearest_side(ring, pos)
    order = [first, (first[1], -first[0]), (-first[0], -first[1]), (-first[1], first[0])]
    for side in order:
        if total - ring.filled <= leave:
            break
        if not [c for c in ring.cells if ring.side_of(c) == side and ring.states[c] is not True]:
            continue
        await clear_silverfish(run, sweep=True)
        if not await go_side(run, ring, side):
            raise SkillFailure("endgame.frame_fill_failed", f"could not reach the {side} side of the ring", partial=bool(run.evidence))
        await clear_silverfish(run, sweep=True)
        await refresh_side(run, ring, side)
        for c in [c for c in ring.empty if ring.side_of(c) == side]:
            if total - ring.filled <= leave:
                break
            if await place_eye(run, ring, c):
                filled += 1
            else:
                raise SkillFailure("endgame.frame_fill_failed", f"no eye went into the frame at {c}", partial=bool(run.evidence))
    run.emit(PortalFramesRead, visible=True, filled=ring.filled, total=total, center=(ring.center[0], ring.y, ring.center[1]))
    return filled


async def _enter_portal(run: EndgameRun, ring: FrameRing) -> Snapshot:
    """Step onto the frame in front and over it into the lit portal; the End's F3 is the evidence.

    The interior cell beside the frame must read ``minecraft:end_portal`` on the F3 targeted
    block (looked at from the platform, then again from the frame) before the step off the
    frame: an unlit ring's interior is the lava pool (``endgame.portal_not_active``)."""
    for _ in range(2):
        s, pos = await position(run)
        if s.dimension is Dimension.END:
            return s
        side = _nearest_side(ring, pos)
        await go_side(run, ring, side)
        inner_cell = BlockPos(ring.center[0] + side[0], ring.y, ring.center[1] + side[1])
        if await interior_is_portal(run, ring, inner_cell) is None and await interior_is_portal(run, ring) is None:
            raise SkillFailure("endgame.portal_not_active", "the ring's interior does not read as portal blocks: not stepping in", partial=bool(run.evidence))
        frame = BlockPos(ring.center[0] + 2 * side[0], ring.y, ring.center[1] + 2 * side[1])
        try:
            await careful_step(run, frame.offset(0, 1, 0))
        except SkillFailure as f:
            if f.reason != "motor.fell":
                raise
            # dropping into the lit portal reads as a fall until the dimension changes
        for _ in range(5):
            s = await run.snap(F3)
            if s.dimension is Dimension.END:
                return s
            await run.mc.wait(2)
        s, pos = await position(run)
        if await interior_is_portal(run, ring, inner_cell) is None and await interior_is_portal(run, ring) is None:
            raise SkillFailure("endgame.portal_not_active", "from the frame the interior does not read as portal blocks: not stepping in", partial=bool(run.evidence))
        inner = (ring.center[0] + side[0], ring.center[1] + side[1])
        await run.m.aim.look_to(Facing(bearing_to(pos.x, pos.z, inner[0] + 0.5, inner[1] + 0.5), 40.0), tol_deg=3.0, stepping=False)
        for _ in range(10):
            s = await run.snap(F3)
            if s.dimension is Dimension.END:
                return s
            await run.mc.move(KeyState(forward=True), 2)
        for _ in range(20):
            s = await run.snap(F3)
            if s.dimension is Dimension.END:
                return s
            await run.mc.wait(4)
    raise SkillFailure("endgame.reentry_failed", "the portal did not take the player to the End", partial=bool(run.evidence))



# --- endgame.portal_room --------------------------------------------------------------------------------------------


class PortalRoomParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enter: bool = True
    set_base: bool = True


async def _portal_room(run: EndgameRun, p: PortalRoomParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    s, entry = await position(run)
    ring = await read_ring(run)
    s, pos = await position(run)
    room_pos = Vec3(ring.center[0] + 0.5, float(ring.y), ring.center[1] + 0.5)
    if latest_entry(run.view, CoordKind.PORTAL_ROOM, Dimension.OVERWORLD) is None:
        propose(run, s, CoordKind.PORTAL_ROOM, room_pos, {"center": [ring.center[0], ring.y, ring.center[1]], "frames_filled": ring.filled})
    # step onto the platform on the entry side
    await clear_silverfish(run, sweep=True)
    await go_side(run, ring, _nearest_side(ring, entry))
    # 1. the spawner (silverfish in reach first); never skipped silently
    run.data["spawner_broken"] = await break_spawner(run, ring)
    # 2. blocks in the lava under the portal
    await clear_silverfish(run, sweep=True)
    covered = await cover_lava(run, ring) if cfg.cover_lava else 0
    run.data["lava_cells_covered"] = covered
    if cfg.cover_lava and covered == 0:
        raise SkillFailure("endgame.lava_not_covered", "no pool cell under the portal verified covered", partial=bool(run.evidence))
    # 3. every frame but one (INV-B)
    await fill_frames(run, ring, leave=1)
    if ring.filled < run.efacts.frame_count - 1:
        raise SkillFailure("endgame.frame_fill_failed", f"{ring.filled} frames filled", partial=bool(run.evidence))
    # 4.-5. respawn bed and spare chest, away from the lava (where the room was entered from)
    if p.set_base:
        await go_side(run, ring, _nearest_side(ring, entry))
        r = await run.m.move.walk_to(Vec3(entry.x, entry.y, entry.z), 0.8)
        run.keep(r)
        bed, chest = await _set_base(run, ring, entry)
        run.data.update({"respawn": bed.status.value, "spare_kit": chest.status.value})
        if not bed.status.is_success:
            raise SkillFailure("endgame.base_incomplete", f"respawn: {bed.reason}", partial=True)
        if not (chest.status.is_success or chest.reason == "survival.kit_incomplete"):
            raise SkillFailure("endgame.base_incomplete", f"spare chest: {chest.reason}", partial=True)
    # 6. the last eye
    last = ring.empty
    if not last:
        await refresh_states(run, ring)
        last = ring.empty
    if not last:
        raise SkillFailure("endgame.frames_unreadable", "no empty frame left for the last eye", partial=True)
    if not await place_eye(run, ring, last[0]):
        raise SkillFailure("endgame.frame_fill_failed", f"the last eye did not go into {last[0]}", partial=True)
    act = await portal_active(run, ring)
    if act is None:
        raise SkillFailure("endgame.portal_not_active", "no portal blocks after the last eye", partial=True)
    run.add_evidence([act.f3_evidence("End portal lit") or act.detection_evidence("End portal lit")])
    run.emit(PortalActivated, center=(ring.center[0], ring.y, ring.center[1]))
    if p.enter:
        s = await _enter_portal(run, ring)
        run.add_evidence([s.f3_evidence("in the End")])
        return run.succeeded("portal room done (spawner, lava, frames, bed, chest, last eye); entered the End")
    return run.succeeded("portal room done (spawner, lava, frames, bed, chest, last eye); the portal is lit")



async def _set_base(run: EndgameRun, ring: FrameRing, entry: Vec3) -> tuple[Outcome, Outcome]:
    """The respawn bed, then the spare chest, near where the room was entered (away from the
    lava); a spot without a chest site is retried a few blocks farther from the portal."""
    bed = await run.subskill(SET_RESPAWN, {"near": "here"})
    chest = await run.subskill(PLACE_SPARE_KIT, {"near": "here"})
    away = bearing_to(ring.center[0] + 0.5, ring.center[1] + 0.5, entry.x, entry.z)
    for turn in (0.0, 90.0, -90.0):
        if chest.status.is_success or chest.reason not in ("survival.chest_site", "survival.cell_unplaceable"):
            break
        s, pos = await position(run)
        tx, tz = point_along(pos.x, pos.z, wrap_degrees(away + turn), 3.0)
        run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 0.8))
        chest = await run.subskill(PLACE_SPARE_KIT, {"near": "here"})
    if not bed.status.is_success and bed.reason == "survival.bed_site":
        s, pos = await position(run)
        tx, tz = point_along(pos.x, pos.z, away, 3.0)
        run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 0.8))
        bed = await run.subskill(SET_RESPAWN, {"near": "here"})
    return bed, chest


PORTAL_ROOM = EndgameSkill(
    endgame_spec(
        NAME_PORTAL_ROOM,
        "Portal room in order: spawner, block in the lava, frames but one, respawn bed, spare chest, last eye",
        PortalRoomParams,
        6000,
        24000,
        tags=("uses_bed", "open_chest", "lava_adjacent", "melee", "combat"),
        phases=("stronghold",),
        milestones=("stronghold.spawner_broken", "stronghold.frames_filled_but_one", "stronghold.respawn_set", "stronghold.chest_placed", "stronghold.portal_active"),
        dimension=Dimension.OVERWORLD,
    ),
    _portal_room,
)


# --- endgame.fill_frames_but_one (INV-B) -----------------------------------------------------------------------------


async def _fill_frames_but_one(run: EndgameRun, p: object) -> Outcome:
    await require_dimension(run, Dimension.OVERWORLD)
    ring = await read_ring(run)
    await refresh_states(run, ring)  # read_ring leaves every state unknown
    if ring.filled >= run.efacts.frame_count - 1:
        run.add_evidence([(await run.snap(ObsChannel.DETECTIONS)).detection_evidence(f"{ring.filled} frames already filled")])
        return run.succeeded(f"{ring.filled} frames already filled")
    await fill_frames(run, ring, leave=1)
    if ring.filled < run.efacts.frame_count - 1:
        raise SkillFailure("endgame.frame_fill_failed", f"{ring.filled} frames filled", partial=bool(run.evidence))
    return run.succeeded(f"{ring.filled} of {run.efacts.frame_count} frames filled; one left for the last eye")


FILL_FRAMES_BUT_ONE = EndgameSkill(
    endgame_spec(
        NAME_FILL_FRAMES,
        "INV-B: put eyes into every End portal frame but one, at once",
        None,
        1200,
        4800,
        tags=('lava_adjacent', 'melee', 'combat'),
        phases=("stronghold",),
        milestones=("stronghold.frames_filled_but_one",),
        dimension=Dimension.OVERWORLD,
    ),
    _fill_frames_but_one,
)

__all__ = [
    "FILL_FRAMES_BUT_ONE",
    "interior_is_portal",
    "portal_block_dets",
    "FrameRing",
    "PORTAL_ROOM",
    "PortalRoomParams",
    "break_spawner",
    "cover_lava",
    "fill_frames",
    "place_eye",
    "portal_active",
    "read_ring",
    "refresh_states",
]
