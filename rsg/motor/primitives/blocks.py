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
from typing import Any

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
            mc.hard_stop("motor.refused_bed_dimension", f"{bid} at {tb} is targeted in {where} (gate.bed.outside_overworld)")
        else:
            mc.hard_stop("motor.refused_respawn_anchor", f"{bid} at {tb} is targeted in {where}")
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
        # ... where the crosshair ray meets it within reach: F3 names blocks up to 20 b out, the attack reaches only the
        # block reach along the ray (live S2 v3 111915: mine_at held attack 600 ticks on grass whose nearest corner was
        # 4.3 b away but whose face the crosshair hit 4.6-5.0 b away, motor.break_timeout twice)
        if hit is not None and hit[0] <= reach - 0.05:
            return s, hit[1]
    if (math.floor(eye.x), math.floor(eye.y), math.floor(eye.z)) == (block.x, block.y, block.z) and want_face is None and faces is None:
        # the eye is inside the block (gravel or sand fallen onto the head: suffocating). Vanilla's crosshair ray starts
        # inside its shape (VoxelShape.raycast: a start inside is a hit) and targets it wherever the player looks; no
        # face can face the eye (live 2026-10-30 i2: gravel fell into the head cell on a staircase up, mine_target
        # refused it "no face faces the eye" and the player lost 12 -> 7 before a raw attack broke it)
        if s.targeted_block == block:
            return s, Face.UP  # breaking needs no particular face
        raise fail("motor.face_not_hit", f"the eye is inside {block} but F3 targets {s.targeted_block}")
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
    seal_lava: bool = True,
) -> MotorResult:
    """Break the block at ``target``; success needs perception to confirm the cell is passable.

    ``seal_lava``: when the opened cell lets lava out toward the player (lava in it, beside it at its level or on top
    of it, the cell at the feet's level or above and within reach of them: :func:`lava_into_opening`), a non-flammable
    block from the hotbar is placed straight back into it; the result names the lava (``lava_flowing``) and the seal
    (``lava_sealed``: the item, or None when it could not be placed).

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
        return await _break_target(mc, target, tool=tool, expect_id=expect_id, allow_guarded=allow_guarded, max_ticks=max_ticks, stepping=stepping, seal_lava=seal_lava)


def _refuse_entity_in_way(s: Any, bid: str | None, target: BlockPos, held: int = 0) -> None:
    """An entity F3 names under the crosshair takes the attacks, so the block never breaks (F3's targeted block still
    names it): live 2026-10-25 EC2 i1, four mine_target / mine_at calls held attack 600 ticks each on spruce logs in a
    village house with a villager in the way, then the pilot took the trees for unbreakable and wandered off. Punching
    a villager also turns the village's iron golem on the player."""
    ent = getattr(s, "targeted_entity", None)
    if ent:
        raise fail("motor.entity_in_way", f"{ent} is under the crosshair in front of {bid} at {target}: attacks hit it, not the block; move or wait for it to step away", data={"block_id": bid, "entity": ent, "ticks": held})


