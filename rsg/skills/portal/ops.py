"""Verified bucket operations and the per-cell cast cycle of the portal set piece.

Everything here acts through the motor primitives and verifies from what perception reads
afterwards:

* :func:`pour` empties a filled bucket against a block face: the hotbar shows the filled bucket
  gone (HUD count evidence) and the F3 targeted fluid / block shows what is now in the cell;
* :func:`scoop` fills an empty bucket from an aimed fluid cell: the hotbar shows the empty bucket
  gone and the filled one present;
* :func:`cast_cell` is one cell of the frame: water in the contact cell **first** (verified on
  F3 before any lava moves: ``gate.portal.water_before_lava``), then lava into the target, then
  the water scooped straight back. The water lives only for the few ticks of the pour, so it
  never spreads out of the frame plane (fact ``fluid.water_flow_interval_ticks``). A
  cobblestone or stone result is mined and recast; lava that did not solidify is scooped back.
  When anything in the cycle fails after the water went in, :func:`clear_water` scoops every
  source this call placed back (best effort, only while the body may still be driven) and the
  water check is withdrawn, so the ``portal.frame_cell`` signal never outlives the water.

Timing: the aims of the cycle use the motor's move-pause-check (``stepping=None``: the
config's default, on in the pause tier), so in the pause tier the world advances only while a
mouse move, a click or a capture runs, never while the agent decides. The water's lifetime in
world ticks is therefore the sum of the action steps between the water pour and the scoop, not
the agent's latency (``CellCast.ticks_water_alive`` records it per cell). A contact outside
the trench (in the open frame plane) is guarded by :func:`water_window_ticks`: when the water
already stood longer than that before the lava pour, the lava goes back and the water is
scooped without pouring; when the scoop came later than that, the cell is finished but the
cast stops. Either ends with ``portal.water_window`` (a realtime-tier cast whose latency
cannot keep the window stops after one cell instead of flooding the site cell after cell).

Lava supply (:class:`CastState`): with two buckets the spare one carries a trip's lava; with a
single bucket the water is parked in the trench while the bucket fetches lava into the
reservoir pit in front of the frame, from which the cycle then scoops.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Iterable

from rsg.core.units import BlockPos, Vec3, yaw_to
from rsg.motor import MotorAbort
from rsg.core.observation import ObsChannel
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import BlockFace, Face, facing_toward, feet_block
from rsg.motor.primitives.blocks import CellState, aim_at_block
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure

from ..overworld.base import FieldRun
from ..overworld.route import Box, cell_box, route_around, route_out_and_around
from .events import CellCast, FrameCellChecked
from .frame import CastStep, FramePlan, contact_touches, plan_cells, water_contact
from .pool import EYE_OVER_SURFACE, LavaPool, scoop_options, surface_above_eye
from .scan import lava_reading, sweep_for_lava, verify_lava

WATER_BUCKET = "minecraft:water_bucket"
LAVA_BUCKET = "minecraft:lava_bucket"
BUCKET = "minecraft:bucket"
OBSIDIAN = "minecraft:obsidian"
RECAST_RESULTS = frozenset({"minecraft:cobblestone", "minecraft:stone"})
HAZARDS = ObsChannel.HAZARDS
REACH_MARGIN = 0.2
NEAR_POOL_STAND_GAP = 1.0
FRONT_STAND_GAP = 1.3
"""Minimal safety: the first tier of scoop stands, those in front of the frame (within FRONT_STAND_WALK of its pillar
stand), may stand this near the lava (the walk's own stop for lava ahead lies nearer)."""
FRONT_STAND_WALK = 5.5
"""Minimal safety's scoop stands when none at the lava margin reaches a source: the feet point this far from the
nearest lava cell (the hitbox 0.7 b off it)."""


class LavaSupply(StrEnum):
    TWO_BUCKETS = "two_buckets"  # a spare bucket carries the trip's lava to the frame
    RESERVOIR = "reservoir"  # one bucket: the trip's lava waits in the reservoir pit


@dataclass
class BucketCounts:
    water: int | None
    lava: int | None
    empty: int | None

    @property
    def total(self) -> int | None:
        if self.water is None or self.lava is None or self.empty is None:
            return None
        return self.water + self.lava + self.empty


@dataclass
class CastState:
    """What one cast call knows: the plan, the pool, the supply mode and the cells it has read."""

    plan: FramePlan
    pool: LavaPool
    supply: LavaSupply
    solid: dict[BlockPos, bool] = field(default_factory=dict)
    reservoir_full: bool = False
    pillar_present: bool = False
    trips: int = 0
    water_placements: int = 0
    water_cells: set[BlockPos] = field(default_factory=set)  # sources this call placed and has not scooped
    cast: dict[str, str] = field(default_factory=dict)  # label -> block id read after the pour
    recasts: dict[str, int] = field(default_factory=dict)
    water_ticks: list[int] = field(default_factory=list)
    raised_noted: bool = False  # the outcome already says the pool is scooped from a step (a raised pool)
    raised_read: bool = False  # the pool was read again from a step above its rim
    bad_stands: set[BlockPos] = field(default_factory=set)  # scoop stands a walk could not reach (kept across trips)

    def is_solid(self, b: BlockPos) -> bool | None:
        return self.solid.get(b)


# --- reading -----------------------------------------------------------------------------------------------------


async def bucket_counts(run: FieldRun) -> BucketCounts:
    """Bucket counts from the HUD hotbar plus the verified inventory beyond it."""
    s = await run.snap(HUD)
    inv = run.view.inventory
    out: list[int | None] = []
    for item in (WATER_BUCKET, LAVA_BUCKET, BUCKET):
        hb = s.hotbar_count(item)
        led = inv.count(item)
        if hb is None and led is None:
            out.append(None)
        else:
            out.append(max(hb or 0, led or 0))
    return BucketCounts(*out)


async def look_at(run: FieldRun, point: Vec3) -> Snapshot:
    """Aim at a point with the motor's move-pause-check (pause tier: the world runs only during
    each correction step, so deciding costs the contact water no ticks)."""
    s, feet = await run.feet()
    eye = run.mc.eye(feet)
    goal = facing_toward(eye, point, s.facing.yaw if s.facing else 0.0)
    r = await run.m.aim.look_to(goal, tol_deg=run.pcfg.aim_tol_deg, stepping=None)
    run.keep(r)
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    return await run.snap(F3)


_NORMALS: tuple[tuple[int, int, int], ...] = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def fluid_aim_points(eye: Vec3, cell: BlockPos, solid: dict[BlockPos, bool] | None = None) -> list[Vec3]:
    """Points inside ``cell`` to aim at for its fluid: just inside each face the eye sees (the
    corner nearest the eye first), the surface, the centre; points with a clear ray (known solid
    cells) come first."""
    c = Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)
    sx = 1.0 if eye.x > c.x + 0.5 else (-1.0 if eye.x < c.x - 0.5 else 0.0)
    sy = 1.0 if eye.y > c.y + 0.5 else (-1.0 if eye.y < c.y - 0.5 else 0.0)
    sz = 1.0 if eye.z > c.z + 0.5 else (-1.0 if eye.z < c.z - 0.5 else 0.0)
    pts = [Vec3(c.x + 0.38 * sx, c.y + 0.38 * sy, c.z + 0.38 * sz)]
    for nx, ny, nz in _NORMALS:
        fc = Vec3(c.x + 0.5 * nx, c.y + 0.5 * ny, c.z + 0.5 * nz)
        if (eye.x - fc.x) * nx + (eye.y - fc.y) * ny + (eye.z - fc.z) * nz > 0.01:
            pts.append(Vec3(c.x + 0.4 * nx, c.y + 0.4 * ny, c.z + 0.4 * nz))
    pts += [Vec3(c.x, cell.y + 0.85, c.z), c]
    if solid is not None:
        pts.sort(key=lambda p: (0 if ray_clear(solid, eye, p, {cell}) else 1, eye.distance(p)))
    return pts


