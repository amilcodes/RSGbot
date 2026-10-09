"""Block primitives: probe a cell, break a block, place a block on a chosen face.

Verification uses only what a human sees: the F3 ``Targeted Block`` line (position and id,
within 20 blocks), the F3 facing (to compute which face the crosshair ray enters), the
hotbar counts and the hazard channel. Hard-safety refusals are enforced here, inside the
primitive, whatever the caller asks for:

* never break a block underfoot or overhead (``gate.dig.never_underfoot_or_overhead``);
* never break or open piglin-guarded blocks (chests, gold) in the Nether unless the caller
  is a skill that walled itself in (``allow_guarded``; ``gate.piglin.no_container_or_gold_near``);
* never place a bed outside the Overworld (``gate.bed.outside_overworld``) unless the caller
  is the verified perch-bed skill (``allow_bed``);
* never place a flammable block within reach of visible lava (``gate.portal.scaffold_not_wood``),
  and refuse unless every column within reach is verified free of lava
  (``motor.hazards_unreadable``): with a view-limited (pixel) hazard reading the camera first
  looks around (:func:`rsg.motor.hazards.survey_lava`) so the columns behind and beside the
  player are seen before they count as clear;
* never empty a lava bucket unless the caller is the portal skill (``allow_lava``;
  ``gate.portal.water_before_lava``);
* never press use while a bed (outside the Overworld) or a respawn anchor (outside the Nether)
  is under the crosshair within reach, nor a piglin-guarded container in the Nether
  (:func:`guard_use_target`); placement additionally holds sneak, which makes vanilla skip
  the targeted block's own use action;
* never place or select a sword (``gate.weapon.no_sword``).

A break counts only when perception confirms it *after* the attack: the F3 overlay must stay
readable while the key is held, and the cell must then probe EMPTY (or FLUID) from F3. After
every break the hazard channel and the targeted fluid are checked for exposed lava; the
result says so (``lava_exposed``: True / False, or ``None`` when the hazard channel stayed
unknown, or the opened cell was not in the verified part of the view) so a staircase or
tunnel stops.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from rsg.core.evidence import EvidenceKind
from rsg.core.items import is_bed, is_sword
from rsg.core.ledger import LedgerDelta
from rsg.core.observation import ObsChannel
from rsg.core.units import BlockPos, Dimension, Facing, Vec3

from ..context import F3, MotorAbort, MotorContext, fail
from ..hazards import cell_in_view, lava_check, survey_lava
from ..geometry import angular_error, BlockFace, Face, aim_candidates, block_box, body_cells, distance_to_block, facing_toward, hit_face, overhead_cells, ray_box, underfoot_cells, visible_faces
from ..result import MotorResult
from ..sense import Snapshot, keep
from .aim import look_at_point, look_to


class CellState(StrEnum):
    SOLID = "solid"  # the F3 targeted block is the cell
    EMPTY = "empty"  # the ray passed through the cell
    FLUID = "fluid"  # the F3 targeted fluid is in the cell
    OCCLUDED = "occluded"  # a nearer block hides the cell
    UNKNOWN = "unknown"  # F3 unreadable


@dataclass(frozen=True)
class CellProbe:
    cell: BlockPos
    state: CellState
    block_id: str | None = None
    occluder: BlockPos | None = None
    snapshot: Snapshot | None = None


def lava_near(mc: MotorContext, snap: Snapshot, feet: Vec3, margin: float | None = None) -> list[Vec3]:
    """Lava cells seen (at any confidence: evidence, never proof of absence) whose horizontal gap
    to the feet is within the lava margin (and within a few blocks vertically), plus a targeted
    lava fluid that close. Pixel sightings are placed with this frame's F3 facing, and lava seen
    earlier in this motor context still counts (:func:`rsg.motor.hazards.lava_evidence`)."""
    from ..hazards import lava_evidence

    from rsg.core.provenance import Provenance

    from ..physics import light_refutes_pixel_lava

    m = mc.risk.lava_avoid_margin_blocks if margin is None else margin
    out: list[Vec3] = []
    pts, _ = lava_evidence(mc, snap)
    hz = snap.reading(HAZARDS)
    if m <= 2.5 and hz.known and hz.provenance is Provenance.PIXEL_DETECTOR and light_refutes_pixel_lava(snap.f3):
        # the colour cues saw lava, but the F3 block light here is too low for any lava within the
        # margin: a false positive (a rose bush, red sand in the sun); the crosshair's fluid line still counts
        pts = []
    tf = snap.targeted_fluid
    if tf is not None and "lava" in tf[1]:
        pts.append(Vec3(tf[0].x + 0.5, tf[0].y + 0.5, tf[0].z + 0.5))
    for p in pts:
        cx, cy, cz = math.floor(p.x), math.floor(p.y), math.floor(p.z)
        gx = max(cx - feet.x, 0.0, feet.x - (cx + 1))
        gz = max(cz - feet.z, 0.0, feet.z - (cz + 1))
        if math.hypot(gx, gz) <= m and feet.y - 4.0 <= cy <= feet.y + 3.0:
            out.append(p)
    return out


LAVA_BUCKET = "minecraft:lava_bucket"
HAZARDS = ObsChannel.HAZARDS


def guard_use_target(mc: MotorContext, snap: Snapshot, *, allow_bed: bool = False, allow_guarded: bool = False) -> None:
    """Refuse pressing use while the block under the crosshair (within reach) would explode or
    anger piglins when used: a bed outside the Overworld, a respawn anchor outside the Nether,
    a piglin-guarded container outside the Overworld and the End.

    In 1.16.1 a right-click uses the targeted block before the held item (unless the player
    sneaks with an item in hand), whatever the item is. The F3 targeted block and dimension
    must be readable (``motor.f3_unreadable`` otherwise: fail closed). ``allow_bed`` is for
    the verified bed skills (the End perch bed), ``allow_guarded`` for a walled-in caller.
    """
    f = snap.f3
    if f is None:
        raise fail("motor.f3_unreadable", "the targeted block is unknown; use is not pressed blind")
    tb, bid = f.targeted_block, f.targeted_block_id
    if tb is None or bid is None:
        return
    feet = f.xyz
    if feet is not None and distance_to_block(mc.eye(feet), tb) > mc.facts.block_reach:
        return
    dim = f.dimension
    home = mc.facts.explodes_on_use(bid, dim.value if dim is not None else None)
    if home is not None and not allow_bed:
        where = dim.value if dim is not None else "an unknown dimension"
        if is_bed(bid):
            raise fail("motor.refused_bed_dimension", f"{bid} at {tb} is targeted in {where} (gate.bed.outside_overworld)")
        raise fail("motor.refused_respawn_anchor", f"{bid} at {tb} is targeted in {where}")
    if mc.facts.is_guarded_container(bid) and dim is not Dimension.OVERWORLD and dim is not Dimension.END and not allow_guarded:
        mc.soft_refusal("motor.refused_guarded_block", f"using {bid} at {tb} angers piglins (gate.piglin.no_container_or_gold_near)")


def _require_feet(snap: Snapshot) -> Vec3:
    feet = snap.position
    if feet is None:
        raise fail("motor.f3_unreadable", "position unknown")
    return feet


def refuse_unsafe_break(mc: MotorContext, feet: Vec3, target: BlockPos) -> None:
    """Raise unless breaking ``target`` keeps the hard-safety rule (not underfoot, not overhead)."""
    w, h = mc.facts.player_width, mc.facts.player_height
    if target in underfoot_cells(feet, w):
        mc.soft_refusal("motor.refused_underfoot", f"{target} carries the player (gate.dig.never_underfoot_or_overhead)")
    elif target in overhead_cells(feet, w, h):
        mc.soft_refusal("motor.refused_overhead", f"{target} is above the head (gate.dig.never_underfoot_or_overhead)")


async def aim_at_block(mc: MotorContext, block: BlockPos, *, want_face: Face | None = None, faces: list[Face] | None = None, stepping: bool | None = None, accept_current: bool = False) -> tuple[Snapshot, Face]:
    """Aim at a visible point of ``block`` so the F3 targeted block is ``block`` (and, with
    ``want_face``, the crosshair ray enters that face). Returns the confirming snapshot.
    ``accept_current``: a crosshair F3 already shows on the block (within reach) is kept as it is
    (breaking needs no particular point; placing and opening keep the face-centre aim)."""
    s = await mc.read(F3)
    feet = _require_feet(s)
    eye = mc.eye(feet)
    reach = mc.facts.block_reach
    if accept_current and want_face is None and faces is None and s.targeted_block == block and s.facing is not None and distance_to_block(eye, block) <= reach:
        # already on it (F3 says so): no fine re-aim. Micro-bench T1 2026-10-06: a log was
        # re-aimed to 0.3 degrees three times between reaching it and the first hit
        hit = hit_face(eye, s.facing, block)
        return s, (hit[1] if hit is not None else Face.UP)
    if want_face is not None and want_face not in visible_faces(eye, block):
        raise fail("motor.face_not_hit", f"the {want_face.name.lower()} face of {block} faces away from the eye")
    cands = aim_candidates(eye, block, faces=[want_face] if want_face is not None else faces)
    if not cands:
        raise fail("motor.face_not_hit", f"no face of {block} faces the eye")
    occluder: BlockPos | None = None
    seen_other: tuple[BlockPos | None, str | None] = (None, None)
    tried = 0
    for face, point in cands:
        d = math.dist((eye.x, eye.y, eye.z), (point.x, point.y, point.z))
        if d > reach - 0.05:
            continue
        tried += 1
        if tried > mc.config.place_max_points:
            break
        try:
            r = await look_to(mc, facing_toward(eye, point, s.facing.yaw if s.facing else 0.0), tol_deg=0.3, stepping=stepping)
        except MotorAbort as abort:
            # the 0.3 degree face-centre aim did not settle: what counts is the F3 targeted block
            # (and face), checked below like a converged aim; another candidate otherwise (live S1
            # 2026-10-07: craft_kit failed 5x with the crosshair ON the table, pitch 15 deg off centre)
            if abort.result.reason != "motor.aim_not_converged":
                raise
            r = abort.result
        if not r.ok and r.reason != "motor.aim_not_converged":
            continue
        s = await mc.read(F3)
        tb = s.targeted_block
        if tb == block:
            if s.facing is None:
                raise fail("motor.f3_unreadable", "facing unknown")
            hit = hit_face(mc.eye(_require_feet(s)), s.facing, block)
            if want_face is None or (hit is not None and hit[1] is want_face):
                return s, (hit[1] if hit is not None else face)
            continue
        seen_other = (tb, s.targeted_block_id)
        if tb is not None and s.facing is not None:
            t_block, t_tb = _ray_order(mc.eye(_require_feet(s)), s.facing, block, tb)
            if t_tb is not None and (t_block is None or t_tb < t_block):
                occluder = tb
    if tried == 0:
        raise fail("motor.out_of_reach", f"{block} is beyond reach {reach:g}", data={"block": (block.x, block.y, block.z)})
    if occluder is not None:
        raise fail("motor.target_occluded", f"{occluder} hides {block}", data={"occluder": (occluder.x, occluder.y, occluder.z)})
    if want_face is not None:
        raise fail("motor.face_not_hit", f"could not put the crosshair on the {want_face.name.lower()} face of {block}")
    raise fail("motor.target_mismatch", f"F3 targets {seen_other[0]} ({seen_other[1]}), not {block}", data={"targeted": seen_other[1]})


def _ray_order(eye: Vec3, facing: Facing, cell: BlockPos, other: BlockPos | None) -> tuple[float | None, float | None]:
    """Entry distances of the crosshair ray into ``cell`` and into ``other`` (None = missed)."""
    d = facing.direction()
    lo, hi = block_box(cell)
    tc = ray_box(eye, d, lo, hi)
    to = None
    if other is not None:
        lo2, hi2 = block_box(other)
        r2 = ray_box(eye, d, lo2, hi2)
        to = None if r2 is None else r2[0]
    return (None if tc is None else tc[0]), to


PROBE_RAY_INSET = 0.1
"""The read in hand classifies a probed cell only when its crosshair ray crosses the cell this far
inside every face (a grazing ray is aimed again at a face centre)."""


def probe_from_view(mc: MotorContext, s: Snapshot, cell: BlockPos) -> CellProbe | None:
    """Classify ``cell`` from a read already in hand, without turning, when its crosshair ray settles it:
    F3 targets the cell (SOLID) or a fluid in it (FLUID), or the ray crosses the cell well inside its
    faces (:data:`PROBE_RAY_INSET`) before any targeted block (EMPTY). None: aim at the cell instead
    (the ray misses it, grazes it, or meets another block first). After a break the crosshair still
    looks through the opened cell, so its check needs no re-aim."""
    f = s.f3
    if f is None or s.facing is None or s.position is None:
        return None
    tf = s.targeted_fluid
    if tf is not None and tf[0] == cell:
        return CellProbe(cell, CellState.FLUID, tf[1], snapshot=s)
    tb = s.targeted_block
    if tb == cell:
        return CellProbe(cell, CellState.SOLID, s.targeted_block_id, snapshot=s)
    eye = mc.eye(s.position)
    lo, hi = block_box(cell)
    m = PROBE_RAY_INSET
    if ray_box(eye, s.facing.direction(), Vec3(lo.x + m, lo.y + m, lo.z + m), Vec3(hi.x - m, hi.y - m, hi.z - m)) is None:
        return None
    t_cell, t_tb = _ray_order(eye, s.facing, cell, tb)
    if t_cell is not None and (t_tb is None or t_cell < t_tb - 1e-6):
        return CellProbe(cell, CellState.EMPTY, snapshot=s)
    return None


async def probe_cell(mc: MotorContext, cell: BlockPos, point: Vec3 | None = None, *, stepping: bool | None = False) -> CellProbe:
    """Classify ``cell`` from F3 by looking at it.

    Aim points: ``point`` if given, else the visible face centres and the cell centre. A point
    whose crosshair ray makes F3 target the cell means SOLID; a ray that passes through the
    cell before reaching the targeted block (or reaches nothing) means EMPTY; a ray stopped by
    a nearer block is OCCLUDED and the next point is tried.

    Under the TRAINING tick freeze the looks and reads are frozen (:meth:`MotorContext.frozen_reads`),
    and without ``point`` the read in hand settles the cell when its ray already does
    (:func:`probe_from_view`, ``MotorConfig.probe_current_ray``).
    """
    async with mc.frozen_reads():
        return await _probe_cell(mc, cell, point, stepping=stepping)


async def _probe_cell(mc: MotorContext, cell: BlockPos, point: Vec3 | None, *, stepping: bool | None) -> CellProbe:
    s = await mc.read(F3)
    feet = s.position
    if feet is None:
        return CellProbe(cell, CellState.UNKNOWN)
    if point is None and mc.tick_freeze and mc.config.probe_current_ray:
        seen = probe_from_view(mc, s, cell)
        if seen is not None:
            return seen
    eye = mc.eye(feet)
    if point is not None:
        points = [point]
    else:
        points = [p for _, p in aim_candidates(eye, cell)][::5] + [Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)]
    occluder: tuple[BlockPos, str | None] | None = None
    last = s
    for p in points:
        if math.dist((eye.x, eye.y, eye.z), (p.x, p.y, p.z)) < 1e-6:
            continue
        r = await look_to(mc, facing_toward(eye, p, s.facing.yaw if s.facing else 0.0), tol_deg=0.3, stepping=stepping)
        last = await mc.read(F3)
        if not r.ok or last.f3 is None or last.facing is None:
            continue
        tf = last.targeted_fluid
        if tf is not None and tf[0] == cell:
            return CellProbe(cell, CellState.FLUID, tf[1], snapshot=last)
        tb = last.targeted_block
        if tb == cell:
            return CellProbe(cell, CellState.SOLID, last.targeted_block_id, snapshot=last)
        t_cell, t_tb = _ray_order(mc.eye(last.position or feet), last.facing, cell, tb)
        if t_cell is not None and (t_tb is None or t_cell < t_tb - 1e-6):
            return CellProbe(cell, CellState.EMPTY, snapshot=last)
        if tb is not None:
            occluder = (tb, last.targeted_block_id)
    if occluder is not None:
        return CellProbe(cell, CellState.OCCLUDED, occluder=occluder[0], block_id=occluder[1], snapshot=last)
    return CellProbe(cell, CellState.UNKNOWN, snapshot=last)


async def break_target(
    mc: MotorContext,
    target: BlockPos | BlockFace,
    *,
    tool: str | None = None,
    expect_id: str | None = None,
    allow_guarded: bool = False,
    max_ticks: int | None = None,
    stepping: bool | None = None,
) -> MotorResult:
    """Break the block at ``target``; success needs perception to confirm the cell is passable.

    ``target`` is a block, or a :class:`BlockFace` to break it through that face (the
    crosshair ray must enter that face). ``stepping`` controls move-pause-check for the aim
    (default: the config); coarse callers (staircases, tunnels) pass ``False``.

    While attack is held the F3 overlay must stay readable (an unreadable overlay is never
    taken as "the block is gone": ``motor.f3_unreadable``). When the targeted block changes,
    the cell is probed again from F3: EMPTY or FLUID is a break; the same block (the crosshair
    was knocked off) or a falling block (gravel column) is re-aimed and broken again, up to
    ``config.break_max_refills`` times; anything else is ``motor.cell_refilled``.

    Under the TRAINING tick freeze every read except the checks while attack is held is taken with
    the world frozen (:meth:`MotorContext.frozen_reads`); holding attack runs with the world going, and
    its checks are the body's fast motor read (F3 is all they need; ~10-30 ms instead of a full ~100 ms
    capture) every ``config.break_poll_ticks``, so the break is seen sooner after it happens.
    """
    async with mc.frozen_reads():
        return await _break_target(mc, target, tool=tool, expect_id=expect_id, allow_guarded=allow_guarded, max_ticks=max_ticks, stepping=stepping)


async def _break_target(mc: MotorContext, target: BlockPos | BlockFace, *, tool: str | None, expect_id: str | None, allow_guarded: bool, max_ticks: int | None, stepping: bool | None) -> MotorResult:
    want_face: Face | None = None
    if isinstance(target, BlockFace):
        target, want_face = target.block, target.face
    s = await mc.read(F3)
    feet = _require_feet(s)
    refuse_unsafe_break(mc, feet, target)
    eye = mc.eye(feet)
    if distance_to_block(eye, target) > mc.facts.block_reach:
        raise fail("motor.out_of_reach", f"{target} is {distance_to_block(eye, target):.2f} from the eye")
    if tool is not None:
        from .items import select

        r = await select(mc, tool, any_variant=True)
        if not r.ok:
            return r
    limit = int(max_ticks or mc.config.break_max_ticks)
    quick = mc.tick_freeze  # the hold's checks: the fast motor read, polled more often
    chunk = mc.config.break_poll_ticks if quick else mc.config.break_chunk_ticks
    refills = 0
    held = 0
    first_id: str | None = None
    face: Face = want_face or Face.UP
    while True:
        s, face = await aim_at_block(mc, target, want_face=want_face, stepping=stepping, accept_current=True)
        bid = s.targeted_block_id
        if first_id is None:
            first_id = bid
            if expect_id is not None and bid != expect_id:
                raise fail("motor.target_mismatch", f"{target} is {bid}, expected {expect_id}")
        if mc.facts.is_unbreakable(bid):
            raise fail("motor.unbreakable", f"{bid} at {target}", data={"block_id": bid})
        dim = s.dimension
        if mc.facts.is_piglin_guarded(bid) and dim is not Dimension.OVERWORLD and dim is not Dimension.END and not allow_guarded:
            mc.soft_refusal("motor.refused_guarded_block", f"{bid} angers piglins (gate.piglin.no_container_or_gold_near)")
        changed = False
        async with mc.holding(mc.keys.model_copy(update={"attack": True})):
            while held < limit:
                await mc.wait(chunk)
                held += chunk
                s2 = await (mc.snap_motor(F3) if quick else mc.snap(F3))
                if s2.dead:
                    raise fail("core.death", "died while breaking")
                if s2.f3 is None:
                    raise fail("motor.f3_unreadable", f"F3 unreadable while breaking {bid} at {target}; the break is not assumed", data={"block_id": bid, "ticks": held})
                if s2.targeted_block != target or s2.targeted_block_id != bid:
                    changed = True
                    break
        if not changed:
            raise fail("motor.break_timeout", f"{bid} at {target} still there after {held} ticks", data={"block_id": bid, "ticks": held})
        await mc.wait(2)  # let a falling block or fluid settle into the cell
        probe = await probe_cell(mc, target, stepping=False)
        if probe.state in (CellState.EMPTY, CellState.FLUID):
            break
        if probe.state is CellState.UNKNOWN:
            raise fail("motor.f3_unreadable", f"cannot confirm {target} is broken", data={"block_id": bid, "ticks": held})
        if probe.state is CellState.OCCLUDED:
            raise fail("motor.target_occluded", f"{probe.occluder} now hides {target}; the break is not confirmed", data={"block_id": bid, "ticks": held})
        rid = probe.block_id
        refills += 1
        if refills > mc.config.break_max_refills or not (mc.facts.is_falling_block(rid) or rid == bid):
            raise fail("motor.cell_refilled", f"{target} holds {rid} after the attack", data={"refills": refills, "block_id": rid, "retryable": True})
        # the same block (the crosshair was knocked off it) or a falling block refilled the cell
    s3 = await mc.read(F3, HAZARDS)
    feet3 = s3.position or feet
    lava = _exposed_lava(mc, s3, feet3, target)
    if not lava and not s3.hazards_known and s3.hazard_coverage is not None and not cell_in_view(mc, s3, target):
        # a view-limited reading and part of the opened cell under an overlay (close up, its top
        # sits in the F3 band): one coarse look that puts the whole cell below the crosshair
        s3 = await _look_into_cell(mc, s3, target)
        feet3 = s3.position or feet3
        lava = _exposed_lava(mc, s3, feet3, target)
    if lava:
        lava_exposed: bool | None = True
    elif s3.hazards_known or cell_in_view(mc, s3, target):
        lava_exposed = False  # a whole-range reading, or the opened cell's interior is in the verified view
    else:
        lava_exposed = None
    after_snap = probe.snapshot if probe.snapshot is not None and probe.snapshot.f3 is not None else s3
    what = probe.block_id if probe.state is CellState.FLUID else "empty"
    after = after_snap.f3_evidence(f"{target.x},{target.y},{target.z} probes {what} after breaking {bid}", before=first_id, after=what)
    if after is None:
        raise fail("motor.f3_unreadable", f"no readable F3 confirming {target} is broken")
    return MotorResult.success(
        [after],
        detail=f"broke {bid} at {target} (targeted {first_id} before the attack)",
        data={"block_id": bid, "first_block_id": first_id, "ticks": held, "refills": refills, "face": face.name.lower(), "lava_exposed": lava_exposed, "lava": [(p.x, p.y, p.z) for p in lava], "fluid": _fluid_in(probe, s3, target)},
    )


def _fluid_in(probe: CellProbe, snap: Snapshot, target: BlockPos) -> str | None:
    """The fluid id in the opened cell after a break (water or lava flowing in), else None."""
    if probe.state is CellState.FLUID and probe.block_id:
        return probe.block_id
    tf = snap.targeted_fluid
    return tf[1] if tf is not None and tf[0] == target else None


def _exposed_lava(mc: MotorContext, snap: Snapshot, feet: Vec3, target: BlockPos) -> list[Vec3]:
    lava = lava_near(mc, snap, feet)
    tf = snap.targeted_fluid
    if tf is not None and tf[0] == target and "lava" in tf[1]:
        lava.append(Vec3(target.x + 0.5, target.y + 0.5, target.z + 0.5))
    return lava


async def _look_into_cell(mc: MotorContext, snap: Snapshot, target: BlockPos) -> Snapshot:
    """Aim at the top of ``target`` (the cell then lies below the crosshair, clear of the F3 band)."""
    try:
        await look_at_point(mc, Vec3(target.x + 0.5, target.y + 0.9, target.z + 0.5), tol_deg=mc.config.hazard_survey_tol_deg, stepping=False)
    except MotorAbort as abort:
        if abort.result.reason != "motor.aim_not_converged":
            raise
    return await mc.read(F3, HAZARDS)


def lava_gate_strict(snap: Snapshot) -> bool:
    """Whether columns nobody has looked at refuse a flammable block. Only where lava is common (the
    Nether, or an unknown dimension); in the Overworld only lava actually seen refuses. Live S1
    2026-10-08: requiring every column within reach to be seen blocked placing and opening the
    crafting table on open plains 9-14 times per attempt, and no attempt got its wooden pickaxe."""
    return snap.dimension is not Dimension.OVERWORLD


def refuse_flammable_near_lava(mc: MotorContext, snap: Snapshot, item: str, *, strict: bool | None = None) -> None:
    """``gate.portal.scaffold_not_wood`` on one snapshot (plus this context's memory of earlier
    views): refuse near lava seen within block reach, or when the hazard reading is unusable; where
    :func:`lava_gate_strict` (or ``strict``), also unless every column within reach is verified free of
    lava (in the Overworld the caller's look-around still runs, so lava behind is found and refuses)."""
    strict = lava_gate_strict(snap) if strict is None else strict
    feet = _require_feet(snap)
    chk = lava_check(mc, snap, feet, mc.facts.block_reach)
    if chk.lava:
        mc.soft_refusal("motor.refused_flammable_near_lava", f"{item} near visible lava (gate.portal.scaffold_not_wood)", data={"lava": [(p.x, p.y, p.z) for p in chk.lava]})
    elif chk.lava_unlocated:
        mc.soft_refusal("motor.refused_flammable_near_lava", f"{item}: lava seen at an unknown distance (gate.portal.scaffold_not_wood)", data={"lava_unlocated": True})
    elif not chk.readable:
        mc.soft_refusal("motor.hazards_unreadable", f"cannot rule out lava near a flammable {item} (gate.portal.scaffold_not_wood)")
    elif chk.unverified and strict:
        mc.soft_refusal(
            "motor.hazards_unreadable",
            f"cannot rule out lava near a flammable {item}: {len(chk.unverified)} columns within reach not seen (gate.portal.scaffold_not_wood)",
            data={"unverified": chk.unverified[:16]},
        )


async def check_flammable_place(mc: MotorContext, snap: Snapshot, item: str, *, stepping: bool | None = None) -> Snapshot:
    """:func:`refuse_flammable_near_lava` after surveying (looking around, never moving) the
    columns within reach that no recent view covered. Returns the latest snapshot."""
    feet = _require_feet(snap)
    chk = lava_check(mc, snap, feet, mc.facts.block_reach)
    minimal = getattr(mc.config, "safety", "standard") == "minimal"
    if not minimal and chk.readable and not chk.complete and chk.unverified and not chk.lava and not chk.lava_unlocated:
        aimed = snap.facing
        snap = await survey_lava(mc, snap, feet, mc.facts.block_reach, stepping=stepping)
        if aimed is not None and snap.facing is not None and max(map(abs, angular_error(snap.facing, aimed))) > 0.5:
            # the survey turned the camera; the caller's use / place acts where it aimed (live FULL 2026-10-09
            # attempt 014042: "the facing jumped during use" and the crafting table went elsewhere)
            from .aim import look_to

            await look_to(mc, aimed, tol_deg=0.5, stepping=False, enderman_check=False)
            snap = await mc.snap(F3, HAZARDS)
    refuse_flammable_near_lava(mc, snap, item)
    return snap


def refuse_unsafe_place(mc: MotorContext, snap: Snapshot, item: str, *, allow_bed: bool, allow_flammable_near_lava: bool, allow_lava: bool = False) -> None:
    """Hard-safety refusals for placing ``item`` (fail closed on unknown dimension or hazards)."""
    if is_sword(item):
        mc.soft_refusal("motor.refused_sword", "gate.weapon.no_sword")
    if item == LAVA_BUCKET and not allow_lava:
        mc.soft_refusal("motor.refused_lava_bucket", "lava is emptied only by the portal skill (gate.portal.water_before_lava)")
    if is_bed(item) and not allow_bed and snap.dimension is not Dimension.OVERWORLD:
        raise fail("motor.refused_bed_dimension", f"bed in {snap.dimension.value if snap.dimension else 'an unknown dimension'} (gate.bed.outside_overworld)")
    if mc.facts.is_flammable(item) and not allow_flammable_near_lava:
        refuse_flammable_near_lava(mc, snap, item)


async def place_on(
    mc: MotorContext,
    face: BlockFace,
    item: str,
    *,
    variant: str | None = None,
    expect_block: str | None = None,
    allow_bed: bool = False,
    allow_flammable_near_lava: bool = False,
    allow_body_overlap: bool = False,
    allow_lava: bool = False,
    allow_guarded: bool = False,
    stepping: bool | None = None,
) -> MotorResult:
    """Place ``item`` against ``face`` (the block appears in ``face.adjacent``) and verify it.

    The use is pressed while sneaking (vanilla then skips the targeted block's own use
    action: no bed, chest or anchor interaction), after a final aim with sneak held because
    sneaking lowers the eye.
    """
    flammable_check = mc.facts.is_flammable(item) and not allow_flammable_near_lava
    s = await mc.snap(F3, HAZARDS) if flammable_check else await mc.snap(F3)
    refuse_unsafe_place(mc, s, item, allow_bed=allow_bed, allow_flammable_near_lava=True, allow_lava=allow_lava)
    if flammable_check:
        s = await check_flammable_place(mc, s, item, stepping=stepping)
    feet = _require_feet(s)
    cell = face.adjacent
    if not allow_body_overlap and cell in body_cells(feet, mc.facts.player_width, mc.facts.player_height):
        raise fail("motor.place_blocked_by_player", f"{cell} intersects the player")
    from .items import select

    sel = await select(mc, item, variant=variant)
    if not sel.ok:
        return sel
    s = await mc.snap(F3)
    before_count = s.hotbar_count(item, variant)
    if s.targeted_block == cell:
        raise fail("motor.place_cell_occupied", f"{cell} already holds {s.targeted_block_id}")
    was_sneaking = mc.sneak_held
    if not was_sneaking:
        # coarse aim first (move-pause-check in the pause tier; a pause would release sneak)
        s, hit = await aim_at_block(mc, face.block, want_face=face.face, stepping=stepping)
    async with mc.holding(mc.keys.model_copy(update={"sneak": True})):
        if not was_sneaking:
            await mc.wait(1)  # the eye drops to the sneaking height
        s, hit = await aim_at_block(mc, face.block, want_face=face.face, stepping=False)
        guard_use_target(mc, s, allow_bed=allow_bed, allow_guarded=allow_guarded)
        await mc.ensure_running()
        await mc.body.use(1)
        await mc.wait(1)
        s2 = await mc.snap(F3)
    want = expect_block or item
    placed_seen = s2.targeted_block == cell and (s2.targeted_block_id == want or expect_block is None and s2.targeted_block_id is not None)
    after_count = s2.hotbar_count(item, variant)
    count_dropped = before_count is not None and after_count is not None and after_count == before_count - 1
    ev = []
    if placed_seen:
        ev.append(s2.f3_evidence(f"targeted {s2.targeted_block_id} at {cell.x},{cell.y},{cell.z}", before=None, after=s2.targeted_block_id))
    if count_dropped:
        ev.append(s2.hud_evidence(f"hotbar {item}: {before_count} -> {after_count}", before=before_count, after=after_count, kind=EvidenceKind.INVENTORY_READ))
    if not placed_seen and not count_dropped:
        raise fail("motor.place_unverified", f"no sign of {item} at {cell}", data={"cell": (cell.x, cell.y, cell.z)})
    if not placed_seen:
        # the count dropped but the cell does not show the block: something else took it (fluid, entity)
        raise fail("motor.place_unverified", f"{item} left the hotbar but {cell} shows {s2.targeted_block_id}", evidence=keep(ev), data={"cell": (cell.x, cell.y, cell.z)})
    return MotorResult.success(
        keep(ev),
        detail=f"placed {item} at {cell}",
        data={"cell": (cell.x, cell.y, cell.z), "block_id": s2.targeted_block_id, "face": face.face.name.lower(), "count_verified": count_dropped},
        deltas=(LedgerDelta(item=item, variant=variant, delta=-1, reason="motor.place_on"),),
    )