async def _break_target(mc: MotorContext, target: BlockPos | BlockFace, *, tool: str | None, expect_id: str | None, allow_guarded: bool, max_ticks: int | None, stepping: bool | None, seal_lava: bool = True) -> MotorResult:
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
        _refuse_entity_in_way(s, bid, target)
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
                _refuse_entity_in_way(s2, bid, target, held)
        if not changed:
            raise fail("motor.break_timeout", f"{bid} at {target} still there after {held} ticks", data={"block_id": bid, "ticks": held})
        await mc.wait(2)  # let a falling block or fluid settle into the cell
        s3 = await mc.read(F3)
        if s3.position is not None:
            e3 = mc.eye(s3.position)
            if (math.floor(e3.x), math.floor(e3.y), math.floor(e3.z)) == (target.x, target.y, target.z):
                # the eye is inside the cell (suffocating): F3 targets whatever fills it wherever the player looks, and an
                # aim at its centre would point at the floor. Not targeted: it is empty; targeted: refilled
                if s3.targeted_block != target:
                    probe = CellProbe(target, CellState.EMPTY, snapshot=s3)
                    break
                rid = s3.targeted_block_id
                refills += 1
                if refills > mc.config.break_max_refills or not (mc.facts.is_falling_block(rid) or rid == bid):
                    raise fail("motor.cell_refilled", f"{target} holds {rid} after the attack", data={"refills": refills, "block_id": rid, "retryable": True})
                continue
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
    data = {"block_id": bid, "first_block_id": first_id, "ticks": held, "refills": refills, "face": face.name.lower(), "lava_exposed": lava_exposed, "lava": [(p.x, p.y, p.z) for p in lava], "fluid": _fluid_in(probe, s3, target)}
    detail = f"broke {bid} at {target} (targeted {first_id} before the attack)"
    if seal_lava:
        flowing = await _lava_into_opening(mc, target, feet3, [probe.snapshot, s3])
        if flowing:
            # lava held back by the block now flows out through the opening toward the player (live S2 v5 114939: the
            # model mined a raised pool's rim at eye level; the lava reached the feet 2.5 s later and killed the player)
            sealed, how = await _seal_opening(mc, target, flowing)
            data.update({"lava_exposed": True, "lava_flowing": [(c.x, c.y, c.z) for c in flowing], "lava_sealed": sealed})
            short = (bid or "block").removeprefix("minecraft:")
            where = ", ".join(f"{c.x},{c.y},{c.z}" for c in flowing[:2])
            lava_note = (f"LAVA was held back by the {short} at {target.x},{target.y},{target.z} (lava at {where}, at or above your feet): the opening was sealed again with {sealed.removeprefix('minecraft:')}; that wall holds a pool, look at it from above" if sealed else f"LAVA was held back by the {short} at {target.x},{target.y},{target.z} (lava at {where}) and flows out toward you (no seal: {how}): move away from it now")
            detail = f"{lava_note}; {detail}"
    return MotorResult.success([after], detail=detail, data=data)


async def seal_lava_opening(mc: MotorContext, target: BlockPos, feet: Vec3, snaps: list[Snapshot | None]) -> tuple[list[BlockPos], str | None, str]:
    """After ``target`` was opened by any means (a held attack, not only :func:`break_target`): the lava that flows
    through it toward the player (:func:`lava_into_opening` on what perception shows) and, when there is some, the
    opening placed shut again. Returns (the lava cells, the seal item or None, why not sealed)."""
    async with mc.frozen_reads():
        flowing = await _lava_into_opening(mc, target, feet, snaps)
        if not flowing:
            return [], None, ""
        sealed, how = await _seal_opening(mc, target, flowing)
    return flowing, sealed, how


SEAL_BLOCKS = (
    "minecraft:cobblestone", "minecraft:stone", "minecraft:dirt", "minecraft:netherrack", "minecraft:andesite", "minecraft:diorite",
    "minecraft:granite", "minecraft:blackstone", "minecraft:basalt", "minecraft:end_stone", "minecraft:sandstone", "minecraft:coarse_dirt",
)
"""Non-flammable full blocks (hotbar order of preference) a break that let lava out seals the opening with."""

SEAL_REACH_BLOCKS = 3.5
"""Horizontal distance from the feet within which an opening's lava reaches the player (Overworld lava runs 3 cells
from where it falls)."""

LAVA_NEAR_LIGHT = 8
"""F3 block light at or above which a light source (lava emits 15) lies within 7 blocks (taxicab, through air): an
opening at the feet's level or above is then looked through for lava held back behind it."""