async def fluid_at(run: FieldRun, cell: BlockPos, fluid: str, solid: dict[BlockPos, bool] | None = None, *, tries: int = 3) -> Snapshot | None:
    """Look at ``cell``; the snapshot when F3's targeted fluid is ``fluid`` in that cell, else None."""
    _, feet = await run.feet()
    for pt in fluid_aim_points(run.mc.eye(feet), cell, solid)[:tries]:
        try:
            s = await look_at(run, pt)
        except SkillFailure:
            continue
        tf = s.targeted_fluid
        if tf is not None and tf[0] == cell and fluid in tf[1]:
            return s
    return None


async def block_in(run: FieldRun, cell: BlockPos) -> tuple[CellState, str | None]:
    """Probe ``cell`` from F3 (solid id, fluid id, empty, occluded or unknown)."""
    p = await run.m.blocks.probe(cell)
    return p.state, p.block_id


# --- bucket actions ----------------------------------------------------------------------------------------------


async def _aim_any(run: FieldRun, faces: Iterable[BlockFace]) -> tuple[Snapshot, BlockFace]:
    tried: list[str] = []
    for bf in faces:
        try:
            s, _ = await aim_at_block(run.mc, bf.block, want_face=bf.face, stepping=None)
            return s, bf
        except MotorAbort as abort:
            tried.append(f"{bf.face.name.lower()} of {bf.block.x},{bf.block.y},{bf.block.z}: {abort.result.reason} {abort.result.data.get('occluder', '')}")
            continue
    raise SkillFailure("portal.pour_failed", "no face into the cell could be aimed: " + "; ".join(tried or ["no face"]), partial=bool(run.evidence))


async def pour(run: FieldRun, item: str, faces: list[BlockFace]) -> tuple[Snapshot, BlockFace]:
    """Empty the filled bucket ``item`` against the first aimable face; verified by the hotbar."""
    if not faces:
        raise SkillFailure("portal.pour_failed", "no solid face beside the cell", partial=bool(run.evidence))
    run.require(await run.m.items.select(item))
    s, bf = await _aim_any(run, faces)
    r = await run.m.items.use(1, expect_count_delta=-1, allow_lava=item == LAVA_BUCKET)
    run.keep(r)
    if not r.ok:
        raise SkillFailure("portal.pour_failed", f"{item}: {r.reason} {r.detail}", partial=bool(run.evidence))
    return await run.snap(F3, HUD), bf


def fluid_point(plan: FramePlan | None, cell: BlockPos) -> Vec3:
    """Where to aim at a fluid in ``cell``: near the surface for cells sunk in the floor (the
    trench, the reservoir, a pool), the centre for cells in the open frame plane."""
    sunk = plan is None or plan.site.local(cell)[1] <= 0
    return Vec3(cell.x + 0.5, cell.y + (0.85 if sunk else 0.5), cell.z + 0.5)


async def scoop(run: FieldRun, cell: BlockPos, fluid: str, solid: dict[BlockPos, bool] | None = None, *, tries: int = 4) -> bool:
    """Fill an empty bucket from the ``fluid`` source in ``cell``. True when the hotbar shows it.

    The aim is verified on F3 first (the targeted fluid is ``fluid``); a bucket fills from the
    first *source* on its ray, so flowing fluid in front of the cell does not matter.
    """
    filled = WATER_BUCKET if fluid == "water" else LAVA_BUCKET
    sel = await run.m.items.select(BUCKET)
    run.keep(sel)
    if not sel.ok:
        raise SkillFailure("portal.no_bucket", f"no empty bucket: {sel.reason}", partial=bool(run.evidence))
    before = (await run.snap(HUD)).hotbar_count(filled)
    _, feet = await run.feet()
    for pt in fluid_aim_points(run.mc.eye(feet), cell, solid)[:tries]:
        try:
            s = await look_at(run, pt)
        except SkillFailure:
            continue
        tf = s.targeted_fluid
        if tf is None or fluid not in tf[1]:
            continue
        run.add_evidence([s.f3_evidence(f"targeted fluid {tf[1]} at {tf[0].x},{tf[0].y},{tf[0].z}")])
        r = await run.m.items.use(1, expect_count_delta=-1)
        run.keep(r)
        # judged by the filled bucket, read again while the frame lags (the use's own count check can miss it)
        for k in range(4):
            s2 = await run.snap(HUD)
            after = s2.hotbar_count(filled)
            if (before is not None and after is not None and after > before) or (s2.held_item() == filled and not r.ok):
                run.add_evidence([s2.hud_evidence(f"{filled}: {before} -> {after} (held {s2.held_item()})", before=before, after=after)])
                return True
            if r.ok and before is not None and after is not None:
                break
            await run.mc.wait(1)
        return False
    return False


# --- geometry helpers ----------------------------------------------------------------------------------------------


def water_window_ticks(run: FieldRun) -> int:
    """Longest a contact water source in the open frame plane may stand (see the module
    docstring): the config's value, else fact ``fluid.water_flow_interval_ticks`` times the cells
    between the frame plane and the reservoir pit, so flowing water cannot have reached it."""
    if run.pcfg.contact_water_max_ticks is not None:
        return run.pcfg.contact_water_max_ticks
    return run.ff.water_flow_interval_ticks * max(1, run.pcfg.reservoir_front_blocks - 1)


def contained(plan: FramePlan, contact: BlockPos) -> bool:
    """A contact cell sunk in the trench (local v <= 0): its water cannot leave the trench."""
    return plan.site.local(contact)[1] <= 0


def eye_at(run: FieldRun, stand: BlockPos, *, sneaking: bool = False) -> Vec3:
    return Vec3(stand.x + 0.5, stand.y + run.ff.eye_height(sneaking), stand.z + 0.5)


def ray_clear(solid: dict[BlockPos, bool], eye: Vec3, point: Vec3, ignore: set[BlockPos], *, margin: float = 0.06) -> bool:
    """No known-solid cell (other than ``ignore``) lies within ``margin`` of the segment from the
    eye to ``point`` (a thick ray: the aim converges only to a fraction of a degree)."""
    d = eye.distance(point)
    n = max(2, int(d / 0.05))
    offs = ((0.0, 0.0, 0.0), (margin, 0, 0), (-margin, 0, 0), (0, margin, 0), (0, -margin, 0), (0, 0, margin), (0, 0, -margin))
    for i in range(1, n):
        t = i / n
        x, y, z = eye.x + (point.x - eye.x) * t, eye.y + (point.y - eye.y) * t, eye.z + (point.z - eye.z) * t
        for ox, oy, oz in offs:
            c = BlockPos(math.floor(x + ox), math.floor(y + oy), math.floor(z + oz))
            if c not in ignore and solid.get(c) is True:
                return False
    return True


def face_reachable(run: FieldRun, stand: BlockPos, bf: BlockFace, solid: dict[BlockPos, bool] | None = None) -> bool:
    """The face is within reach, faces the eye, and (with ``solid``) one aim point has a clear ray."""
    eye = eye_at(run, stand)
    c = bf.center(0.02)
    if eye.distance(c) > run.ff.block_reach - REACH_MARGIN:
        return False
    dx, dy, dz = bf.face.normal
    # the eye must be on the outer side of the face
    if (eye.x - c.x) * dx + (eye.y - c.y) * dy + (eye.z - c.z) * dz <= 0.02:
        return False
    if solid is None:
        return True
    return any(ray_clear(solid, eye, p, {bf.block, bf.adjacent}) for p in bf.aim_points(inset=0.02))


def point_reachable(run: FieldRun, stand: BlockPos, pt: Vec3, solid: dict[BlockPos, bool] | None = None) -> bool:
    eye = eye_at(run, stand)
    if eye.distance(pt) > run.ff.block_reach - REACH_MARGIN:
        return False
    return solid is None or ray_clear(solid, eye, pt, {pt.block()})


def stand_point(stand: BlockPos) -> Vec3:
    return Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5)


def faces_toward(cell: BlockPos, solid: dict[BlockPos, bool], *, prefer: Face | None = None) -> list[BlockFace]:
    """Every face of a known-solid neighbour that points at ``cell`` (not the block above)."""
    out: list[BlockFace] = []
    for f in (Face.DOWN, Face.NORTH, Face.SOUTH, Face.EAST, Face.WEST):
        dx, dy, dz = f.normal
        n = cell.offset(dx, dy, dz)
        if solid.get(n) is True:
            out.append(BlockFace(n, f.opposite))
    if prefer is not None:
        out.sort(key=lambda bf: 0 if bf.face is prefer else 1)
    return out


# --- walking ---------------------------------------------------------------------------------------------------------


async def walk_legs(run: FieldRun, points: list[Vec3], *, tol: float = 0.35) -> None:
    """Walk through ``points`` (the last one with ``tol``); a failed leg stops with its reason."""
    for i, p in enumerate(points):
        last = i == len(points) - 1
        r = await run.m.move.walk_to(p, tol if last else 0.6)
        run.keep(r)
        if not r.ok:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))


def keep_out_boxes(run: FieldRun, st: "CastState") -> list[Box]:
    """Boxes the walks go round: the pool and the reservoir pit, grown by the lava margin."""
    clearance = run.risk.lava_avoid_margin_blocks + 0.2
    out: list[Box] = []
    pb = cell_box(st.pool.cells, clearance)
    if pb is not None:
        out.append(pb)
    if st.plan.reservoir:
        rb = cell_box([st.plan.reservoir_cell()], clearance)
        assert rb is not None
        out.append(rb)
        pb2 = cell_box([st.plan.parking_cell()], 0.3)
        assert pb2 is not None
        out.append(pb2)
    return out


def legs_to(run: FieldRun, st: "CastState", here: Vec3, goal: Vec3) -> list[Vec3]:
    return route_out_and_around(here, goal, keep_out_boxes(run, st))


# --- the cast cycle --------------------------------------------------------------------------------------------------


def stand_for(run: FieldRun, st: CastState, faces: list[list[BlockFace]], points: list[Vec3]) -> BlockPos | None:
    """A frame stand from which one face of every group and every point is reachable."""
    best: tuple[float, BlockPos] | None = None
    for stand in st.plan.stands():
        if st.pillar_present and stand == st.plan.pillar_stand():
            continue
        body = {stand, stand.offset(0, 1, 0)}
        if any(st.solid.get(c) is True for c in body):
            continue
        ok = all(any(face_reachable(run, stand, bf, st.solid) for bf in group) for group in faces) and all(
            any(point_reachable(run, stand, q, st.solid) for q in fluid_aim_points(eye_at(run, stand), p.block())) for p in points
        )
        if not ok:
            continue
        cost = sum(eye_at(run, stand).distance(p) for p in points) + sum(min(eye_at(run, stand).distance(bf.center()) for bf in g) for g in faces)
        if best is None or cost < best[0]:
            best = (cost, stand)
    return None if best is None else best[1]