def lava_into_opening(target: BlockPos, lava_cells: list[BlockPos], feet: Vec3) -> list[BlockPos]:
    """Lava that flows through ``target`` (a cell a break just opened) toward the player: lava in the cell, beside it
    at its level or on top of it, when the cell lies at the feet's level or above and within
    :data:`SEAL_REACH_BLOCKS` of them. An opening below the feet is left alone: its lava spreads at that level, under
    the player's floor (a portal trench dug beside the pool, a staircase step)."""
    fb = BlockPos(math.floor(feet.x), math.floor(feet.y + 1e-3), math.floor(feet.z))
    if target.y < fb.y or math.hypot(target.x + 0.5 - feet.x, target.z + 0.5 - feet.z) > SEAL_REACH_BLOCKS:
        return []
    out: set[BlockPos] = set()
    for c in lava_cells:
        dx, dy, dz = c.x - target.x, c.y - target.y, c.z - target.z
        if (dy == 0 and abs(dx) + abs(dz) <= 1) or (dy == 1 and dx == 0 and dz == 0):
            out.add(c)
    return sorted(out, key=lambda c: (c.y, c.x, c.z))


async def _lava_into_opening(mc: MotorContext, target: BlockPos, feet: Vec3, snaps: list[Snapshot | None]) -> list[BlockPos]:
    """:func:`lava_into_opening` on what perception shows: the F3 fluid lines read after the break (exact cells), the
    lava the hazard reading and the motor's memory place near the opening, and one look through the opening at the
    cell behind it (the side away from the eye: the wall's far side), whose fluid line names lava held back there."""
    if not lava_into_opening(target, [target], feet):
        return []  # below the feet or out of reach: nothing it lets out reaches the player
    cells: set[BlockPos] = set()
    for sn in snaps:
        tf = sn.targeted_fluid if sn is not None else None
        if tf is not None and "lava" in tf[1]:
            cells.add(tf[0])
    found = lava_into_opening(target, sorted(cells, key=lambda c: (c.y, c.x, c.z)), feet)
    if found:
        return found
    # the cell behind the opening first (lava held back by the block just broken), then lava the hazard reading or the
    # motor's memory places beside the opening (a pixel estimate: read on F3 before it counts)
    eye = mc.eye(feet)
    dx, dz = target.x + 0.5 - eye.x, target.z + 0.5 - eye.z
    behind = target.offset(1 if dx > 0 else -1, 0, 0) if abs(dx) >= abs(dz) else target.offset(0, 0, 1 if dz > 0 else -1)
    try:
        pts, _ = lava_evidence_now(mc, snaps[-1])
    except Exception:  # noqa: BLE001 - no hazard channel: the F3 lines decide
        pts = []
    near = lava_into_opening(target, [BlockPos(math.floor(p.x), math.floor(p.y), math.floor(p.z)) for p in pts], feet)
    f3 = snaps[-1].f3 if snaps[-1] is not None else None
    light = getattr(f3, "light_block", None)
    if not near and not (isinstance(light, int) and light >= LAVA_NEAR_LIGHT) and not _blind_where_lava_hides(snaps[-1], feet):
        return []  # no lava seen near the opening and no light source close by: no look behind every block broken
    above = target.offset(0, 1, 0)  # lava resting on the block just broken pours straight down through the opening
    for c in [behind, above, *[c for c in near if c not in (behind, above)]][:4]:
        try:
            pr = await probe_cell(mc, c, stepping=False)
        except MotorAbort:
            continue
        if pr.state is CellState.FLUID and pr.block_id is not None and "lava" in pr.block_id:
            return lava_into_opening(target, [c], feet)
        tf = pr.snapshot.targeted_fluid if pr.snapshot is not None else None
        if tf is not None and "lava" in tf[1] and lava_into_opening(target, [tf[0]], feet):
            return lava_into_opening(target, [tf[0]], feet)
    return []


LAVA_POCKET_Y = 32
"""Below this Overworld feet level lava pockets and lakes are common (lava lakes y <= 10, cave lava): a view-limited
reading there looks through every opening, as everywhere in the Nether."""