async def go_stand(run: FieldRun, st: CastState, stand: BlockPos) -> None:
    s, feet = await run.feet()
    goal = stand_point(stand)
    if feet_block(feet) == stand and feet.horizontal_distance(goal) <= 0.35:
        return
    await walk_legs(run, legs_to(run, st, feet, goal), tol=0.3)


def parking_cell(st: CastState, step: CastStep) -> BlockPos:
    """Where a single bucket's water waits during a trip: the step's contact when it lies in the
    trench (contained, and it is the water the cycle needs), else the parking pit."""
    u, v = step.contact
    if v == 0:
        return st.plan.at(u, v)
    return st.plan.parking_cell()


async def lava_trip(run: FieldRun, st: CastState, *, into_reservoir: bool) -> None:
    """Fetch one bucket of lava from the pool (an empty bucket must be held). With
    ``into_reservoir`` the lava is poured into the reservoir pit afterwards.

    Scoop stands keep the lava margin from every lava cell; every capture at the pool adds the
    lava cells it shows (a pool is rarely seen whole from one place), and when no stand reaches
    a candidate the pool is swept again from where the player stands."""
    s, feet = await run.feet()
    margin = run.risk.lava_avoid_margin_blocks + 0.15
    blocked = plan_cells(st.plan)
    extra = [st.plan.reservoir_cell()] if (st.plan.reservoir and st.reservoir_full) else []
    swept = False
    # stands a walk could not reach stay ruled out for the whole cast (live-like v2 sim: the walk to the same three
    # stands behind a bank failed on every one of the 10 trips, 160 s of the cast)
    bad_stands = st.bad_stands
    level = st.plan.site.origin.y + 1
    # stands ranked by the walk from the frame, where every trip starts and ends (not from where a failed stand left
    # the player: live-like v1 sim, each miss on a bank drew the next try further along it)
    ps = st.plan.pillar_stand()
    home = Vec3(ps.x + 0.5, float(ps.y), ps.z + 0.5)
    # minimal safety (the pure arm: only the next step into lava stops): when no stand at the lava margin reaches a
    # source, stands nearer the lava are tried (live S2 v1: a pool in a pit, a lake on one side and banks two blocks
    # higher on two others; from the few stands at the margin's distance only 5 of its 20 sources were in reach)
    # tiers of (stand gap, longest walk from the frame): under minimal safety the stands right in front of the frame
    # come first, nearer the lava (the built site's scoop platform: a straight walk on a known floor; live-like v2 sim:
    # the margin's stands round a river pool were all blocked, 10 walks per trip), then the margin's anywhere, then
    # near stands anywhere
    gaps: list[tuple[float, float]] = [(margin, math.inf)]
    if run.mc.minimal and NEAR_POOL_STAND_GAP < margin:
        gaps = [(FRONT_STAND_GAP, FRONT_STAND_WALK), (margin, math.inf), (NEAR_POOL_STAND_GAP, math.inf)]
    got = False
    if surface_above_eye(st.pool, level, run.ff.eye_height(False)):
        # a raised pool: no stand at the frame's level sees a source; straight to the steps (the tiers below would
        # each come up empty and sweep the pool again on every trip: live-like v5 sim, 137 s for 10 trips)
        got = await raised_scoop(run, st, level, min(g for g, _ in gaps), home, blocked, bad_stands, extra)
        if got:
            gaps = []
    for gi, (gap, max_walk) in enumerate(gaps):
        if gi and gap < margin and max_walk == math.inf:
            run.note(f"no stand {margin:.1f} b from the lava reaches a source: stands {gap:.1f} b from it (minimal safety)")
        tried = skips = 0
        while tried < run.pcfg.pool_stand_max_tries:
            opts = scoop_options(
                st.pool,
                feet_y=level,
                eye_height=run.ff.eye_height(False),
                reach=run.ff.block_reach - REACH_MARGIN,
                stand_gap=gap,
                here=home,
                blocked=blocked,
                unsafe_stands=bad_stands,
                extra_lava=extra,
            )
            opts = [o for o in opts if o.walk <= max_walk]
            if not opts and max_walk != math.inf:
                break
            if not opts:
                if swept:
                    break
                swept = True
                sweep = await sweep_for_lava(run, pitches=(30.0, 50.0), step_deg=30.0)
                st.pool.add(sweep.cells)
                await verify_lava(run, st.pool, sweep.seeds, need=len(st.pool.cells) + 3, max_looks=run.pcfg.pool_verify_max_looks)
                continue
            opt = opts[0]
            if skips < 4 * run.pcfg.pool_stand_max_tries and await _ground_above(run, opt.stand_cell):
                # the stands are planned at the frame's feet level; a block in the feet or head cell says the ground
                # stands higher there (live S2 v1: a bank two blocks above the pool's rim, no source in reach): no walk
                skips += 1
                bad_stands.add(opt.stand_cell)
                continue
            tried += 1
            try:
                await walk_legs(run, legs_to(run, st, feet, opt.stand), tol=0.2)
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                bad_stands.add(opt.stand_cell)
                run.note(f"pool stand {opt.stand.x:.1f},{opt.stand.z:.1f}: {f.reason}")
                seen = [Vec3(*q) for q in f.data.get("lava", ()) if len(q) == 3]
                if seen:
                    # the walk saw lava the pool did not hold (a pool is rarely read whole; a live pixel reading never
                    # gives cells): read it on F3 and keep the next stands clear of it
                    await verify_lava(run, st.pool, seen, need=len(st.pool.cells) + len(seen), max_looks=len(seen) + 2)
                    extra += [q.block() for q in seen if q.block() not in st.pool.cells]
                s, feet = await run.feet()
                continue
            # where the ground at the stand stands higher or lower than planned the cell planned may be out of reach:
            # scoop the nearest source in reach from where the feet are, or give the stand up (the cell stays a
            # candidate: it was never tried)
            s, feet = await run.feet()
            cell = opt.cell
            if feet_block(feet).y != level:
                eye = run.mc.eye(feet)
                near = [c for c in st.pool.candidates() if eye.distance(st.pool.surface_point(c)) <= run.ff.block_reach]
                if not near:
                    bad_stands.add(opt.stand_cell)
                    run.note(f"pool stand {opt.stand.x:.1f},{opt.stand.z:.1f}: feet at Y {feet.y:.0f} (planned {level}), no source in reach")
                    if skips < 4 * run.pcfg.pool_stand_max_tries:
                        skips += 1
                        tried -= 1  # the ground's height, not the pool, ruled it out: the next stand is no retry
                    continue
                cell = min(near, key=lambda c: eye.distance(st.pool.surface_point(c)))
            ok = await scoop(run, cell, "lava")
            s = await run.snap(F3, HAZARDS)
            st.pool.add(lava_reading(s)[0])
            if ok:
                st.pool.mark_scooped(cell)
                st.trips += 1
                got = True
                break
            run.note(f"no lava from {cell.x},{cell.y},{cell.z}")
            st.pool.mark_dry(cell)
            s, feet = await run.feet()
        if got:
            break
    if not got and gaps and surface_above_eye(st.pool, level, run.ff.eye_height(False)):
        got = await raised_scoop(run, st, level, min(g for g, _ in gaps), home, blocked, bad_stands, extra)
    counts = await bucket_counts(run)
    if not counts.lava:
        raise SkillFailure("portal.pool_too_small", f"no lava scooped: {st.pool.remaining} candidate sources left of {len(st.pool.cells)} cells read ({len(st.pool.scooped)} scooped, {len(st.pool.dry)} dry): find_lava beside the pool to read more cells, then build_portal resumes the frame", partial=bool(run.evidence))
    if into_reservoir:
        r = st.plan.reservoir_cell()
        faces = faces_toward(r, st.solid, prefer=st.plan.site.front.opposite.face)
        stand = stand_for(run, st, [faces], [])
        if stand is None:
            raise SkillFailure("portal.pour_failed", "no stand reaches the reservoir", partial=bool(run.evidence))
        await go_stand(run, st, stand)
        s, _ = await pour(run, LAVA_BUCKET, _visible_first(run, stand, faces, st.solid))
        tf = s.targeted_fluid
        if tf is None or tf[0] != r or "lava" not in tf[1]:
            # the pour verified by the hotbar; the fluid read is a second look
            got = await fluid_at(run, r, "lava", st.solid)
            if got is None:
                raise SkillFailure("portal.pour_failed", "the reservoir shows no lava after the pour", partial=bool(run.evidence))
        st.reservoir_full = True


RAISED_STEPS = (1, 2)
"""Step heights (blocks above the frame's feet level) a raised-pool scoop stand is built to, lowest first."""


async def raised_scoop(run: FieldRun, st: CastState, level: int, gap: float, home: Vec3, blocked: set[BlockPos], bad_stands: set[BlockPos], extra: list[BlockPos]) -> bool:
    """Scoop a pool whose surface lies above the eye at the frame's feet level (a raised pool behind its rim: live S2
    v5 114939, the mod's pool stood 2 blocks proud of the valley floor; no stand at the valley floor sees a source):
    from a step. A stand at ``level + k`` (k = 1, then 2) that keeps the lava gap and sees a source over the rim is
    walked to at the frame's level and pillared up to (scaffold blocks); a step already standing there from an earlier
    trip is walked onto. The steps stay for the next trips. True when a lava bucket was filled."""
    from rsg.skills.survival.builder import Builder

    eye_h = run.ff.eye_height(False)
    for k in RAISED_STEPS:
        opts = scoop_options(st.pool, feet_y=level + k, eye_height=eye_h, reach=run.ff.block_reach - REACH_MARGIN, stand_gap=gap, here=home, blocked=blocked, unsafe_stands=bad_stands, extra_lava=extra)
        tried = 0
        for opt in opts:
            if tried >= run.pcfg.pool_stand_max_tries:
                break
            col = opt.stand_cell
            if col in bad_stands:
                continue
            if await _ground_above(run, col):
                bad_stands.add(col)  # the ground (or a block) stands in the stand's feet or head cell there
                continue
            tried += 1
            s, feet = await run.feet()
            try:
                fb = feet_block(feet)
                if (fb.x, fb.z) != (col.x, col.z):
                    await walk_legs(run, legs_to(run, st, feet, Vec3(col.x + 0.5, float(level), col.z + 0.5)), tol=0.3)
                    s, feet = await run.feet()
                    fb = feet_block(feet)
                    if (fb.x, fb.z) != (col.x, col.z):
                        raise SkillFailure("motor.no_progress", f"ended at {feet.x:.1f},{feet.z:.1f}, not on the step column {col.x},{col.z}")
                if fb.y != level + k:
                    up = level + k - fb.y
                    if up > 0:
                        item = await Builder(run, materials=run.pcfg.scaffold_blocks).material()
                        r = await run.m.move.pillar_up(up, item)
                        run.keep(r)
                        if not r.ok:
                            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                bad_stands.add(col)
                run.note(f"raised pool stand {col.x},{level + k},{col.z}: {f.reason}")
                continue
            if not st.raised_read:
                # the pool as seen from above the rim: from the ground only the cells find_lava read from its pillar
                # were known (live-like v5 sim: 10 of 20, the cast ran out with sources left unread)
                st.raised_read = True
                c0 = st.pool.center()
                sweep = await sweep_for_lava(run, pitches=(30.0, 50.0), step_deg=30.0, center_yaw=yaw_to(feet, c0) if c0 is not None else None, span_deg=180.0)
                st.pool.add(sweep.cells)
                await verify_lava(run, st.pool, sweep.seeds, need=len(st.pool.cells) + 10, max_looks=run.pcfg.pool_verify_max_looks)
            s, feet = await run.feet()
            eye = run.mc.eye(feet)
            near = sorted((c for c in st.pool.candidates() if eye.distance(st.pool.surface_point(c)) <= run.ff.block_reach and st.pool.surface_point(c).y < eye.y - EYE_OVER_SURFACE), key=lambda c: eye.distance(st.pool.surface_point(c)))
            cell = None
            for c in ([opt.cell] if opt.cell in near else []) + [c for c in near if c != opt.cell][:3]:
                if await fluid_at(run, c, "lava") is not None:
                    cell = c  # the F3 fluid line reaches it from here (the rim hides some cells: never "dry" for that)
                    break
            if cell is None:
                bad_stands.add(col)
                run.note(f"raised pool stand {col.x},{level + k},{col.z}: feet at Y {feet.y:.0f}, no source in sight above the rim")
                continue
            ok = await scoop(run, cell, "lava")
            s = await run.snap(F3, HAZARDS)
            st.pool.add(lava_reading(s)[0])
            if ok:
                st.pool.mark_scooped(cell)
                st.trips += 1
                if not st.raised_noted:
                    st.raised_noted = True
                    run.note(f"the pool's surface lies above the eye at the frame's level (a raised pool): scooping from a {k}-block step at {col.x},{level + k},{col.z}")
                return True
            run.note(f"no lava from {cell.x},{cell.y},{cell.z} (raised stand)")
            st.pool.mark_dry(cell)
    return False