def _blind_where_lava_hides(snap: Snapshot | None, feet: Vec3) -> bool:
    """The hazard reading cannot vouch for what a break opened (a view-limited, pixel reading) where lava hides behind
    blocks: the Nether or an unknown dimension, or deep in the Overworld. Live 2026-11-07 i2: stairs dy=8 north in the
    Nether broke netherrack at head height with the hazard channel unknown ("exposed lava cannot be ruled out", minimal
    safety went on), block light under 8, and lava poured in: the kit burned, 17 -> 0."""
    if snap is None or getattr(snap, "hazards_known", False):
        return False
    dim = getattr(snap, "dimension", None)
    if dim is Dimension.END:
        return False  # no lava in the End: no look behind each block a dig there breaks
    return dim is not Dimension.OVERWORLD or feet.y < LAVA_POCKET_Y


def lava_evidence_now(mc: MotorContext, snap: Snapshot | None) -> tuple[list[Vec3], bool]:
    from ..hazards import lava_evidence

    if snap is None:
        return [], False
    return lava_evidence(mc, snap)


async def _seal_opening(mc: MotorContext, target: BlockPos, lava: list[BlockPos]) -> tuple[str | None, str]:
    """Place a non-flammable block back into ``target`` (it replaces the lava flowing in) against the first face the
    eye reaches: the floor under the opening, a side neighbour that is not lava, the block above. Returns (the item,
    "") or (None, why not)."""
    s = await mc.snap(F3)
    item = next((it for it in SEAL_BLOCKS if s.hotbar_index_of(it) is not None), None)
    if item is None:
        return None, "no stone, cobblestone or dirt in the hotbar"
    feet = s.position
    if feet is None:
        return None, "position unknown"
    eye = mc.eye(feet)
    wet = set(lava) | {target}
    supports = [BlockFace(target.offset(0, -1, 0), Face.UP)]
    for f in (Face.NORTH, Face.SOUTH, Face.EAST, Face.WEST):
        dx, dy, dz = f.normal
        supports.append(BlockFace(target.offset(-dx, -dy, -dz), f))
    supports.append(BlockFace(target.offset(0, 1, 0), Face.DOWN))
    why = "no face of a block beside the opening faces the eye"
    tries = 0
    for bf in supports:
        if bf.block in wet or bf.face not in visible_faces(eye, bf.block) or distance_to_block(eye, bf.block) > mc.facts.block_reach:
            continue
        tries += 1
        try:
            r = await place_on(mc, bf, item, stepping=False)
        except MotorAbort as abort:
            why = f"{abort.result.reason}: {abort.result.detail}"[:120]
            if tries >= 3:
                break
            continue
        if r.ok:
            return item, ""
        why = r.reason
    return None, why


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
        mc.hard_stop("motor.refused_bed_dimension", f"bed in {snap.dimension.value if snap.dimension else 'an unknown dimension'} (gate.bed.outside_overworld)")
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

    async def aim(step: bool | None) -> tuple[Snapshot, Face]:
        try:
            return await aim_at_block(mc, face.block, want_face=face.face, stepping=step)
        except MotorAbort as abort:
            occ = abort.result.data.get("occluder") if abort.result.reason == "motor.target_occluded" else None
            if occ is not None and tuple(occ) == (cell.x, cell.y, cell.z):
                # the face is covered by a block in the very cell to fill (live S2 v3 111915: "(-1044, 64, 725) hides
                # (-1044, 63, 725)", the cobblestone placed there a minute earlier): the cell is taken, not hidden
                raise fail("motor.place_cell_occupied", f"{cell} already holds a block (it covers the {face.face.name.lower()} face of {face.block})", data={"cell": (cell.x, cell.y, cell.z)}) from None
            raise

    if not was_sneaking:
        # coarse aim first (move-pause-check in the pause tier; a pause would release sneak)
        s, hit = await aim(stepping)
    async with mc.holding(mc.keys.model_copy(update={"sneak": True})):
        if not was_sneaking:
            await mc.wait(1)  # the eye drops to the sneaking height
        s, hit = await aim(False)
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