async def _ground_above(run: FieldRun, cell: BlockPos) -> bool:
    """F3 reads a block (not a plant) in ``cell``, a planned stand's feet cell, or in the head cell above it (a feet
    cell buried in a bank is hidden, its top block is not)."""
    for c in (cell, cell.offset(0, 1, 0)):
        state, bid = await block_in(run, c)
        if state is CellState.SOLID and bid is not None and not any(fnmatch.fnmatchcase(bid, p) for p in run.cfg.non_solid_block_patterns if "leaves" not in p):
            return True
    return False


def _visible_first(run: FieldRun, stand: BlockPos, faces: list[BlockFace], solid: dict[BlockPos, bool] | None = None) -> list[BlockFace]:
    return sorted(faces, key=lambda bf: 0 if face_reachable(run, stand, bf, solid) else 1)


async def ensure_lava(run: FieldRun, st: CastState, step: CastStep) -> None:
    """Make lava available for the next pour: a held lava bucket (two buckets) or a full reservoir."""
    counts = await bucket_counts(run)
    if st.supply is LavaSupply.TWO_BUCKETS:
        if counts.lava:
            return
        if not counts.empty:
            raise SkillFailure("portal.no_bucket", "no empty bucket for the trip", partial=bool(run.evidence))
        await lava_trip(run, st, into_reservoir=False)
        return
    if st.reservoir_full:
        return
    parked: BlockPos | None = None
    if counts.water:
        parked = parking_cell(st, step)
        faces = faces_toward(parked, st.solid, prefer=st.plan.site.front_face)
        stand = stand_for(run, st, [faces], [])
        if stand is None:
            raise SkillFailure("portal.pour_failed", f"no stand reaches the parking cell {parked}", partial=bool(run.evidence))
        await go_stand(run, st, stand)
        await pour(run, WATER_BUCKET, _visible_first(run, stand, faces, st.solid))
        st.water_placements += 1
        st.water_cells.add(parked)
    elif counts.lava:
        # a lava bucket in hand already: straight into the reservoir
        await return_lava(run, st)
        return
    elif not counts.empty:
        raise SkillFailure("portal.no_bucket", "no bucket held", partial=bool(run.evidence))
    await lava_trip(run, st, into_reservoir=True)
    if parked is not None and parked != st.plan.at(*step.contact):
        stand = stand_for(run, st, [], [fluid_point(st.plan, parked)])
        if stand is not None:
            await go_stand(run, st, stand)
        if not await scoop(run, parked, "water", st.solid):
            raise SkillFailure("portal.no_water", f"the parked water at {parked} could not be scooped back", partial=bool(run.evidence))
        st.water_cells.discard(parked)


def _publish_check(run: FieldRun, step_target: BlockPos, contact: BlockPos | None, ready: bool, only_below: bool) -> None:
    run.publish(
        FrameCellChecked(
            skill=run.name,
            dimension="minecraft:overworld",
            target=(step_target.x, step_target.y, step_target.z),
            contact=None if contact is None else (contact.x, contact.y, contact.z),
            water_in_or_beside=ready,
            water_only_below=only_below,
            tick=run.now_tick(),
        )
    )


def withdraw_check(run: FieldRun, target: BlockPos, contact: BlockPos | None) -> None:
    """Publish that water is no longer verified around ``target`` (the gate closes again)."""
    _publish_check(run, target, contact, False, False)


async def return_lava(run: FieldRun, st: CastState) -> None:
    """Pour the held lava bucket into the reservoir pit (one-bucket mode) from a stand that
    reaches one of its faces: the current one when it does, else the nearest frame stand."""
    r = st.plan.reservoir_cell()
    faces = faces_toward(r, st.solid, prefer=st.plan.site.front.opposite.face)
    _, feet = await run.feet()
    here = feet_block(feet)
    stand: BlockPos | None = here if here in st.plan.stands() and any(face_reachable(run, here, bf, st.solid) for bf in faces) else stand_for(run, st, [faces], [])
    if stand is None:
        raise SkillFailure("portal.pour_failed", "no stand reaches the reservoir", partial=bool(run.evidence))
    await go_stand(run, st, stand)
    await pour(run, LAVA_BUCKET, _visible_first(run, stand, faces, st.solid))
    st.reservoir_full = True


def _why(exc: BaseException) -> str:
    if isinstance(exc, SkillFailure):
        return exc.reason
    if isinstance(exc, MotorAbort):
        return exc.result.reason
    return type(exc).__name__


async def clear_water(run: FieldRun, st: CastState) -> list[BlockPos]:
    """Best effort after a failure: scoop back every water source this call placed and has not
    scooped (a lava bucket held in one-bucket mode goes back into the reservoir first, to free
    the bucket). Acts only while the body may still be driven. Returns the cells still holding
    this call's water (each one also noted)."""
    if st.water_cells and run.can_act():
        try:
            # the hotbar as read now (the ledger may still list the bucket as it was before the
            # failed cycle filled it)
            hud = await run.snap(HUD)
            empty, lava = hud.hotbar_count(BUCKET), hud.hotbar_count(LAVA_BUCKET)
            if not empty and lava and st.supply is LavaSupply.RESERVOIR and st.plan.reservoir and not st.reservoir_full:
                await return_lava(run, st)
        except (SkillFailure, MotorAbort) as exc:
            run.note(f"cleanup: lava not returned ({_why(exc)})")
        for cell in sorted(st.water_cells, key=lambda c: (-c.y, c.x, c.z)):
            if not run.can_act():
                break
            try:
                back = await _scoop_back(run, st, cell)
            except (SkillFailure, MotorAbort) as exc:
                run.note(f"cleanup: water at {cell.x},{cell.y},{cell.z} not scooped ({_why(exc)})")
                continue
            if back is not None:
                st.water_cells.discard(cell)
    for cell in sorted(st.water_cells, key=lambda c: (c.x, c.y, c.z)):
        run.note(f"water left at {cell.x},{cell.y},{cell.z} after the failure")
    return sorted(st.water_cells, key=lambda c: (c.x, c.y, c.z))


async def cast_cell(run: FieldRun, st: CastState, step: CastStep) -> str:
    """Cast one frame cell (water first, lava, water back). Returns the block id read in the cell.

    Any failure inside an attempt (a pour, a scoop, an aim, a walk) first clears the water the
    call placed (:func:`clear_water`) and withdraws the cell's water check, then propagates."""
    plan = st.plan
    target = plan.at(*step.target)
    contact = plan.at(*step.contact)
    if not contact_touches(target, contact):
        raise ValueError(f"{step.label}: contact {contact} does not touch {target} on a side or the top")
    attempt = 0
    while True:
        attempt += 1
        try:
            got = await _cast_attempt(run, st, step, target, contact, attempt)
        except BaseException as exc:
            withdraw_check(run, target, contact)
            if isinstance(exc, (SkillFailure, MotorAbort)):
                await clear_water(run, st)
            raise
        if got is not None:
            return got


async def _cast_attempt(run: FieldRun, st: CastState, step: CastStep, target: BlockPos, contact: BlockPos, attempt: int) -> str | None:
    """One attempt of the touch cycle: the block id when the cell reads obsidian, None to recast."""
    plan = st.plan
    state, bid = await block_in(run, target)
    if state is CellState.SOLID and bid == OBSIDIAN:
        st.cast[step.label] = OBSIDIAN
        return OBSIDIAN
    if state is CellState.SOLID and bid in RECAST_RESULTS:
        await _mine_out(run, st, target, step)
    elif state is CellState.SOLID:
        raise SkillFailure("portal.interior_blocked", f"{step.label} at {target} holds {bid}", partial=bool(run.evidence))
    elif state is CellState.FLUID and bid is not None and "lava" in bid:
        raise SkillFailure("portal.lava_left", f"{step.label} at {target} holds lava before the pour", partial=bool(run.evidence))
    await ensure_lava(run, st, step)
    lava_faces = plan.faces_into(target, st.is_solid)
    water_faces = plan.faces_into(contact, st.is_solid)
    pts: list[Vec3] = [fluid_point(plan, contact)]
    if st.supply is LavaSupply.RESERVOIR:
        pts.append(fluid_point(plan, plan.reservoir_cell()))
    groups = [lava_faces] + ([water_faces] if water_faces else [])
    stand = stand_for(run, st, groups, pts)
    if stand is None:
        raise SkillFailure("portal.pour_failed", f"no stand reaches {step.label}, its contact and the lava", partial=bool(run.evidence))
    await go_stand(run, st, stand)
    # 1. water first (unless it waits there already, parked in the trench)
    t_water: int | None = None
    s_w = await fluid_at(run, contact, "water", st.solid) if contact in st.water_cells else None
    if s_w is None:
        counts = await bucket_counts(run)
        if not counts.water:
            raise SkillFailure("portal.no_water", "no water bucket for the contact water", partial=bool(run.evidence))
        s_w, _ = await pour(run, WATER_BUCKET, _visible_first(run, stand, water_faces, st.solid))
        t_water = run.now_tick()
        st.water_placements += 1
        st.water_cells.add(contact)
        tf = s_w.targeted_fluid
        if tf is None or "water" not in tf[1] or tf[0] not in (contact, target):
            s_w = await fluid_at(run, contact, "water", st.solid)
    else:
        t_water = run.now_tick()
    wc = water_contact(target, [contact] if s_w is not None else [])
    _publish_check(run, target, contact, wc.water_in_or_beside, wc.water_only_below)
    if s_w is None or not wc.ready:
        raise SkillFailure("portal.water_not_ready", f"no water read in the contact cell {contact} for {step.label}", partial=bool(run.evidence))
    run.add_evidence([s_w.f3_evidence(f"water in {contact.x},{contact.y},{contact.z} beside {step.label} before the lava")])
    guarded = not contained(plan, contact)
    window = water_window_ticks(run)
    # 2. lava into the target
    if st.supply is LavaSupply.RESERVOIR:
        if not await scoop(run, plan.reservoir_cell(), "lava", st.solid):
            st.reservoir_full = False
            raise SkillFailure("portal.scoop_failed", "the reservoir did not fill the bucket", partial=bool(run.evidence))
        st.reservoir_full = False
    if guarded and t_water is not None and run.now_tick() - t_water > window:
        # the water stood too long already: no lava onto water that may be spreading (the
        # failure path returns the lava to the reservoir and scoops the water back)
        raise SkillFailure("portal.water_window", f"{step.label}: the contact water stood {run.now_tick() - t_water} ticks before the lava pour (window {window})", partial=bool(run.evidence))
    s_l, _ = await pour(run, LAVA_BUCKET, _visible_first(run, stand, lava_faces, st.solid))
    result = s_l.targeted_block_id if s_l.targeted_block == target else None
    tf = s_l.targeted_fluid
    lava_left = tf is not None and tf[0] == target and "lava" in tf[1] and result is None
    if result is None and not lava_left:
        st2, bid2 = await block_in(run, target)
        if st2 is CellState.SOLID:
            result = bid2
        elif st2 is CellState.FLUID and bid2 is not None and "lava" in bid2:
            lava_left = True
    # 3. lava that did not solidify goes back first (the bucket is empty right now)
    if lava_left:
        got = await scoop(run, target, "lava", st.solid)
        if got and st.supply is LavaSupply.RESERVOIR:
            await return_lava(run, st)
    # 4. the water straight back
    back = await _scoop_back(run, st, contact)
    if back is None:
        raise SkillFailure("portal.scoop_failed", f"the contact water at {contact.x},{contact.y},{contact.z} could not be scooped back", partial=bool(run.evidence))
    st.water_cells.discard(contact)
    if t_water is not None:
        st.water_ticks.append(back - t_water)
    run.publish(CellCast(skill=run.name, label=step.label, target=(target.x, target.y, target.z), result=result or ("lava" if lava_left else "unknown"), attempt=attempt, ticks_water_alive=None if t_water is None else back - t_water))
    overrun = guarded and t_water is not None and back - t_water > window
    if result == OBSIDIAN:
        run.add_evidence([s_l.f3_evidence(f"{step.label} at {target.x},{target.y},{target.z} reads obsidian")])
        st.solid[target] = True
        st.cast[step.label] = OBSIDIAN
        if overrun:
            raise SkillFailure("portal.water_window", f"{step.label} cast, but its contact water stood {back - t_water} ticks (window {window}): the cast stops", partial=True)
        return OBSIDIAN
    if overrun:
        raise SkillFailure("portal.water_window", f"{step.label}: {result or 'lava'} and the contact water stood {back - t_water} ticks (window {window})", partial=bool(run.evidence))
    n = st.recasts.get(step.label, 0) + 1
    st.recasts[step.label] = n
    if n > run.pcfg.recast_budget or not run.ff.recast_on_cobble:
        reason = "portal.lava_left" if lava_left else ("portal.cobble_result" if result in RECAST_RESULTS else "portal.recast_exhausted")
        raise SkillFailure(reason, f"{step.label}: {result or 'lava'} after {n} attempt(s)", partial=bool(run.evidence))
    run.note(f"{step.label}: {result or 'lava'}; recast {n}")
    return None


async def _scoop_back(run: FieldRun, st: CastState, contact: BlockPos) -> int | None:
    """Scoop the contact water back into the bucket; the tick it left the world (None if it did
    not). Tries from the current stand, then from the other stands that see the cell: water left
    in the open frame plane would spread."""
    for attempt in range(run.pcfg.scoop_attempts):
        if await scoop(run, contact, "water", st.solid):
            return run.now_tick()
        if attempt == 0 and await fluid_at(run, contact, "water", st.solid) is None:
            # not seen from here: try another stand that has a clear line to the cell
            _, feet = await run.feet()
            here = feet_block(feet)
            for stand in st.plan.stands():
                if stand == here or (st.pillar_present and stand == st.plan.pillar_stand()):
                    continue
                if any(ray_clear(st.solid, eye_at(run, stand), p, {contact}) and eye_at(run, stand).distance(p) <= run.ff.block_reach - REACH_MARGIN for p in fluid_aim_points(eye_at(run, stand), contact)):
                    await go_stand(run, st, stand)
                    break
            else:
                return None
    return None


async def check_contact(run: FieldRun, st: CastState, step: CastStep) -> tuple[BlockPos, BlockPos, Snapshot]:
    """A water-only check of ``step`` (no lava moves): water poured into its contact cell, read
    on F3 in or beside the target (published as the cell's water check), then scooped straight
    back. Used to re-open the gate for a resumed cast when the next contact is not contained in
    the trench. Returns (target, contact, the snapshot that read the water)."""
    plan = st.plan
    target = plan.at(*step.target)
    contact = plan.at(*step.contact)
    counts = await bucket_counts(run)
    if not counts.water:
        raise SkillFailure("portal.no_water", "no water bucket for the contact check", partial=bool(run.evidence))
    water_faces = plan.faces_into(contact, st.is_solid)
    stand = stand_for(run, st, [water_faces] if water_faces else [], [fluid_point(plan, contact)])
    if stand is None:
        raise SkillFailure("portal.pour_failed", f"no stand reaches the contact of {step.label}", partial=bool(run.evidence))
    try:
        await go_stand(run, st, stand)
        s_w, _ = await pour(run, WATER_BUCKET, _visible_first(run, stand, water_faces, st.solid))
        st.water_placements += 1
        st.water_cells.add(contact)
        tf = s_w.targeted_fluid
        seen: Snapshot | None = s_w if tf is not None and "water" in tf[1] and tf[0] == contact else await fluid_at(run, contact, "water", st.solid)
        wc = water_contact(target, [contact] if seen is not None else [])
        if seen is None or not wc.ready:
            raise SkillFailure("portal.water_not_ready", f"no water read in {contact} beside {step.label}", partial=bool(run.evidence))
        _publish_check(run, target, contact, wc.water_in_or_beside, wc.water_only_below)
        back = await _scoop_back(run, st, contact)
        if back is None:
            raise SkillFailure("portal.scoop_failed", f"the check water at {contact} could not be scooped back", partial=bool(run.evidence))
        st.water_cells.discard(contact)
        return target, contact, seen
    except BaseException as exc:
        if isinstance(exc, (SkillFailure, MotorAbort)):
            withdraw_check(run, target, contact)
            await clear_water(run, st)
        raise


async def _mine_out(run: FieldRun, st: CastState, target: BlockPos, step: CastStep) -> None:
    tool = None
    s = await run.snap(HUD)
    for p in run.pcfg.pickaxes:
        if s.hotbar_index_of(p, any_variant=True) is not None or run.view.inventory.count(p):
            tool = p
            break
    if tool is None:
        raise SkillFailure("overworld.no_tool", f"no pickaxe to mine the {step.label} result", partial=bool(run.evidence))
    stand = stand_for(run, st, [], [Vec3(target.x + 0.5, target.y + 0.9, target.z + 0.5)])
    if stand is not None:
        await go_stand(run, st, stand)
    r = await run.m.blocks.break_target(target, tool=tool, stepping=None)
    run.keep(r)
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    st.solid[target] = False


def cast_progress(st: CastState) -> tuple[int, int]:
    """(cells read obsidian, cells in the frame)."""
    return sum(1 for v in st.cast.values() if v == OBSIDIAN), len(st.plan.labels)


__all__ = [
    "BUCKET",
    "BucketCounts",
    "CastState",
    "LAVA_BUCKET",
    "LavaSupply",
    "OBSIDIAN",
    "WATER_BUCKET",
    "block_in",
    "bucket_counts",
    "cast_cell",
    "cast_progress",
    "check_contact",
    "clear_water",
    "contained",
    "ensure_lava",
    "faces_toward",
    "fluid_at",
    "go_stand",
    "lava_trip",
    "look_at",
    "pour",
    "return_lava",
    "scoop",
    "stand_for",
    "keep_out_boxes",
    "legs_to",
    "walk_legs",
    "water_window_ticks",
    "withdraw_check",
]
