"""Movement primitives: walk to a coordinate, centre in a cell, staircase down and up,
pillar up, sneak-bridge, and the Nether trench tunnel.

Every step is checked against the F3 position. The hard-safety rules live here:

* sneak within the risk policy's edge margin of a drop deeper than the voluntary-drop limit
  or of lava (``gate.edge.sneak_near_edge``); never sprint;
* stop before lava within the lava margin ahead, before a void edge, and before a drop
  deeper than the voluntary-drop limit;
* never break the block underfoot or overhead, never dig straight down: staircases clear the
  *front* column only and step diagonally (``gate.dig.*``);
* stop as soon as a break exposes lava; stop at an air opening below the next step (the
  stronghold dig stops there);
* the camera stays pitched down while walking in the End (``gate.end.camera_down_while_moving``),
  walking never jumps there unless the caller allows it, and no move leaves the pillar ring
  (``end.pillars.ring_radius``) outward unless the caller is the arrival skill
  (``allow_outside_ring``; ``gate.end.inside_pillar_ring``);
* an unknown hazard channel is never "no hazards": walking sneaks (sneak-speed chunks),
  bridging refuses (``motor.hazards_unreadable``) and digs stop when a break's lava check
  could not be made;
* a view-limited hazard reading (the pixel body: :mod:`rsg.motor.hazards`) is "no hazards"
  only where a view verified it: walking sneaks while lava is seen within the margin, while a
  column of the corridor the next move sweeps (plus the lava margin beyond it) is not verified
  free of lava, or (the colour cues cannot see drops) while the next move's floor was not
  confirmed by the F3 ground probe; a walk or a bridge first looks around when the columns it
  needs were never in view;
* Nether digs stay ``config.lava_sea_clearance_blocks`` above the lava sea
  (``nether.lava_sea_y``; ``motor.below_lava_sea``);
* the trench tunnel keeps a 2-wide cut with the left floor one block lower (Tutorial:Nether
  survival); the plain 1x2 tunnel exists only as the separately tagged skill.
"""

from __future__ import annotations

import contextlib
import math
from dataclasses import dataclass, field
from typing import Any

from rsg.core.body import KeyState, LookMode
from rsg.core.evidence import EvidenceKind
from rsg.core.observation import HazardKind, HazardObservation, ObsChannel
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees, yaw_to

from ..context import F3, MotorAbort, MotorContext, fail
from ..gait import GaitTrace, SneakLatch, expected_progress, glide, ticks_to_cover, walk_distance
from ..geometry import BlockFace, Face, Heading, cell_feet_center, feet_block, horizontal_distance
from ..hazards import FALL_CARRY_MIN_DEPTH, GROUND_PLANTS, corridor_columns, lava_check, memory, path_support, path_supported, supported_distance, survey_lava
from ..result import MotorResult
from ..sense import Snapshot, keep
from .aim import look_to
from .blocks import SEAL_BLOCKS, CellProbe, CellState, aim_at_block, break_target, guard_use_target, lava_near, place_on, probe_cell

HAZARDS = ObsChannel.HAZARDS


@dataclass
class HazardAssessment:
    hazards_known: bool = True  # False: the hazard channel was unknown or the relevant area unverified; ``near_edge`` is then forced
    near_edge: bool = False
    lava_unverified: bool = False  # view-limited reading: a lava column in the walking sector was not seen (or lava could not be placed)
    lava_unverified_dist: float | None = None  # horizontal distance to the nearest unverified corridor column (None: none / lava unplaceable)
    edge_unverified: bool = False  # view-limited reading without drop checks: the next move's floor was not confirmed
    drop_ahead: HazardObservation | None = None
    void_ahead: HazardObservation | None = None
    edge_seen: bool = False  # the hazard channel SAW a drop deeper than the voluntary-drop limit within the edge margin
    probe_drop: bool = False  # the F3 ground probe (walking pitch, along the heading) hit floor deeper than the limit
    probe_blind: bool = False  # the F3 ground probe hit nothing within reach (unverified, not a confirmed edge)
    water_ahead: HazardObservation | None = None  # a complete reading's water in the cells the next move sweeps
    lava_ahead: list[Vec3] = field(default_factory=list)
    lava_near: list[Vec3] = field(default_factory=list)


def _ahead_cells(pos: Vec3, yaw: float, reach: float = 0.9, half_width: float = 0.3) -> set[tuple[int, int]]:
    """Columns the hitbox (``half_width`` either side of the centre line) sweeps moving
    ``reach`` blocks along ``yaw`` (the feet column excluded)."""
    y = math.radians(yaw)
    fx, fz = -math.sin(y), math.cos(y)
    lx, lz = math.cos(y), math.sin(y)
    out = set()
    side_off = max(0.0, half_width - 0.01)  # just inside the hitbox edge
    for d in sorted({min(0.35, reach), min(0.6, reach), reach}):
        for side in (-side_off, 0.0, side_off):
            out.add((math.floor(pos.x + fx * d + lx * side), math.floor(pos.z + fz * d + lz * side)))
    out.discard((math.floor(pos.x), math.floor(pos.z)))
    return out


def drop_limits(mc: MotorContext, health: float | None, *, allow_drop: bool = False) -> tuple[int, int]:
    """(step-down limit, deliberate-drop limit) of a walk, in blocks.

    The step-down limit is the voluntary-drop limit (3: no fall damage in 1.16, damage = distance - 3).
    A walk that starts with at least ``walk_drop_healthy_min_hp`` health may also drop down to
    ``walk_drop_healthy_blocks`` (5: at most 2 HP) onto a landing the F3 probe reached with nothing
    fluid on it (:meth:`~rsg.motor.hazards.HazardMemory.deep_floor_ok`). Live S1 2026-10-07 (attempt
    162022, a snowy peak at y 110): walks refused every drop deeper than 2 blocks and the mountain
    could not be descended for 13 minutes."""
    cfg = mc.config
    step = mc.risk.max_voluntary_drop_blocks if allow_drop else min(mc.risk.max_voluntary_drop_blocks, cfg.walk_max_step_down)
    deep = step
    if health is not None and health >= cfg.walk_drop_healthy_min_hp and cfg.walk_drop_healthy_blocks > step:
        deep = int(cfg.walk_drop_healthy_blocks)
    return step, deep


def assess_hazards(mc: MotorContext, snap: Snapshot, pos: Vec3, heading_yaw: float, *, reach: float = 0.9, path: float | None = None, deep_limit: int | None = None, lava_margin: float | None = None) -> HazardAssessment:
    """Classify the hazard channel relative to the feet and the travel heading (``reach``:
    how far the next move can carry the hitbox centre; ``path``: the length of the next
    unsneaked move, for the floor check, default ``reach``).

    An unknown hazard channel forces ``near_edge`` (sneak) and ``hazards_known=False``; the
    F3 ground probe and the targeted fluid still apply. A view-limited reading (a coverage,
    :mod:`rsg.motor.hazards`) counts as known only when the lava columns of the walking
    corridor (:func:`walk_corridor`: swept by the next move of ``path``, plus the lava margin
    beyond it) are verified by this view or a recent one, and, when the reading does not check
    drops, when the F3 ground probe confirmed the floor under the whole next move
    (:func:`~rsg.motor.hazards.path_supported`); otherwise ``near_edge`` (sneak) is forced.
    Lava and drops it SAW count at any confidence. ``deep_limit`` (a healthy walk's deliberate-drop
    limit, :func:`drop_limits`): a drop down to it is no edge when the F3 probe reached its landing
    with nothing fluid on it (:meth:`~rsg.motor.hazards.HazardMemory.deep_floor_ok`), whatever the
    reading (a hazard channel's depth alone proves no landing: it may be capped). ``lava_margin``: the gap at which
    lava ahead counts (default the risk policy's lava margin; minimal safety passes the walk's stopping distance).
    """
    complete = snap.hazards_known
    cov = None if complete else snap.hazard_coverage
    out = HazardAssessment(hazards_known=complete)
    if not complete and cov is None:
        out.near_edge = True
    limit = mc.risk.max_voluntary_drop_blocks
    margin = mc.risk.edge_sneak_margin_blocks
    ahead = _ahead_cells(pos, heading_yaw, reach + 0.3, mc.facts.player_width / 2.0)
    landing = limit if deep_limit is None else max(limit, deep_limit)
    mem = memory(mc)
    from ..hazards import _now

    now_t, ttl = _now(snap), mc.config.hazard_memory_ticks
    level = math.floor(pos.y + 1e-3)
    for hz in snap.hazard_items(HazardKind.DROP, HazardKind.VOID):
        if hz.position is None:
            continue
        deep = hz.kind is HazardKind.VOID or hz.depth_blocks is None or hz.depth_blocks > limit
        if deep and landing > limit and hz.kind is HazardKind.DROP and hz.depth_blocks is not None and hz.depth_blocks <= landing:
            # a deeper landing only where the F3 probe reached it with nothing fluid on it: a depth from
            # the hazard channel alone may be capped (the simulator reports 5 for a hole to the lava sea)
            deep = not mem.deep_floor_ok((math.floor(hz.position.x), math.floor(hz.position.z)), level, landing, now_t, ttl)
        if not deep:
            continue
        cell = (math.floor(hz.position.x), math.floor(hz.position.z))
        gx = max(cell[0] - pos.x, 0.0, pos.x - (cell[0] + 1))
        gz = max(cell[1] - pos.z, 0.0, pos.z - (cell[1] + 1))
        if math.hypot(gx, gz) <= margin:
            out.near_edge = True
            out.edge_seen = True
        if cell in ahead:
            if hz.kind is HazardKind.VOID:
                out.void_ahead = hz
            elif out.drop_ahead is None:
                out.drop_ahead = hz
    # F3 ground probe: walking pitched down, the targeted block is the floor a few blocks
    # ahead; no block, or one deeper than the voluntary-drop limit, means an edge is close.
    f = snap.f3
    if f is not None and f.facing is not None and f.facing.pitch >= 10.0 and abs(wrap_degrees(f.facing.yaw - heading_yaw)) <= 30.0:
        tb = f.targeted_block
        floor_y = math.floor(pos.y + 1e-3) - 1
        if tb is None or (tb.y < floor_y - limit and not (landing > limit and mem.deep_floor_ok((tb.x, tb.z), level, landing, now_t, ttl))):
            out.near_edge = True
            out.probe_blind = tb is None
            out.probe_drop = tb is not None
    if complete:
        for hz in snap.hazard_items(HazardKind.WATER):
            if hz.position is not None and (math.floor(hz.position.x), math.floor(hz.position.z)) in ahead and hz.position.y <= math.floor(pos.y + 1e-3) + 0.5:
                out.water_ahead = out.water_ahead or hz
    near = lava_near(mc, snap, pos, margin=lava_margin)
    out.lava_near = near
    if near:
        out.near_edge = True
    for p in near:
        if abs(p.x - pos.x) < 1e-6 and abs(p.z - pos.z) < 1e-6:
            out.lava_ahead.append(p)
            continue
        bearing = yaw_to(pos, p)
        if abs(wrap_degrees(bearing - heading_yaw)) <= mc.config.hazard_cone_deg:
            out.lava_ahead.append(p)
    if cov is not None:
        cols = walk_corridor(mc, pos, heading_yaw, reach if path is None else path)
        chk = lava_check(mc, snap, pos, mc.risk.lava_avoid_margin_blocks, columns=cols)
        out.lava_unverified = bool(chk.unverified) or chk.lava_unlocated
        if chk.unverified and not chk.lava_unlocated:
            out.lava_unverified_dist = min(_gap(c, pos) for c in chk.unverified)
        if not cov.checks(HazardKind.DROP):
            out.edge_unverified = not path_supported(mc, snap, pos, heading_yaw, reach if path is None else path)
        out.hazards_known = not (out.lava_unverified or out.edge_unverified)
        if not out.hazards_known:
            out.near_edge = True
    return out


FIRE_BLOCK = "minecraft:fire"
FIRE_SLACK_BLOCKS = 0.15
"""Added to the hitbox half-width when a fire cell is matched against the next move (a pixel position is an estimate)."""


def fire_points(snap: Snapshot) -> list[Vec3]:
    """Fire the hazard channel saw (any confidence) and a fire block on the F3 targeted-block line."""
    pts = [h.position for h in snap.hazard_items(HazardKind.FIRE) if h.position is not None]
    tb = snap.targeted_block
    if tb is not None and snap.targeted_block_id == FIRE_BLOCK:
        pts.append(Vec3(tb.x + 0.5, tb.y + 0.5, tb.z + 0.5))
    return pts


def fire_in_path(pos: Vec3, heading_yaw: float, length: float, points: list[Vec3], *, half_width: float, slack: float = FIRE_SLACK_BLOCKS) -> list[Vec3]:
    """The fire cells (at the feet's level, the head's or a step down) the hitbox would overlap moving ``length`` blocks
    along ``heading_yaw`` from ``pos``. A cell the hitbox overlaps where it stands now is left out: walking on is the
    way out of it. Vanilla sets an entity whose box overlaps a fire cell on fire (8 s, 1 HP a second), whatever the
    fire's thin shape."""
    if length <= 0.0 or not points:
        return []
    y = math.radians(heading_yaw)
    fx, fz = -math.sin(y), math.cos(y)
    level = math.floor(pos.y + 1e-3)
    hw = half_width + slack
    n = max(1, int(math.ceil(length / 0.2)))
    out: list[Vec3] = []
    for p in points:
        cx, cy, cz = math.floor(p.x), math.floor(p.y), math.floor(p.z)
        if not (level - 1 <= cy <= level + 1):
            continue
        if cx - hw < pos.x < cx + 1 + hw and cz - hw < pos.z < cz + 1 + hw:
            continue  # already in it: the walk leaves it
        for i in range(1, n + 1):
            d = length * i / n
            x, z = pos.x + fx * d, pos.z + fz * d
            if cx - hw < x < cx + 1 + hw and cz - hw < z < cz + 1 + hw:
                out.append(p)
                break
    return out


def _gap(col: tuple[int, int], pos: Vec3) -> float:
    """Horizontal distance from ``pos`` to the nearest point of column ``col``."""
    gx = max(col[0] - pos.x, 0.0, pos.x - (col[0] + 1))
    gz = max(col[1] - pos.z, 0.0, pos.z - (col[1] + 1))
    return math.hypot(gx, gz)


def walk_corridor(mc: MotorContext, pos: Vec3, heading_yaw: float, move: float) -> list[tuple[int, int]]:
    """Columns a view-limited reading must verify free of lava before an unsneaked move of
    ``move`` blocks: those the hitbox sweeps over the move plus the lava margin beyond it (where
    lava would stop the next move). Lava SEEN anywhere within the margin forces a sneak anyway."""
    return corridor_columns(pos, heading_yaw, move + mc.risk.lava_avoid_margin_blocks, mc.facts.player_width / 2.0)


def step_ahead(mc: MotorContext, snap: Snapshot, pos: Vec3, heading_yaw: float, *, max_dist: float = 1.8) -> bool:
    """F3 shows a 1-high step right ahead: walking pitched down along ``heading_yaw``, the
    targeted block sits at FEET level within ``max_dist`` (horizontally) in front. The walking
    ray passes the next cell at about knee-to-head height, so a block one level up there (a
    2-high wall) would be targeted instead; a targeted feet-level block means the cell above it
    is open at its near face."""
    f = snap.f3
    if f is None or f.facing is None or f.targeted_block is None:
        return False
    if f.facing.pitch < 10.0 or abs(wrap_degrees(f.facing.yaw - heading_yaw)) > 30.0:
        return False
    tb = f.targeted_block
    if tb.y != math.floor(pos.y + 1e-3) or f.targeted_block_id in GROUND_PLANTS:
        return False  # a grass / flower / snow layer at the feet level is walked through, not climbed
    cx, cz = tb.x + 0.5, tb.z + 0.5
    if math.hypot(cx - pos.x, cz - pos.z) > max_dist:
        return False
    if (tb.x, tb.z) not in _ahead_cells(pos, heading_yaw, max_dist, mc.facts.player_width / 2.0):
        return False  # a step beside the path (live W1 2026-10-06: a corner block diagonal to a wall drew 61 jumps)
    if (tb.x, tb.y, tb.z) in failed_steps(mc):
        return False  # a jump at it already left the feet where they were (this run, any skill call)
    # headroom: the crosshair ray must enter the block through its TOP face, i.e. it crossed the cell
    # above the step first. A ray entering a side face (a steep probe, or a step still far away) cannot
    # tell a 1-high step from the foot of a 2-high wall (sim 2026-10-06: probe aiming made the walk
    # jump into a wall); the walk gets closer, or the probe looks again, before it jumps.
    eye_h = mc.facts.eye_height_for(mc.sneak_held)
    return _ray_entry_face(Vec3(pos.x, pos.y + eye_h, pos.z), f.facing.yaw, f.facing.pitch, tb) == "top"


def failed_steps(mc: MotorContext) -> set[tuple[int, int, int]]:
    """Step blocks a jump did not climb. Kept for the whole run when the executive shares a set
    under ``ctx.extras["motor.failed_steps"]`` (every skill call has its own MotorContext: a walk
    re-issued after ``motor.blocked`` must not jump at the same block again), else per context."""
    shared = getattr(getattr(mc, "ctx", None), "extras", {}).get("motor.failed_steps") if hasattr(getattr(mc, "ctx", None), "extras") else None
    if isinstance(shared, set):
        return shared
    local = getattr(mc, "_failed_steps", None)
    if not isinstance(local, set):
        local = set()
        mc._failed_steps = local  # type: ignore[attr-defined]
    return local


def _ray_entry_face(eye: Vec3, yaw: float, pitch: float, block: Any) -> str | None:
    """Which face of ``block``'s unit cube the ray from ``eye`` along (``yaw``, ``pitch``) enters
    through: "top", "bottom" or "side" (None: it misses the cube)."""
    y, p = math.radians(yaw), math.radians(pitch)
    d = (-math.sin(y) * math.cos(p), -math.sin(p), math.cos(y) * math.cos(p))
    o = (eye.x, eye.y, eye.z)
    lo = (float(block.x), float(block.y), float(block.z))
    t_near, t_far, axis = -math.inf, math.inf, None
    for i in range(3):
        if abs(d[i]) < 1e-12:
            if not (lo[i] <= o[i] <= lo[i] + 1.0):
                return None
            continue
        t1, t2 = (lo[i] - o[i]) / d[i], (lo[i] + 1.0 - o[i]) / d[i]
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > t_near:
            t_near, axis = t1, i
        t_far = min(t_far, t2)
    if t_near > t_far or t_far < 0 or axis is None:
        return None
    if axis == 1:
        return "top" if d[1] < 0 else "bottom"
    return "side"


def _walk_pitch(mc: MotorContext, snap: Snapshot, pitch: float | None) -> float:
    if pitch is not None:
        if snap.dimension is Dimension.END:
            return max(pitch, mc.config.end_walk_pitch_deg)
        return pitch
    if snap.dimension is Dimension.END:
        return max(mc.config.walk_pitch_deg, mc.config.end_walk_pitch_deg)
    return mc.config.walk_pitch_deg


async def _face_heading(mc: MotorContext, snap: Snapshot, yaw: float, pitch: float, *, need: tuple[ObsChannel, ...] = (F3,)) -> Snapshot:
    """Turn to (``yaw``, ``pitch``) with one relative look when off by more than a few degrees,
    then re-capture (``need``: channels the caller requires in the fresh snapshot)."""
    f = snap.facing
    if f is None:
        raise fail("motor.f3_unreadable", "facing unknown")
    dy, dp = wrap_degrees(yaw - f.yaw), pitch - f.pitch
    if abs(dy) > 2.0 or abs(dp) > 5.0:
        await mc.look(dy, dp, LookMode.REL)  # kept frozen under the tick freeze (MotorContext.look)
        snap = await mc.snap(*need)
    return snap


def _lava_read_on_f3(snap: Snapshot, points: list[Vec3]) -> bool:
    """Some of ``points`` lies in the cell the F3 fluid line reads as lava now (the lava is verified, not a pixel
    estimate)."""
    tf = snap.targeted_fluid
    if tf is None or "lava" not in tf[1]:
        return False
    return any((math.floor(p.x), math.floor(p.y), math.floor(p.z)) == (tf[0].x, tf[0].y, tf[0].z) or (abs(p.x - (tf[0].x + 0.5)) <= 0.5 and abs(p.z - (tf[0].z + 0.5)) <= 0.5) for p in points)


def end_or_unknown(snap: Snapshot) -> bool:
    """The End, or a dimension F3 did not report (End-only rules then apply: fail closed)."""
    return snap.dimension is None or snap.dimension is Dimension.END


def refuse_outside_ring(mc: MotorContext, snap: Snapshot, here: tuple[float, float], nxt: tuple[float, float], *, allow: bool) -> None:
    """``gate.end.inside_pillar_ring``: in the End, refuse a move whose destination lies beyond
    the pillar ring radius *and* farther from (0, 0) than the start (moving inward from the
    arrival platform stays allowed)."""
    if allow or not end_or_unknown(snap):
        return
    radius = mc.facts.end_ring_radius()
    d_next, d_here = math.hypot(*nxt), math.hypot(*here)
    if d_next > radius and d_next > d_here + 1e-6:
        raise fail("motor.refused_outside_pillar_ring", f"({nxt[0]:.1f}, {nxt[1]:.1f}) is {d_next:.1f} from the centre, beyond the ring radius {radius:g} (gate.end.inside_pillar_ring)", data={"radius": radius, "distance": d_next})


def refuse_below_lava_sea(mc: MotorContext, snap: Snapshot, feet_y: int) -> None:
    """Nether digs keep the feet at least ``config.lava_sea_clearance_blocks`` above the lava sea."""
    if snap.dimension is not None and snap.dimension is not Dimension.NETHER:
        return
    sea = mc.facts.nether_lava_sea_y()
    if feet_y <= sea + mc.config.lava_sea_clearance_blocks:
        raise fail("motor.below_lava_sea", f"feet level {feet_y} is within {mc.config.lava_sea_clearance_blocks} of the lava sea (y {sea})", data={"lava_sea_y": sea, "feet_y": feet_y})


async def walk_to(
    mc: MotorContext,
    target: Vec3 | tuple[float, float],
    tol: float = 0.35,
    *,
    sneak: bool | None = None,
    allow_jump: bool | None = None,
    allow_drop: bool = False,
    allow_water: bool = False,
    allow_outside_ring: bool = False,
    pitch: float | None = None,
    max_ticks: int | None = None,
) -> MotorResult:
    """Walk to the (x, z) of ``target`` within ``tol`` blocks, F3-guided, with a continuous gait.

    The gait reads with the world going, also inside a dig primitive's frozen-read scope
    (:meth:`MotorContext.running_reads`: its timing model counts ticks between captures).

    The movement keys stay held across captures while the heading continues; small heading errors
    are corrected with the camera while walking, and the keys are released only at decision points
    (arrival, a hazard stop, a big turn, a glance that must happen at rest, a stall). Near the
    target the walk releases early and coasts (the vanilla glide), then taps.

    Gait rules (live micro-bench T1 2026-10-06, requests.md 14:58):

    * **Sneak** only for a reason: lava seen within the margin or a lava column of the corridor
      not verified, a drop deeper than the voluntary-drop limit SEEN (hazard channel or the F3
      probe) within the edge margin, an unknown hazard channel, floor the F3 probe could not
      confirm after the walk's glances, or (tight tolerances only) the final approach. A
      :class:`~rsg.motor.gait.SneakLatch` keeps the key on until the reason has been gone for a
      while, so it never toggles chunk by chunk.
    * **Floor** under the next move must be F3-confirmed (cached in the hazard memory with a TTL);
      when it is not, the walk glances down the heading (keys held when there is room to stop)
      instead of sneaking. Confirmed floor deeper than ``config.walk_max_step_down`` ends the walk
      with ``motor.drop_ahead`` and probed water with ``motor.water_ahead`` (unless ``allow_drop``
      / ``allow_water``).
    * **Jump** only when :func:`step_ahead` confirms a 1-high step (the F3 targeted block at the
      feet level right ahead), never on a generic stall. Stalls are judged against the vanilla
      acceleration model for the ticks the keys were really held.

    Never sprints. In the End a target beyond the pillar ring (moving outward) is refused unless
    ``allow_outside_ring``. ``data["gait"]`` counts cycles by gait reason; ``data["gait_metrics"]``
    holds the per-walk gait trace (:class:`~rsg.motor.gait.GaitTrace`).
    """
    async with mc.running_reads():
        return await _walk_to(mc, target, tol, sneak=sneak, allow_jump=allow_jump, allow_drop=allow_drop, allow_water=allow_water, allow_outside_ring=allow_outside_ring, pitch=pitch, max_ticks=max_ticks)


async def _walk_to(
    mc: MotorContext,
    target: Vec3 | tuple[float, float],
    tol: float,
    *,
    sneak: bool | None,
    allow_jump: bool | None,
    allow_drop: bool,
    allow_water: bool,
    allow_outside_ring: bool,
    pitch: float | None,
    max_ticks: int | None,
) -> MotorResult:
    path_surveys = 0
    tx, tz = (target.x, target.z) if isinstance(target, Vec3) else (float(target[0]), float(target[1]))
    goal = Vec3(tx, 0.0, tz)
    cfg = mc.config
    s = await mc.snap(F3, HAZARDS)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    refuse_outside_ring(mc, s, (pos.x, pos.z), (tx, tz), allow=allow_outside_ring)
    if allow_jump is None:
        allow_jump = not end_or_unknown(s)
    v_walk = mc.facts.speed_bps("walk") / 20.0
    v_sneak = mc.facts.speed_bps("sneak") / 20.0
    lat = float(cfg.walk_input_latency_ticks)
    if sneak is None and not s.hazards_known and s.hazard_coverage is not None and horizontal_distance(pos, goal) > tol:
        # a view-limited hazard reading: look at the corridor's lava columns no view has covered yet
        d0 = horizontal_distance(pos, goal)
        cols = walk_corridor(mc, pos, yaw_to(pos, goal), min(d0, _lookahead(cfg, v_walk, lat, float(cfg.walk_poll_ticks))))
        s = await survey_lava(mc, s, pos, mc.risk.lava_avoid_margin_blocks, columns=cols)
        pos = s.position or pos
        if d0 > cfg.walk_path_survey_min_blocks and pitch is None and not end_or_unknown(s) and s.facing is not None:
            # one look along the whole path at a shallow pitch: its corridor columns stay verified in
            # the hazard memory for the walk (live W1 2026-10-06: at 854x480 points and GUI 3 the
            # overlays leave ~4 % of a frame verifiable, and only its centre strip, far ahead at
            # shallow pitches; every walk sneaked on "lava unverified" columns the walking pitch never covered)
            await mc.look(wrap_degrees(yaw_to(pos, goal) - s.facing.yaw), cfg.walk_path_survey_pitch_deg - s.facing.pitch, LookMode.REL)
            s = await mc.snap(F3, HAZARDS)
            pos = s.position or pos
            path_surveys = 1
    start, start_health = pos, s.health
    trace = GaitTrace()
    trace.path_surveys = path_surveys
    latch = SneakLatch(min_on_ticks=cfg.walk_sneak_min_on_ticks, clear_ticks=cfg.walk_sneak_clear_ticks)
    glances = cfg.walk_floor_glances
    drop_limit, deep_limit = drop_limits(mc, start_health, allow_drop=allow_drop)
    clock = mc.ctx.clock
    t0 = _tick(s, clock)
    t_prev = t0
    held: KeyState | None = None  # the movement keys this walk holds right now (None: released)
    cycle_ticks = float(cfg.walk_poll_ticks)  # measured ticks per perception cycle (EMA)
    v_est = 0.0  # measured horizontal blocks per tick
    win_pos, win_tick, win_v0 = pos, t0, 0.0  # stall window (keys continuously held since)
    best = horizontal_distance(pos, goal)
    stall = 0
    last_jump = -1e9
    force_glance = False
    prev_y: float | None = None
    track_pitch: float | None = None  # the walking pitch raised to aim the F3 probe at unconfirmed floor
    track_col: tuple[int, int] | None = None
    edge_probe = False  # a sneaking stall: look straight down at the column ahead next cycle
    jump_from: tuple[float, tuple[int, int, int] | None] | None = None  # feet y and the step block of the last jump
    track_until = -1e9
    track_fine = False  # the tracked column lies past a deep step down's edge: hold its pitch to a degree, not 5

    async def apply(keys: KeyState) -> None:
        """Hold exactly keys (counting crouches: a sneak key going down is one toggle)."""
        nonlocal held
        if keys.sneak and not (held is not None and held.sneak):
            trace.sneak_toggles += 1
        await mc.set_keys(keys)
        held = keys

    async def stop(*, counted: bool = True, keep_sneak: bool = True) -> None:
        """Release the movement keys. A latched sneak stays held through a stop (a glance, a turn):
        un-crouching and re-crouching around every stop is the flicker the user saw."""
        nonlocal held
        if held is None or not (held.forward or held.jump or held.back):
            if held is not None and not keep_sneak:
                await mc.release()
                held = None
            return
        if counted:
            trace.stops += 1
        if keep_sneak and held.sneak and (sneak or latch.on):
            await apply(KeyState(sneak=True))
        else:
            await mc.release()
            held = None
            if sneak is None:
                latch.force_off()

    reported = False
    edge_warned: set[str] = set()  # minimal safety: forced-sneak reasons already reported this walk
    lava_glances = 0  # minimal safety: looks that let F3 verify a pixel-only lava stop
    blind_jumped = False  # minimal safety: the one jump a stalled walk takes before motor.blocked

    def done(ok: bool = False, reason: str = "", **extra: Any) -> dict[str, Any]:
        """The result data (gait counts and metrics); publishes the walk's GaitReport once."""
        nonlocal reported
        trace.ticks = max(0, int(round(_tick(s, clock) - t0)))
        metrics = trace.as_dict()
        if not reported:
            reported = True
            _publish_gait(mc, ok, reason, (tx, tz), start, pos, metrics)
        return {"gait": dict(trace.reasons), "gait_metrics": metrics, **extra}

    try:
        for _ in range(cfg.walk_max_steps):
            mc.check_cancel()
            now = _tick(s, clock)
            dist = horizontal_distance(pos, goal)
            if dist <= tol:
                await stop(counted=False, keep_sneak=False)
                s = await mc.settle(4)
                # the arrival frame gets the same checks as every step: a walk that reaches the target's
                # (x, z) while falling (a hole at the target) is a fall, never "arrived"
                pos = _after_step(mc, s, pos, start, start_health, trace, fall_limit=deep_limit)
                if horizontal_distance(pos, goal) <= tol + 0.1:
                    ev = s.f3_evidence(f"at {pos.x:.2f},{pos.z:.2f} ({horizontal_distance(pos, goal):.2f} from target)", before=(start.x, start.y, start.z), after=(pos.x, pos.y, pos.z))
                    return MotorResult.success([ev], data={"position": (pos.x, pos.y, pos.z), "ticks": int(round(now - t0)), **done(True, "core.ok")})
                continue
            if max_ticks is not None and now - t0 >= max_ticks:
                break
            f = s.facing
            if f is None:
                raise fail("motor.f3_unreadable", "facing unknown")
            heading = yaw_to(pos, goal) if dist > 1e-6 else f.yaw
            want_pitch = _walk_pitch(mc, s, pitch)
            dyaw = wrap_degrees(heading - f.yaw)
            moving = held is not None and held.forward
            if moving and abs(dyaw) > cfg.walk_steer_max_deg:
                await stop()  # a big turn (an overshoot, a detour): never sweep the hitbox sideways at speed
                moving = False
            v_now = v_est if moving else 0.0
            look = _lookahead(cfg, v_walk, lat, cycle_ticks)
            path = min(dist, look)
            lava_margin = None
            if mc.minimal:
                # MotorConfig.safety minimal: lava stops the walk only where the walk would reach it: the distance the
                # next cycle and the glide carry the hitbox, never farther than the goal (the walk coasts to a stop on
                # it) plus the hitbox and 0.1 b (live S2 2026-10-09: "goto the lava (tol=3)" and walk_bearing toward
                # the pool stopped 2 blocks out, every time)
                v_stop = max(v_now, v_walk)
                lava_margin = min(mc.risk.lava_avoid_margin_blocks, v_stop * (max(1.0, cycle_ticks) + lat) + glide(v_stop) + 0.3, max(0.0, dist - tol) + 0.4)
            hz = assess_hazards(mc, s, pos, heading, reach=min(0.6, dist), path=path, deep_limit=deep_limit, lava_margin=lava_margin)
            progressed = horizontal_distance(start, pos) > 0.5
            if hz.lava_ahead and mc.minimal and not s.hazards_known:
                # minimal safety: pixel lava is a raised-plane estimate (a lower bound of its distance). One the F3 line
                # explains (it read lava farther along that bearing, lower down) is no lava here; lava the F3 line read
                # within the stopping distance always stops the walk
                mem = memory(mc)
                from ..hazards import _now as _hz_now

                t_now, ttl = _hz_now(s), 4 * mc.config.hazard_memory_ticks
                eye = mc.eye(pos)
                real = [q for q in mem.lava_read_near(pos, mc.risk.lava_avoid_margin_blocks if lava_margin is None else lava_margin, t_now, ttl) if abs(wrap_degrees(yaw_to(pos, q) - heading)) <= mc.config.hazard_cone_deg]
                rest = [q for q in hz.lava_ahead if not mem.phantom(eye, q, t_now, ttl)]
                hz.lava_ahead = real + [q for q in rest if q not in real]
            if hz.lava_ahead and mc.minimal and not s.hazards_known and lava_glances < 3 and not _lava_read_on_f3(s, hz.lava_ahead):
                # minimal safety: a pixel reading puts lava on a raised plane, far nearer than a pool below (live S2
                # 2026-10-09: a pool 10 b ahead and 4 b down read 1.3 b ahead, every walk toward it stopped at once).
                # One look along that pixel ray lets the F3 fluid line name the real cell (perception then measures
                # the region to it); the walk goes on unless lava really lies within the stopping distance
                await stop()
                lp = min(hz.lava_ahead, key=lambda q: horizontal_distance(pos, q))
                f0 = s.facing
                if f0 is not None:
                    lava_glances += 1
                    eye = mc.eye(pos)
                    gy = yaw_to(eye, lp)
                    gp = -math.degrees(math.atan2(lp.y - eye.y, max(1e-6, math.hypot(lp.x - eye.x, lp.z - eye.z))))
                    await mc.ensure_running()
                    await mc.body.look(wrap_degrees(gy - f0.yaw), max(-89.0, min(89.0, gp)) - f0.pitch, LookMode.REL)
                    s = await mc.snap(F3, HAZARDS)
                    memory(mc).observe(mc, s)
                    pos = s.position or pos
                    s = await mc.snap(F3, HAZARDS)  # the next frame: the region measured to the cell F3 read
                    pos = s.position or pos
                    continue
            if hz.lava_ahead and mc.no_safety:
                mc.hard_stop("motor.lava_ahead", "lava within the margin ahead; walking on (safety none)")
            elif hz.lava_ahead:
                await stop()
                m = mc.risk.lava_avoid_margin_blocks if lava_margin is None else lava_margin
                lp = min(hz.lava_ahead, key=lambda q: horizontal_distance(pos, q))
                ev = s.evidence(ObsChannel.HAZARDS, EvidenceKind.READING, f"lava within {m:.1f} blocks ahead")
                raise fail("motor.lava_ahead", f"lava at {math.floor(lp.x)},{math.floor(lp.y)},{math.floor(lp.z)} within {m:.1f} blocks ahead (feet {pos.x:.1f},{pos.y:.0f},{pos.z:.1f}, {dist:.1f} b short of the goal)", evidence=keep([ev]), partial=progressed, data={"lava": [(p.x, p.y, p.z) for p in hz.lava_ahead], **done(False, "motor.lava_ahead")})
            # fire in the next move's path (live S2 v3 111915: lava set the oaks beside the pool burning; a site walk passed
            # the burning trunk, the player burned for 8 HP): stopped before it, whatever the safety level
            v_stop = max(v_now, v_walk)
            fire = fire_in_path(pos, heading, min(v_stop * (max(1.0, cycle_ticks) + lat) + glide(v_stop) + 0.3, max(0.0, dist - tol) + 0.4), fire_points(s), half_width=mc.facts.player_width / 2.0)
            if fire and mc.no_safety:
                mc.hard_stop("motor.fire_ahead", "fire in the next step; walking on (safety none)")
            elif fire:
                await stop()
                fp = fire[0]
                raise fail("motor.fire_ahead", f"fire at {math.floor(fp.x)},{math.floor(fp.y)},{math.floor(fp.z)} in the next step (feet {pos.x:.1f},{pos.y:.0f},{pos.z:.1f}, {dist:.1f} b short of the goal)", partial=progressed, data={"fire": [(p.x, p.y, p.z) for p in fire], **done(False, "motor.fire_ahead")})
            if hz.void_ahead is not None and mc.no_safety:
                mc.hard_stop("motor.void_ahead", "void edge ahead; walking on (safety none)")
            elif hz.void_ahead is not None:
                await stop()
                raise fail("motor.void_ahead", "void edge ahead", partial=progressed, data=done(False, "motor.void_ahead"))
            if hz.drop_ahead is not None and not allow_drop:
                d = hz.drop_ahead
                if mc.minimal:  # MotorConfig.safety minimal: warned once, the walk goes on (the model chose the target)
                    mc.soft_refusal("motor.drop_ahead", f"drop of {d.depth_blocks} blocks ahead; walking on")
                    allow_drop = True
                else:
                    await stop()
                    raise fail("motor.drop_ahead", f"drop of {d.depth_blocks} blocks ahead", partial=progressed, data={"depth": d.depth_blocks, **done(False, "motor.drop_ahead")})
            swim = _swimming(mc, s)
            if hz.water_ahead is not None and not allow_water and not swim:
                if mc.minimal:  # MotorConfig.safety minimal: water is not lethal; warned once, the walk goes on
                    mc.soft_refusal("motor.water_ahead", "water ahead; walking on")
                    allow_water = True
                else:
                    await stop()
                    raise fail("motor.water_ahead", "water ahead", partial=progressed, data=done(False, "motor.water_ahead"))
            # floor under the next move: F3-confirmed columns (cached), unless the reading checks drops itself
            trusts_drops = s.hazards_known or (s.hazard_coverage is not None and s.hazard_coverage.checks(HazardKind.DROP))
            floor_unverified = False
            if not trusts_drops and not swim:
                sup = supported_distance(mc, s, pos, heading, path, drop_limit=drop_limit, deep_limit=deep_limit)
                stop_d = v_now * lat + glide(v_now) + 0.25
                if sup.blocker == "water" and not allow_water and sup.distance <= stop_d + 1.0:
                    if mc.minimal:  # live FULL 2026-10-09 attempt 014042: four walks to gravel stopped at a river
                        mc.soft_refusal("motor.water_ahead", f"water at {sup.column} ahead; walking on")
                        allow_water = True
                    else:
                        await stop()
                        raise fail("motor.water_ahead", f"water at {sup.column} ahead", partial=progressed, data={"column": sup.column, **done(False, "motor.water_ahead")})
                if sup.blocker == "drop" and not allow_drop and sup.distance <= stop_d + 1.0:
                    if mc.minimal:  # MotorConfig.safety minimal: warned once, the walk goes on
                        mc.soft_refusal("motor.drop_ahead", f"floor deeper than {drop_limit} blocks at {sup.column} ahead; walking on")
                        allow_drop = True
                    else:
                        await stop()
                        raise fail("motor.drop_ahead", f"floor deeper than {drop_limit} blocks at {sup.column} ahead", partial=progressed, data={"column": sup.column, **done(False, "motor.drop_ahead")})
                if (sup.blocker == "unverified" or force_glance) and (pitch is not None or end_or_unknown(s)):
                    force_glance = False  # the camera is pinned (caller pitch, the End): no probe aim, sneak over it
                    floor_unverified = sup.blocker == "unverified"
                elif sup.blocker == "unverified" or force_glance:
                    # aim the walking F3 probe at the first unconfirmed floor column. Plants and step
                    # edges hide the cell behind them from a fixed pitch (sim gait course 2026-10-06:
                    # six glances were spent in ten blocks of grass, then the walk sneaked, and a sneak
                    # at a step-down edge cannot leave the plateau). The same column still unconfirmed
                    # a cycle later: aim steeper (the cell lies below a ledge or behind a plant).
                    col = sup.column if sup.blocker == "unverified" else None
                    # a column past a deep step down's edge (where the fall lands, hazards.path_support):
                    # aimed at its expected depth, as steep as an edge probe, never replaced by the edge probe
                    carry_drop = sup.drop if sup.blocker == "unverified" else 0
                    steepest = cfg.walk_edge_probe_pitch_deg if carry_drop > 0 else cfg.walk_probe_max_pitch_deg
                    if edge_probe and not carry_drop:
                        yh = math.radians(heading)
                        col = (math.floor(pos.x - math.sin(yh) * 0.65), math.floor(pos.z + math.cos(yh) * 0.65))
                    tried_max = col is not None and col == track_col and track_pitch is not None and track_pitch >= steepest - 0.5
                    # the first aim at a column stays at most walk_probe_pitch_deg (a steeper view stops
                    # covering the lava corridor ahead); steeper only when that did not confirm it
                    aim = _probe_pitch(mc, pos, col, heading, v_now * (lat + cycle_ticks), want_pitch, cap=cfg.walk_probe_pitch_deg, drop=carry_drop)
                    if col is not None and col == track_col and track_pitch is not None:
                        aim = max(aim, min(steepest, track_pitch + cfg.walk_probe_escalate_deg))
                    elif force_glance:
                        aim = max(aim, min(cfg.walk_probe_pitch_deg, f.pitch + cfg.walk_probe_escalate_deg))
                    if edge_probe:
                        if not carry_drop:
                            aim = cfg.walk_edge_probe_pitch_deg
                        edge_probe = False
                        trace.edge_probes += 1
                    track_pitch, track_col, track_until = aim, col, now + cfg.walk_probe_hold_ticks
                    track_fine = carry_drop > 0
                    trace.probe_tracks += 1
                    if moving and (sup.distance >= stop_d or (force_glance and col is None)):
                        force_glance = False  # room to stop beyond it (or a stall): aim while the keys stay held
                    else:
                        if moving:
                            if glances > 0:  # no room to stop beyond the unconfirmed column: stop, then look
                                glances -= 1
                                trace.glances += 1
                                await stop()
                                moving = False
                        if not moving and not tried_max:
                            # at rest: look before moving onto floor nobody confirmed
                            force_glance = False
                            await mc.look(dyaw, aim - f.pitch, LookMode.REL)
                            s, t_prev, cycle_ticks, v_est = await _advance(mc, s, clock, t_prev, cycle_ticks, poll=0, held=held is not None)
                            pos = _after_step(mc, s, pos, start, start_health, trace, fall_limit=deep_limit)
                            continue
                        force_glance = False
                        floor_unverified = sup.blocker == "unverified"
            if track_pitch is not None and pitch is None:
                if now >= track_until:  # ease back toward the walking pitch, a few degrees per cycle
                    track_pitch = track_pitch - cfg.walk_probe_relax_deg
                    if track_pitch <= want_pitch:
                        track_pitch = None
                if track_pitch is not None:
                    want_pitch = max(want_pitch, track_pitch)
            reason: str | None
            if sneak is not None:
                reason = "sneak:caller" if sneak else None
            elif hz.lava_near:
                reason = "sneak:lava_seen"
            elif hz.lava_unverified and s.dimension is not Dimension.OVERWORLD and not (moving and pitch is None and hz.lava_unverified_dist is not None and hz.lava_unverified_dist > v_now * lat + glide(v_now) + mc.risk.lava_avoid_margin_blocks):
                reason = "sneak:lava_unverified"  # the Nether / End rules are unchanged (lava is common there)
            elif hz.edge_seen or _edges_near(mc, pos, now, deep_limit):
                reason = "sneak:edge_seen"
            elif not s.hazards_known and s.hazard_coverage is None:
                reason = "sneak:hazards_unknown"  # no hazard reading at all (perception down): fail closed
            elif floor_unverified:
                # kept: the pixel body cannot see drops, and the F3 probe had no time to confirm this floor (a hole on the
                # path is walked into without it: tests/motor/test_gait_holes.py); confirmed 1-3 block steps down are
                # walked upright (_step_down_ahead below)
                reason = "sneak:floor_unverified"
            elif tol < cfg.fine_approach_tol and dist < cfg.fine_approach_blocks:
                reason = "sneak:final_approach"
            else:
                reason = None
            if reason is None and sneak is None and hz.lava_unverified and pitch is None and hz.lava_unverified_dist is not None:
                # the Overworld: no sneak for lava nobody saw (gate.edge.sneak_near_edge: sneak within the margin of real
                # lava or a real drop deeper than the voluntary-drop limit; safety cuts 2026-10-09: 1954 cycles of
                # "sneak:lava_unverified" in 24 S1 attempts, the pixel coverage verifying 2-5 % of the frame). The camera
                # looks toward the unverified columns instead; lava seen there stops the walk (lava_ahead) or sneaks it
                lava_pitch = max(cfg.walk_path_survey_pitch_deg, math.degrees(math.atan2(mc.facts.eye_height_for(mc.sneak_held), hz.lava_unverified_dist + 0.5)))
                want_pitch = min(want_pitch, lava_pitch)
                track_pitch = None
                trace.lava_looks += 1
            if sneak is None and reason in UNVERIFIED_SNEAK_REASONS + (None,) and _step_down_ahead(mc, pos, heading, now, drop_limit, deep_limit):
                # sneaking keeps the player on the edge of a confirmed step down (sim gait course
                # 2026-10-06: a sneak latched for an unverified lava column left the walk stuck on a
                # plateau edge until motor.blocked): step down unsneaked, the floor below is confirmed
                reason = None
                latch.force_off()
            if mc.minimal and sneak is None and reason is not None and reason != "sneak:final_approach":
                # MotorConfig.safety minimal: no forced crouch (gate.edge.sneak_near_edge); reported once per reason
                if reason not in edge_warned:
                    edge_warned.add(reason)
                    mc.soft_refusal("gate.edge.sneak_near_edge", f"{reason} not forced; walking upright")
                reason = None
                latch.force_off()
            sneaking = bool(sneak) if sneak is not None else latch.update(reason, now)
            trace.count(("sneak:latched" if reason is None else reason) if sneaking else "walk")
            speed = v_sneak if sneaking else v_walk
            # arrival by coasting: released now, the glide (plus the input latency) ends near the target
            if moving and dist <= v_now * lat + glide(v_now) + cfg.walk_coast_margin:
                await stop(counted=False, keep_sneak=False)
                s = await mc.settle(8)
                pos = _after_step(mc, s, pos, start, start_health, trace, fall_limit=deep_limit)
                t_prev = _tick(s, clock)
                continue
            if not moving and dist <= walk_distance(cfg.walk_poll_ticks + 2, speed) + glide(speed):
                # close and at rest: one sized tap (hold, release, glide), then look again
                n = max(1, ticks_to_cover(max(0.0, dist - 0.5 * tol), speed))
                if abs(dyaw) > 2.0 or abs(want_pitch - f.pitch) > (1.0 if track_fine and track_pitch is not None else 5.0):
                    await mc.look(dyaw, want_pitch - f.pitch, LookMode.REL)
                if sneaking and not (held is not None and held.sneak):
                    trace.sneak_toggles += 1
                await mc.move(KeyState(forward=True, sneak=sneaking), n)  # releases every key at the end
                held = None
                if sneak is None:
                    latch.force_off()
                trace.cycles += 1
                s = await mc.settle(8)
                pos = _after_step(mc, s, pos, start, start_health, trace, fall_limit=deep_limit)
                t_prev = _tick(s, clock)
                if horizontal_distance(pos, goal) >= dist - 1e-3:
                    stall += 1
                    trace.stalls += 1
                    if stall >= cfg.walk_stall_steps:
                        raise fail("motor.blocked", f"no progress at {pos.x:.1f},{pos.y:.1f},{pos.z:.1f}", evidence=keep([s.f3_evidence("stuck")]), partial=horizontal_distance(start, pos) > 0.5, data=done(False, "motor.blocked"))
                continue
            # jump only onto a confirmed 1-high step, on the ground, not right after a jump
            on_ground = prev_y is not None and abs(pos.y - prev_y) < 1e-3
            jump = False
            if jump_from is not None and now - last_jump >= cfg.walk_jump_cooldown_ticks + 4:
                # the last jump is over: did it lift the feet onto the step? if not, never that block again
                if pos.y < jump_from[0] + 0.5 and jump_from[1] is not None:
                    failed_steps(mc).add(jump_from[1])
                    trace.failed_jumps += 1
                jump_from = None
            # never a new jump before the last one was judged (live W1 2026-10-06: the next jump came
            # inside the judging window, so failed steps were never recorded: 5 jumps per walk, 13
            # walks in a row at the same 2-high obstacle)
            if allow_jump and not swim and on_ground and jump_from is None and now - last_jump >= cfg.walk_jump_cooldown_ticks and step_ahead(mc, s, pos, heading, max_dist=cfg.walk_step_jump_dist):
                jump = True
                last_jump = now
                trace.jumps += 1
                trace.step_jumps += 1
                tb = s.f3.targeted_block if s.f3 is not None else None
                jump_from = (pos.y, None if tb is None else (tb.x, tb.y, tb.z))
            if swim:
                trace.swim_ticks += int(round(cycle_ticks))
            keys = KeyState(forward=True, sneak=sneaking, jump=jump or swim)
            if abs(dyaw) > cfg.walk_steer_tol_deg or abs(want_pitch - f.pitch) > (1.0 if track_fine and track_pitch is not None else 5.0):
                await mc.look(dyaw, want_pitch - f.pitch, LookMode.REL)  # steer while the keys stay held
                trace.steer_looks += 1
            if keys != held:
                if held is None or not held.forward:
                    win_pos, win_tick, win_v0 = pos, now, 0.0
                await apply(keys)
            trace.cycles += 1
            if sneaking:
                trace.sneak_ticks += int(round(cycle_ticks))
            s, t_prev, cycle_ticks, v_est = await _advance(mc, s, clock, t_prev, cycle_ticks, poll=cfg.walk_poll_ticks, held=True)
            prev_y = pos.y
            new = _after_step(mc, s, pos, start, start_health, trace, fall_limit=deep_limit)
            # stall: judged over a window of continuously held keys against the acceleration model
            t_now = _tick(s, clock)
            if t_now - win_tick >= cfg.walk_stall_window_ticks:
                exp = expected_progress(t_now - win_tick, speed, win_v0, latency_ticks=lat)
                got = horizontal_distance(win_pos, new)
                d_new = horizontal_distance(new, goal)
                if got < cfg.walk_stall_frac * exp or d_new > best + 0.5:
                    stall += 1
                    trace.stalls += 1
                    if not (allow_jump and step_ahead(mc, s, new, heading, max_dist=cfg.walk_step_jump_dist)):
                        force_glance = True  # look at what blocks the way before deciding; never a blind jump
                        if sneaking and sneak is None and latch.reason in UNVERIFIED_SNEAK_REASONS + (None,):
                            # the sneak itself may hold the player on an edge whose floor nobody saw:
                            # look straight down at the column ahead (a step down releases the sneak)
                            edge_probe = True
                    if stall >= cfg.walk_stall_steps and mc.minimal and allow_jump and not blind_jumped:
                        # minimal safety: one jump forward before giving up (live S2 055517: in a one-deep pool no step
                        # is confirmed, the probe reads water, and every walk out of it failed motor.blocked)
                        blind_jumped = True
                        stall = 0
                        trace.step_jumps += 1
                        await apply(KeyState(forward=True, jump=True))
                        await mc.wait(cfg.climb_max_ticks // 2)
                        last_jump = _tick(s, clock)
                        s = await mc.snap(F3, HAZARDS)
                        new = s.position or new
                        win_pos, win_tick, win_v0 = new, _tick(s, clock), 0.0
                        pos = new
                        continue
                    if stall >= cfg.walk_stall_steps:
                        await stop()
                        raise fail("motor.blocked", f"no progress at {new.x:.1f},{new.y:.1f},{new.z:.1f}", evidence=keep([s.f3_evidence("stuck")]), partial=horizontal_distance(start, new) > 0.5, data=done(False, "motor.blocked"))
                else:
                    stall = 0
                win_pos, win_tick, win_v0 = new, t_now, v_est
            best = min(best, horizontal_distance(new, goal))
            pos = new
        await stop()
        raise fail("motor.no_progress", f"{horizontal_distance(pos, goal):.2f} blocks short", evidence=keep([s.f3_evidence("walk ended")]), partial=horizontal_distance(start, pos) > 0.5, data=done(False, "motor.no_progress"))
    except MotorAbort as exc:
        if not reported:  # a stop raised outside the walk loop's own checks (fell, damage, F3 unreadable, cancel)
            done(False, exc.result.reason)
        raise
    except BaseException:
        if not reported:  # the task was cancelled (the attempt ended: the exit gate passed mid-walk)
            done(False, "core.cancelled")
        raise
    finally:
        if held is not None:
            with contextlib.suppress(Exception):
                await mc.release()


def _publish_gait(mc: MotorContext, ok: bool, reason: str, target: tuple[float, float], start: Vec3, end: Vec3, metrics: dict[str, Any]) -> None:
    """One GaitReport per walk on the run's event bus (never raises: the walk's result stands).
    ``reason`` is the MotorResult's (always registered); a failure without one is reported as
    ``core.evidence_missing`` rather than an unregistered ``motor.unknown``."""
    bus = getattr(mc.ctx, "bus", None)
    if bus is None:
        return
    try:
        from rsg.core.events import GaitReport

        bus.publish(GaitReport(stamp=getattr(mc.last, "stamp", None), ok=ok, reason=reason or ("core.ok" if ok else "core.evidence_missing"), target=target, start=(start.x, start.y, start.z), end=(end.x, end.y, end.z), metrics=metrics))
    except Exception:  # noqa: BLE001 - reporting only
        pass


def _tick(s: Snapshot, clock: Any) -> float:
    t = s.tick
    if t is not None:
        return float(t)
    try:
        return float(clock.igt_ticks())
    except Exception:  # noqa: BLE001 - a clock without ticks: count captures instead
        return 0.0


def _lookahead(cfg: Any, v_walk: float, lat: float, cycle_ticks: float) -> float:
    """How far ahead the floor and the lava corridor must be verified before an unsneaked cycle:
    the distance one perception cycle plus the input latency carries the player, the glide after
    a release, and a margin."""
    return v_walk * (max(1.0, cycle_ticks) + lat) + glide(v_walk) + 0.3


FAST_READ_RETRIES = 2
"""Full re-reads after a fast motor frame whose F3 position line was unreadable, before a walk fails."""

UNVERIFIED_SNEAK_REASONS: tuple[str | None, ...] = ("sneak:lava_unverified", "sneak:floor_unverified", "sneak:hazards_unknown")
"""Sneak reasons that are about what has not been seen (not a confirmed edge, lava or a caller's wish)."""


def _edges_near(mc: MotorContext, pos: Vec3, now: float, deep_limit: int) -> bool:
    """Confirmed drops within the edge margin, other than landings this walk may drop onto."""
    mem = memory(mc)
    level = math.floor(pos.y + 1e-3)
    ttl = mc.config.hazard_memory_ticks
    return any(not mem.deep_floor_ok(c, level, deep_limit, now, ttl) for c in mem.drop_near(pos, mc.risk.edge_sneak_margin_blocks, now, ttl))


def _step_down_ahead(mc: MotorContext, pos: Vec3, heading: float, now: float, drop_limit: int, deep_limit: int | None = None) -> bool:
    """The column right ahead holds F3-confirmed floor one to ``drop_limit`` blocks below the feet
    level's floor (a step down, not a drop), or a fluid-free landing down to ``deep_limit``. A step
    down of ``FALL_CARRY_MIN_DEPTH`` or more also needs its landing confirmed where the fall carries
    the player (:func:`~rsg.motor.hazards.path_support`), else the sneak stays on at the edge."""
    mem = memory(mc)
    y = math.radians(heading)
    level = math.floor(pos.y + 1e-3)
    ttl = mc.config.hazard_memory_ticks

    def landing_ok(floor_y: int) -> bool:
        if level - 1 - floor_y < FALL_CARRY_MIN_DEPTH:
            return True
        return path_support(mc, pos, heading, 0.8, now, drop_limit=drop_limit, deep_limit=deep_limit).blocker is None

    for d in (0.0, 0.25, 0.5, 0.8):
        col = (math.floor(pos.x - math.sin(y) * d), math.floor(pos.z + math.cos(y) * d))
        if deep_limit is not None and deep_limit > drop_limit and mem.deep_floor_ok(col, level, deep_limit, now, ttl):
            return landing_ok(mem.deep_clear[col][0])
        e = mem.floor.get(col)
        fresh = e is not None and mem._fresh(e[1], now, ttl)
        if fresh and level - 1 - drop_limit <= e[0] <= level - 2:
            return landing_ok(e[0])
        if not (fresh and e[0] == level - 1):
            # an unconfirmed (or deeper) column comes first, the one under the centre included: the
            # step down lies beyond it. Live T1 2026-10-06 trial 07 / sim: the centre already over a
            # 1x1 cave opening on the line (the hitbox on its rim), its far wall read as a step down
            # 0.8 blocks ahead; the sneak was released and the player fell 7 blocks
            return False
    return False


def _probe_pitch(mc: MotorContext, pos: Vec3, column: tuple[int, int] | None, heading: float, lead: float, base: float, *, cap: float = 89.0, drop: int = 0) -> float:
    """The pitch at which the F3 probe (the crosshair ray) meets the floor top at the middle of
    ``column`` (the first unconfirmed floor column), seen from where the eye will be once the look
    lands (``lead`` blocks further along ``heading``: the motion during the input latency and the
    cycle). Never shallower than ``base``, never steeper than ``walk_probe_max_pitch_deg``.
    ``drop``: the column lies past a deep step down's edge, its floor expected that many blocks
    below the feet level's (:class:`~rsg.motor.hazards.PathSupport`); it is aimed that deep, as
    steep as ``walk_edge_probe_pitch_deg`` (a landing below a ledge is only seen from its rim)."""
    eh = mc.facts.eye_height_for(mc.sneak_held) + max(0, int(drop))
    if column is None:
        return base
    y = math.radians(heading)
    ex, ez = pos.x - math.sin(y) * lead, pos.z + math.cos(y) * lead
    gd = max(0.45, math.hypot(column[0] + 0.5 - ex, column[1] + 0.5 - ez) - 0.15)
    steepest = mc.config.walk_edge_probe_pitch_deg if drop > 0 else min(cap, mc.config.walk_probe_max_pitch_deg)
    return max(base, min(steepest, math.degrees(math.atan2(eh, gd))))


def _swimming(mc: MotorContext, s: Snapshot) -> bool:
    hud = s.hud
    swim = bool(hud.underwater) if hud is not None and hud.underwater is not None else False
    if hud is not None and hud.air is not None and hud.air < mc.facts.max_air_bubbles:
        swim = True  # bubbles below full: the head is in water even when the overlay flag is unread (live S1 2026-10-06)
    return swim


async def _capture_motor(mc: MotorContext) -> Snapshot:
    """A fast motor capture (F3 + hazards), re-read on the full path when its position is unreadable."""
    s2 = await mc.snap_motor(F3, HAZARDS)
    for _ in range(FAST_READ_RETRIES):
        if s2.position is not None:
            break
        # one fast frame without a readable position line is not a lost overlay (live W1 2026-10-06:
        # 10 of 70 walks ended motor.f3_unreadable on a single fast read while the full reads around
        # it read the position): read again (the full path) before giving up
        s2 = await mc.snap(F3, HAZARDS)
    return s2


async def _advance(mc: MotorContext, s: Snapshot, clock: Any, t_prev: float, cycle_ticks: float, *, poll: int, held: bool) -> tuple[Snapshot, float, float, float]:
    """Let at least ``poll`` ticks pass since the last capture (a slow capture already used them),
    then capture. Returns (snapshot, its tick, the cycle-length EMA, the measured speed)."""
    if poll > 0:
        try:
            elapsed = float(clock.igt_ticks()) - t_prev
        except Exception:  # noqa: BLE001
            elapsed = 0.0
        if elapsed < poll:
            await mc.wait(max(1, int(math.ceil(poll - elapsed))))
    prev_pos = s.position
    s2 = await _capture_motor(mc)
    t = _tick(s2, clock)
    if poll > 0 and t - t_prev < 0.5:
        # no tick since the previous capture: the snapshot's tick lags the live clock (perception
        # lag: the elapsed time above was measured across two clocks and never waited), so nothing
        # moved. Wait the poll on the live clock and read again: a walk loop never spins without
        # game time passing (threat sweep, lag 2-6 ticks: 3000 cycles in 3 ticks, motor.no_progress
        # on every 1-block walk; DEBT P0-2 b, 2026-10-07)
        await mc.wait(poll)
        s2 = await _capture_motor(mc)
        t = _tick(s2, clock)
    dt = max(1e-6, t - t_prev)
    cyc = 0.7 * cycle_ticks + 0.3 * dt if dt >= 0.5 else cycle_ticks
    v = horizontal_distance(prev_pos, s2.position) / dt if (held and prev_pos is not None and s2.position is not None and dt >= 0.5) else 0.0
    return s2, t, cyc, v


def _after_step(mc: MotorContext, s: Snapshot, pos: Vec3, start: Vec3, start_health: float | None, trace: GaitTrace, *, fall_limit: int | None = None) -> Vec3:
    """Safety checks on a fresh snapshot (position, death, damage, a fall deeper than the walk's
    drop limit); returns the new position."""
    new = s.position
    if new is None:
        raise fail("motor.f3_unreadable", "position unknown while walking")
    if s.dead:
        raise fail("core.death", "died while walking")
    if not mc.no_safety and start_health is not None and s.health is not None and start_health - s.health >= mc.risk.alarm_health_drop_hp:
        raise fail("motor.took_damage", f"health {start_health:g} -> {s.health:g}", evidence=keep([s.hud_evidence("health dropped")]), partial=True)
    if not mc.no_safety and pos.y - new.y > max(mc.risk.max_voluntary_drop_blocks, fall_limit or 0) + 0.5:
        raise fail("motor.fell", f"dropped {pos.y - new.y:.1f} blocks", evidence=keep([s.f3_evidence("fell")]), partial=True)
    trace.blocks += horizontal_distance(pos, new)
    return new


async def center(mc: MotorContext, cell: BlockPos | None = None, tol: float | None = None) -> MotorResult:
    """Shuffle (sneaking) to the centre of ``cell`` (default: the current feet cell). Inside the dig
    primitives under the TRAINING tick freeze a few sneaked nudges with frozen reads do it
    (:func:`_nudge_to_centre`); otherwise, or when they do not get there, the walk (its gait reads with
    the world going: :meth:`MotorContext.running_reads`)."""
    s = await mc.read(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    c = cell or feet_block(pos)
    t = tol if tol is not None else mc.config.center_tol
    goal = cell_feet_center(c)
    if horizontal_distance(pos, goal) <= t:
        return MotorResult.success([s.f3_evidence(f"centred in {c.x},{c.y},{c.z}")], data={"cell": (c.x, c.y, c.z)})
    if mc.tick_freeze and mc.in_freeze_scope and feet_block(pos) == c:
        done = await _nudge_to_centre(mc, s, c, goal, t)
        if done is not None:
            return done
    # centring stays within the current cell: the End ring rule concerns moves between cells
    return await walk_to(mc, goal, t, sneak=True, allow_jump=False, allow_outside_ring=True)


CENTRE_NUDGES = 4
"""Sneaked nudges :func:`_nudge_to_centre` tries before handing the centring to the walk."""


async def _nudge_to_centre(mc: MotorContext, s: Snapshot, cell: BlockPos, goal: Vec3, tol: float) -> MotorResult | None:
    """Centre the feet in ``cell`` (already in it) by sneaked nudges sized for the gap: face the centre
    (a frozen turn), sneak forward ``gap / sneak speed`` ticks, let the glide end (frozen reads), and
    again. Sneaking never steps off an edge, and the feet never leave their own cell (a nudge that ends
    outside it hands over to the walk). Live 2026-10-09: the centring walk cost ~20 ticks of game time
    per staircase step (``gait_report``) for 0.06-0.28 blocks. None: not centred (the caller walks)."""
    v = max(1e-3, mc.facts.speed_bps("sneak") / 20.0)
    for _ in range(CENTRE_NUDGES):
        pos = s.position
        if pos is None or feet_block(pos) != cell:
            return None
        d = horizontal_distance(pos, goal)
        if d <= tol:
            return MotorResult.success([s.f3_evidence(f"centred in {cell.x},{cell.y},{cell.z} (nudged)")], data={"cell": (cell.x, cell.y, cell.z), "nudged": True})
        if s.facing is None:
            return None
        # never turn to centre: split the gap into the facing's forward and right axes and press those keys (a centre
        # behind the player used to cost a 180-degree turn and the turn back; with a stale read the nudges flip-flopped:
        # live 2026-10-09 attempt 115245, the staircase faced east, west, east ... for minutes)
        th = math.radians(s.facing.yaw)
        dx, dz = goal.x - pos.x, goal.z - pos.z
        fwd = -math.sin(th) * dx + math.cos(th) * dz
        rgt = -math.cos(th) * dx - math.sin(th) * dz
        half = tol / 2.0
        keys = KeyState(forward=fwd > half, back=fwd < -half, right=rgt > half, left=rgt < -half, sneak=True)
        if not (keys.forward or keys.back or keys.left or keys.right):
            return MotorResult.success([s.f3_evidence(f"centred in {cell.x},{cell.y},{cell.z} (nudged)")], data={"cell": (cell.x, cell.y, cell.z), "nudged": True})
        await mc.move(keys, max(1, min(6, int(round(max(abs(fwd), abs(rgt)) / v)))))
        s = await mc.settle(4)
    pos = s.position
    if pos is not None and feet_block(pos) == cell and horizontal_distance(pos, goal) <= tol:
        return MotorResult.success([s.f3_evidence(f"centred in {cell.x},{cell.y},{cell.z} (nudged)")], data={"cell": (cell.x, cell.y, cell.z), "nudged": True})
    return None


# --- digging helpers ----------------------------------------------------------------------------------------------------


async def ensure_clear(mc: MotorContext, cell: BlockPos, *, tool: str | None = None, evidence: list | None = None, stop_on_water: bool = False, broken: list[int] | None = None,
                       refuse: tuple[str, ...] = ()) -> None:
    """Make ``cell`` passable: break it if solid, refuse lava, stop on exposed lava (reads frozen under
    the TRAINING tick freeze: :meth:`MotorContext.frozen_reads`).

    ``stop_on_water``: water in the cell (F3 targets a fluid in it, a source or flowing), or water read
    in it once broken, stops with ``motor.water_ahead`` instead of counting as passable (a staircase
    must not dig into a flooded channel: live S1b 2026-10-07, the descent got trapped in flowing water).
    ``broken`` (a one-element counter) is raised by one when the cell was broken, also when a hazard check after the
    break then stops the caller (the block is gone either way). ``refuse``: block id parts that stop the caller with
    ``motor.fortress_ahead`` instead of being broken (a tunnel never cuts a fortress wall)."""
    async with mc.frozen_reads():
        await _ensure_clear(mc, cell, tool=tool, evidence=evidence, stop_on_water=stop_on_water, broken=broken, refuse=refuse)


async def _ensure_clear(mc: MotorContext, cell: BlockPos, *, tool: str | None, evidence: list | None, stop_on_water: bool, broken: list[int] | None,
                        refuse: tuple[str, ...] = ()) -> None:
    probe = await probe_cell(mc, cell)
    if probe.state is CellState.UNKNOWN:
        raise fail("motor.f3_unreadable", f"cannot probe {cell}")
    if probe.state is CellState.FLUID:
        if probe.block_id is not None and "lava" in probe.block_id:
            mc.hard_stop("motor.lava_ahead", f"lava in {cell}", data={"lava": [(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)]})
        if stop_on_water and probe.block_id is not None and "water" in probe.block_id:
            raise fail("motor.water_ahead", f"{probe.block_id} in {cell}", data={"water": [(cell.x, cell.y, cell.z)]})
        return
    if probe.state is CellState.EMPTY:
        return
    if probe.state is CellState.OCCLUDED:
        raise fail("motor.target_occluded", f"{probe.occluder} hides {cell}")
    if refuse and probe.block_id is not None and any(part in probe.block_id for part in refuse):
        raise fail("motor.fortress_ahead", f"{probe.block_id.removeprefix('minecraft:')} at {cell.x},{cell.y},{cell.z}: a nether fortress wall. Breaking it "
                   "opens a corridor beside you (wither skeletons and blazes there kill fast). Go UNDER the fortress: stairs down 4-6 a few "
                   "blocks away from the wall, tunnel under it, and come up into a room through its floor",
                   data={"block": probe.block_id, "cell": (cell.x, cell.y, cell.z)})
    r = await break_target(mc, cell, tool=tool, stepping=False)
    if not r.ok:
        raise MotorAbort(r)
    if broken is not None:
        broken[0] += 1
    if evidence is not None:
        evidence.extend(r.evidence)
    exposed = r.data.get("lava_exposed")
    if exposed:
        mc.hard_stop("motor.lava_exposed", f"breaking {cell} exposed lava", evidence=r.evidence, data={"lava": r.data.get("lava")})
    if exposed is None:
        # standard: stop. minimal: a warning (lava seen or located near the opened cell stopped above: lava_exposed)
        mc.soft_refusal("motor.hazards_unreadable", f"broke {cell} but the hazard channel is unknown: exposed lava cannot be ruled out", evidence=r.evidence)
    fluid = r.data.get("fluid")
    if stop_on_water and fluid and "water" in str(fluid):
        raise fail("motor.water_ahead", f"breaking {cell} let {fluid} in", evidence=r.evidence, data={"water": [(cell.x, cell.y, cell.z)]})


async def _solid(mc: MotorContext, cell: BlockPos, *, top: bool = True) -> CellState:
    """Probe ``cell`` through its top face centre (what the feet would stand on)."""
    return (await _floor_probe(mc, cell, top=top)).state


async def _floor_probe(mc: MotorContext, cell: BlockPos, *, top: bool = True) -> CellProbe:
    """:func:`_solid` keeping the probe (its snapshot's F3 targeted fluid shows water the ray crossed)."""
    point = Vec3(cell.x + 0.5, cell.y + 0.98, cell.z + 0.5) if top else None
    p = await probe_cell(mc, cell, point)
    if p.state is CellState.FLUID and p.block_id and "lava" in p.block_id:
        mc.hard_stop("motor.lava_ahead", f"lava in {cell}")
    return p


async def _feet(mc: MotorContext) -> tuple[Snapshot, Vec3, BlockPos]:
    s = await mc.read(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    return s, pos, feet_block(pos)


async def _standing_cell(mc: MotorContext, pos: Vec3) -> BlockPos:
    """The cell the player stands in: the feet cell, or, when the hitbox reaches into a neighbour and the feet cell has no
    floor, the overlapped neighbour that does (a crouch at an edge keeps the player up on the next block). Centring in
    the floorless feet cell walks the player off the edge: live 2026-10-24 EC2 i1, crouched at x -120.2 on the rim of a
    thin brick pillar over the Nether's lava sea; stairs north centred it in cell x -121 (air), it fell 23 blocks into
    the lava and burned with its kit. No floor in any overlapped cell: motor.no_support, nothing moved."""
    here = feet_block(pos)
    hw = mc.facts.player_width / 2.0 - 1e-3
    cells = sorted({BlockPos(math.floor(x), here.y, math.floor(z)) for x in (pos.x - hw, pos.x + hw) for z in (pos.z - hw, pos.z + hw)},
                   key=lambda c: (c != here, (c.x + 0.5 - pos.x) ** 2 + (c.z + 0.5 - pos.z) ** 2))
    if len(cells) == 1:
        return here
    for c in cells:
        if await _solid(mc, c.offset(0, -1, 0)) is CellState.SOLID:
            return c
    raise fail("motor.no_support", f"no floor under {here} nor the cells the feet overlap: you stand at an edge")


STEP_OVERSHOOT_BLOCKS = 0.85
"""A step that ends this close to the cell's centre (on its level), with the feet already in the next cell, is nudged back:
the edge is 0.5 from the centre, so up to ~0.35 past it."""
STEP_NUDGES = 3


async def _step_into(mc: MotorContext, cell: BlockPos, *, jump: bool = False, sneak: bool = True) -> Snapshot:
    """Move the feet into ``cell`` (same level, one down, or one up with ``jump``) and verify by F3."""
    s, pos, here = await _feet(mc)
    goal = cell_feet_center(cell)
    yaw = yaw_to(pos, goal) if horizontal_distance(pos, goal) > 1e-3 else (s.facing.yaw if s.facing else 0.0)
    s = await _face_heading(mc, s, yaw, mc.config.walk_pitch_deg)
    if jump:
        await mc.move(KeyState(forward=True, jump=True), mc.config.climb_max_ticks // 2)
        await mc.move(KeyState(forward=True), 3)
    else:
        for _ in range(12):
            s, pos, here = await _feet(mc)
            if here == cell and horizontal_distance(pos, goal) < 0.35:
                break
            d = horizontal_distance(pos, goal)
            yaw = yaw_to(pos, goal) if d > 1e-3 else yaw
            s = await _face_heading(mc, s, yaw, mc.config.walk_pitch_deg)
            speed = mc.facts.speed_bps("sneak" if sneak else "walk") / 20.0
            await mc.move(KeyState(forward=True, sneak=sneak), max(1, min(6, int(d / speed) or 1)))
    s = await mc.settle(8)
    pos = s.position
    for _ in range(STEP_NUDGES):
        if pos is None or feet_block(pos) == cell or feet_block(pos).y != cell.y or horizontal_distance(pos, goal) > STEP_OVERSHOOT_BLOCKS:
            break
        # the walk's momentum carried the feet just past the cell's edge while settling: a crouched nudge back (live
        # 2026-10-27, both EC2 instances: ~1 stairs call in 3 failed with the feet 0.1-0.3 into the next cell, some after
        # reaching the height asked for, and the pilots took the action for broken)
        s = await _face_heading(mc, s, yaw_to(pos, goal), mc.config.walk_pitch_deg)
        await mc.move(KeyState(forward=True, sneak=True), 2)
        s = await mc.settle(4)
        pos = s.position
    if pos is None or feet_block(pos) != cell:
        raise fail("motor.no_progress", f"feet in {feet_block(pos) if pos else None}, wanted {cell}")
    return s


async def climb_into(mc: MotorContext, cell: BlockPos) -> Snapshot:
    """Jump forward into ``cell`` one block up (out of a one-deep hole or pool), verified by F3: the walk only jumps
    a step the F3 probe confirmed, which it cannot do from inside a pool (``motor.no_progress`` when the feet did not
    get there)."""
    return await _step_into(mc, cell, jump=True)


STEP_RECLEAR_TRIES = 2
"""Times a step that left the feet in their cell clears its cells again and steps once more."""


async def _step_reclearing(mc: MotorContext, cell: BlockPos, clear: list[BlockPos], *, jump: bool = False, sneak: bool = True,
                           tries: int = STEP_RECLEAR_TRIES, **clear_kw: Any) -> Snapshot:
    """:func:`_step_into` ``cell``; a step that made no progress clears ``clear`` again (:func:`ensure_clear`) and steps
    once more, up to ``tries`` times. A block read as broken can stand again a few ticks later: with the integrated
    server ticking slower than the client (F3 '9 tx'), the server has not counted enough ticks of the attack, keeps the
    block and sends it back (live 2026-10-27, both EC2 instances: stairs down stopped one cell short again and again,
    and the pilots then mined the head and feet blocks of that step by hand). A fallen block or a stale read shows the
    same way. Feet that left their cell are not stepped again."""
    _s, _p, start = await _feet(mc)
    for k in range(tries + 1):
        try:
            return await _step_into(mc, cell, jump=jump, sneak=sneak)
        except MotorAbort as abort:
            if abort.result.reason != "motor.no_progress" or k == tries:
                raise
            _s, _p, now = await _feet(mc)
            if now != start:
                raise
        for c in clear:
            await ensure_clear(mc, c, **clear_kw)
    raise AssertionError("unreachable")


# --- staircases ------------------------------------------------------------------------------------------------------------


async def staircase_down(mc: MotorContext, target_y: int, heading: Heading | str | float | None = None, *, tool: str | None = None, max_steps: int = 64, allow_outside_ring: bool = False) -> MotorResult:
    """Descend to feet level ``target_y`` by a 1-wide diagonal staircase (never straight down).

    Each step clears the front column (head, feet, one below), checks the block two below
    the front (the next floor) is solid, and steps down. Stops with ``motor.opening_found``
    when the next floor is air (a cave or structure), ``motor.lava_exposed`` / ``lava_ahead``
    on lava, ``motor.water_ahead`` on water in the front column (still or flowing, or let in by a break), ``motor.hazards_unreadable`` when a break's lava check could not be made, and
    ``motor.unbreakable`` at bedrock. In the Nether the target stays above the lava-sea
    clearance (``motor.below_lava_sea``); in the End no step leaves the pillar ring outward.

    Under the TRAINING tick freeze every read with no key held is taken frozen and turns are made
    frozen (:meth:`MotorContext.frozen_reads`): game time goes to breaking, stepping down and the
    centring walk only (live 2026-10-09: ~8 s of game time per step, ~75 % of it reads with the world going).
    """
    async with mc.frozen_reads():
        return await _staircase_down(mc, target_y, heading, tool=tool, max_steps=max_steps, allow_outside_ring=allow_outside_ring)


async def _staircase_down(mc: MotorContext, target_y: int, heading: Heading | str | float | None, *, tool: str | None, max_steps: int, allow_outside_ring: bool) -> MotorResult:
    s, pos, here = await _feet(mc)
    here = await _standing_cell(mc, pos)
    h = Heading.parse(heading if heading is not None else (s.facing.yaw if s.facing else 0.0))
    if target_y < here.y:
        refuse_below_lava_sea(mc, s, target_y)
    start_y = here.y
    evidence: list = []
    steps = 0
    broken = [0]  # blocks broken clearing the front columns (the result's data: "broken")
    try:
        while here.y > target_y and steps < max_steps:
            mc.check_cancel()
            r = await center(mc, here)
            if not r.ok:
                raise MotorAbort(r)
            front = h.step(here)
            refuse_outside_ring(mc, s, (here.x + 0.5, here.z + 0.5), (front.x + 0.5, front.z + 0.5), allow=allow_outside_ring)
            column = [front.offset(0, dy, 0) for dy in (1, 0, -1)]
            for cell in column:
                await ensure_clear(mc, cell, tool=tool, evidence=evidence, stop_on_water=True, broken=broken)
            floor = await _floor_probe(mc, front.offset(0, -2, 0))
            tf = floor.snapshot.targeted_fluid if floor.snapshot is not None else None
            if tf is not None and "water" in tf[1] and tf[0] in {front.offset(0, dy, 0) for dy in (1, 0, -1, -2)}:
                # the look at the next floor crosses the cleared column: water let in by the breaks
                # (it flows in a few ticks after a cell is opened) shows here at no extra look
                raise fail("motor.water_ahead", f"{tf[1]} in {tf[0]} (flowed into the cleared column)", data={"water": [(tf[0].x, tf[0].y, tf[0].z)]})
            floor_state = floor.state
            if floor_state is CellState.EMPTY:
                raise fail("motor.opening_found", f"air below {front.offset(0, -1, 0)}", data={"opening": (front.x, front.y - 2, front.z)})
            if floor_state is not CellState.SOLID:
                raise fail("motor.no_support", f"next floor {front.offset(0, -2, 0)} is {floor_state.value}")
            s = await _step_reclearing(mc, front.offset(0, -1, 0), column, sneak=False, tool=tool, evidence=evidence, stop_on_water=True, broken=broken)
            here = feet_block(s.position)  # type: ignore[arg-type]
            evidence.append(s.f3_evidence(f"stepped down to y {here.y}"))
            steps += 1
    except MotorAbort as abort:
        res = abort.result
        return res.model_copy(update={"evidence": tuple(keep(evidence)) + res.evidence, "partial": steps > 0 or res.partial, "data": {**res.data, "steps": steps, "feet_y": here.y, "broken": broken[0]}})
    if here.y > target_y:
        return MotorResult.failure("motor.target_reached_partial", f"stopped at y {here.y}", evidence=keep(evidence), partial=steps > 0, data={"steps": steps, "feet_y": here.y, "broken": broken[0]})
    return MotorResult.success(keep(evidence), detail=f"descended {start_y - here.y} blocks", data={"steps": steps, "feet_y": here.y, "broken": broken[0]})


async def staircase_up(mc: MotorContext, target_y: int, heading: Heading | str | float | None = None, *, tool: str | None = None, max_steps: int = 64, allow_outside_ring: bool = False) -> MotorResult:
    """Climb to feet level ``target_y`` by a 1-wide staircase without breaking overhead.

    The jump from a cell needs the cell above the head clear; the primitive never breaks it
    while standing under it. It clears it one step early instead (the front column's third
    block above the feet), and when the starting cell is roofed it first tunnels one cell
    forward on the level so the climb starts from a cleared cell.

    ``max_steps`` bounds both the climbing steps and the level moves (a long flat run ends
    with ``motor.target_reached_partial``). The step cell must probe SOLID (step up) or EMPTY
    (walk on); an unreadable probe fails closed (``motor.f3_unreadable``), an occluded one is
    ``motor.target_occluded``, lava is ``motor.lava_ahead`` and any other fluid (water) is
    ``motor.no_support``: the primitive never jumps blind. Reads are frozen under the TRAINING tick
    freeze (:meth:`MotorContext.frozen_reads`).
    """
    async with mc.frozen_reads():
        return await _staircase_up(mc, target_y, heading, tool=tool, max_steps=max_steps, allow_outside_ring=allow_outside_ring)


async def _staircase_up(mc: MotorContext, target_y: int, heading: Heading | str | float | None, *, tool: str | None, max_steps: int, allow_outside_ring: bool) -> MotorResult:
    s, pos, here = await _feet(mc)
    here = await _standing_cell(mc, pos)
    h = Heading.parse(heading if heading is not None else (s.facing.yaw if s.facing else 0.0))
    evidence: list = []
    steps = 0
    level_moves = 0
    try:
        r = await center(mc, here)
        if not r.ok:
            raise MotorAbort(r)
        overhead = here.offset(0, 2, 0)
        roof = await probe_cell(mc, overhead, Vec3(overhead.x + 0.5, overhead.y + 0.02, overhead.z + 0.5))
        if roof.state is CellState.UNKNOWN:
            raise fail("motor.f3_unreadable", f"cannot probe {overhead}")
        if roof.state is CellState.SOLID:
            front = h.step(here)
            refuse_outside_ring(mc, s, (here.x + 0.5, here.z + 0.5), (front.x + 0.5, front.z + 0.5), allow=allow_outside_ring)
            column = [front.offset(0, dy, 0) for dy in (0, 1, 2)]
            for cell in column:
                await ensure_clear(mc, cell, tool=tool, evidence=evidence)
            if await _solid(mc, front.offset(0, -1, 0)) is not CellState.SOLID:
                raise fail("motor.no_support", f"no floor under {front}")
            s = await _step_reclearing(mc, front, column, tool=tool, evidence=evidence)
            here = front
            level_moves += 1
        while here.y < target_y and steps < max_steps and level_moves <= max_steps:
            mc.check_cancel()
            r = await center(mc, here)
            if not r.ok:
                raise MotorAbort(r)
            front = h.step(here)
            refuse_outside_ring(mc, s, (here.x + 0.5, here.z + 0.5), (front.x + 0.5, front.z + 0.5), allow=allow_outside_ring)
            probe = await probe_cell(mc, front, Vec3(front.x + 0.5, front.y + 0.98, front.z + 0.5))
            if probe.state is CellState.OCCLUDED:
                probe = await probe_cell(mc, front)  # the top face is covered: try the visible side faces
            step_state = probe.state
            if step_state is CellState.UNKNOWN:
                raise fail("motor.f3_unreadable", f"cannot probe the step {front}")
            if step_state is CellState.OCCLUDED:
                raise fail("motor.target_occluded", f"{probe.occluder} hides the step {front}")
            if step_state is CellState.FLUID:
                if probe.block_id is not None and "lava" in probe.block_id:
                    mc.hard_stop("motor.lava_ahead", f"lava in {front}", data={"lava": [(front.x + 0.5, front.y + 0.5, front.z + 0.5)]})
                raise fail("motor.no_support", f"{probe.block_id} in the step cell {front}")
            if step_state is CellState.EMPTY:
                if level_moves >= max_steps:
                    break
                if await _solid(mc, front.offset(0, -1, 0)) is not CellState.SOLID:
                    raise fail("motor.no_support", f"no step and no floor at {front}")
                column = [front.offset(0, dy, 0) for dy in (1, 2)]
                for cell in column:
                    await ensure_clear(mc, cell, tool=tool, evidence=evidence)
                s = await _step_reclearing(mc, front, column, tool=tool, evidence=evidence)
                here = front
                level_moves += 1
                continue
            # SOLID: a step up
            column = [front.offset(0, dy, 0) for dy in (1, 2, 3)]
            for cell in column:
                await ensure_clear(mc, cell, tool=tool, evidence=evidence)
            s = await _step_reclearing(mc, front.offset(0, 1, 0), column, jump=True, tool=tool, evidence=evidence)
            here = feet_block(s.position)  # type: ignore[arg-type]
            evidence.append(s.f3_evidence(f"stepped up to y {here.y}"))
            steps += 1
    except MotorAbort as abort:
        res = abort.result
        return res.model_copy(update={"evidence": tuple(keep(evidence)) + res.evidence, "partial": steps > 0 or res.partial, "data": {**res.data, "steps": steps, "level_moves": level_moves, "feet_y": here.y}})
    if here.y < target_y:
        return MotorResult.failure("motor.target_reached_partial", f"stopped at y {here.y}", evidence=keep(evidence), partial=steps > 0, data={"steps": steps, "level_moves": level_moves, "feet_y": here.y})
    return MotorResult.success(keep(evidence), detail=f"climbed to y {here.y}", data={"steps": steps, "level_moves": level_moves, "feet_y": here.y})


# --- pillar --------------------------------------------------------------------------------------------------------------------


async def pillar_up(mc: MotorContext, n: int, item: str, *, allow_in_end: bool = False) -> MotorResult:
    """Jump-place ``n`` blocks under the feet, looking straight down.

    Refused in the End unless the caller is the gate exception (``allow_in_end``: the caged
    crystal skill after water at the base is verified), because standing on a pillar while
    the dragon flies is gated. The climb is limited by the clearance above the head (the
    primitive never breaks overhead).
    """
    from .items import select

    s, pos, here = await _feet(mc)
    if end_or_unknown(s) and not allow_in_end:
        where = "the End" if s.dimension is Dimension.END else "an unknown dimension"
        raise fail("motor.refused_pillar_dragon_flying", f"pillar in {where} (gate.dragon.never_on_pillar_while_flying)")
    here = await _standing_cell(mc, pos)
    r = await center(mc, here)
    if not r.ok:
        return r
    r = await look_to(mc, Facing(s.facing.yaw if s.facing else 0.0, -90.0), stepping=False)
    if not r.ok:
        return r
    s = await mc.snap(F3)
    tb = s.targeted_block
    clearance = n if tb is None or tb.x != here.x or tb.z != here.z else max(0, tb.y - (here.y + 2))
    todo = min(n, clearance)
    if todo == 0:
        raise fail("motor.overhead_blocked", f"{tb} is directly above the head")
    sel = await select(mc, item)
    if not sel.ok:
        return sel
    r = await look_to(mc, Facing(s.facing.yaw if s.facing else 0.0, 90.0), stepping=False)
    if not r.ok:
        return r
    evidence: list = []
    placed = 0
    for _ in range(todo):
        mc.check_cancel()
        s, pos, here = await _feet(mc)
        y0 = pos.y
        below = here.offset(0, -1, 0)
        before = s.hotbar_count(item)
        ok = False
        async with mc.holding(KeyState(jump=True)):
            for _ in range(mc.config.climb_max_ticks):
                await mc.wait(1)
                s = await mc.snap(F3)
                if s.position is not None and s.position.y >= y0 + 1.0 + 1e-3:
                    ok = s.targeted_block == below or s.targeted_block == here
                    break
        if not ok:
            raise fail("motor.no_progress", "jump did not clear a block height", evidence=keep(evidence), partial=placed > 0, data={"placed": placed})
        guard_use_target(mc, s)
        await mc.ensure_running()
        await mc.body.use(1)
        s = await mc.settle(12)
        if s.position is None or feet_block(s.position).y != here.y + 1:
            raise fail("motor.place_unverified", f"feet at {s.position}, expected y {here.y + 1}", evidence=keep(evidence), partial=placed > 0, data={"placed": placed})
        after = s.hotbar_count(item)
        if s.targeted_block != here:
            raise fail("motor.place_unverified", f"no block under the feet at {here}", evidence=keep(evidence), partial=placed > 0, data={"placed": placed})
        evidence.append(s.f3_evidence(f"standing on {s.targeted_block_id} at y {here.y}", after=here.y + 1))
        if before is not None and after is not None and after == before - 1:
            evidence.append(s.hud_evidence(f"{item}: {before} -> {after}"))
        placed += 1
    res = MotorResult.success(keep(evidence), data={"placed": placed, "feet_y": here.y + 1})
    if placed < n:
        return MotorResult.failure("motor.overhead_blocked", f"climbed {placed} of {n} (ceiling)", evidence=res.evidence, partial=True, data=res.data)
    return res


# --- sneak bridge --------------------------------------------------------------------------------------------------------------


async def sneak_bridge(mc: MotorContext, heading: Heading | str | float, n: int, item: str, *, allow_over_lava: bool = False, stop_at_ground: bool = True) -> MotorResult:
    """Bridge up to ``n`` blocks along ``heading``: face backwards, sneak to the edge, place against
    the side face of the block underfoot, step back onto it. Never jumps, never sprints.

    With ``stop_at_ground`` the next cell is probed first (looking at it): a solid block at
    bridge level means the far side is reached, a solid block at feet or head level means a
    wall (an overhang to climb or tunnel through). Both end the bridge with ``data["reached"]``.

    Refused next to visible lava unless the caller builds walls (``allow_over_lava``;
    ``gate.nether.walled_crossings``), and refused when the hazard channel is unknown
    (``motor.hazards_unreadable``). Aiming does not use move-pause-check here: a pause
    releases the sneak key at the edge. Every probe aims below the eye (the camera never
    rises to the horizon while bridging toward the End island).
    """
    from .items import select

    h = Heading.parse(heading)
    s, pos, here = await _feet(mc)
    s = await mc.snap(F3, HAZARDS)
    pos = s.position or pos
    if not allow_over_lava:
        s = await _bridge_lava_check(mc, s, pos, stepping=False)
    r = await center(mc, here)
    if not r.ok:
        return r
    support = here.offset(0, -1, 0)
    sel = await select(mc, item)
    if not sel.ok:
        return sel
    evidence: list = []
    placed = 0
    back_yaw = h.opposite.yaw
    reached: str | None = None
    async with mc.holding(KeyState(sneak=True)):
        for _ in range(n):
            mc.check_cancel()
            s = await mc.snap(F3, HAZARDS)
            if not allow_over_lava:
                try:
                    s = await _bridge_lava_check(mc, s, s.position, stepping=False)
                except MotorAbort as abort:
                    raise MotorAbort(abort.result.model_copy(update={"evidence": tuple(keep(evidence)) + abort.result.evidence, "partial": placed > 0}))
            if stop_at_ground:
                nxt = h.step(support)
                if (await _solid(mc, nxt)) is CellState.SOLID:
                    reached = "ground"
                    evidence.append((await mc.snap(F3)).f3_evidence(f"solid ground at {nxt.x},{nxt.y},{nxt.z}"))
                    break
                hit = None
                for wall in (nxt.offset(0, 1, 0), nxt.offset(0, 2, 0)):  # feet and head level of the next cell
                    low = _low_near_face_point(mc, s, wall, h)
                    if low is None:
                        continue  # no aim point below the eye: never look up toward the horizon to probe
                    if (await probe_cell(mc, wall, low)).state is CellState.SOLID:
                        hit = wall
                        break
                if hit is not None:
                    reached = "wall"
                    evidence.append((await mc.snap(F3)).f3_evidence(f"wall at {hit.x},{hit.y},{hit.z}"))
                    break
                s = await mc.snap(F3)
            s = await _face_heading(mc, s, back_yaw, 75.0)
            edge_coord = (support.x + 0.5) + h.dx * 0.5 if h.dx else (support.z + 0.5) + h.dz * 0.5
            overhang = mc.config.bridge_edge_overhang_frac * mc.facts.player_width / 2.0
            for _ in range(30):
                s = await mc.snap(F3)
                p = s.position
                if p is None:
                    raise fail("motor.f3_unreadable", "position unknown at the edge")
                along = p.x if h.dx else p.z
                if (along - edge_coord) * (h.dx or h.dz) >= overhang:
                    break
                prev = along
                await mc.move(KeyState(back=True, sneak=True), 2)
                s = await mc.snap(F3)
                if s.position is not None and abs((s.position.x if h.dx else s.position.z) - prev) < 1e-3:
                    break  # the sneak guard holds us at the edge
            face = BlockFace(support, h.face)
            try:
                s, _ = await aim_at_block(mc, support, want_face=h.face, stepping=False)
            except MotorAbort as abort:
                raise MotorAbort(abort.result.model_copy(update={"evidence": tuple(keep(evidence)) + abort.result.evidence, "partial": placed > 0}))
            before = s.hotbar_count(item)
            guard_use_target(mc, s)
            await mc.ensure_running()
            await mc.body.use(1)
            await mc.wait(1)
            s2 = await mc.snap(F3)
            new = face.adjacent
            if s2.targeted_block != new:
                raise fail("motor.place_unverified", f"no block at {new}", evidence=keep(evidence), partial=placed > 0, data={"placed": placed})
            evidence.append(s2.f3_evidence(f"bridge block {s2.targeted_block_id} at {new.x},{new.y},{new.z}"))
            after = s2.hotbar_count(item)
            if before is not None and after is not None and after == before - 1:
                evidence.append(s2.hud_evidence(f"{item}: {before} -> {after}"))
            support = new
            placed += 1
        # step fully onto the last block
        for _ in range(20):
            s = await mc.snap(F3)
            if s.position is not None and horizontal_distance(s.position, cell_feet_center(support.offset(0, 1, 0))) < 0.3:
                break
            await mc.move(KeyState(back=True, sneak=True), 2)
    s = await mc.settle(4)
    if s.dimension is Dimension.END and s.facing is not None and s.facing.pitch < mc.config.end_walk_pitch_deg:
        # gate.end.camera_down_while_moving: leave the camera pitched down for whatever moves next
        await look_to(mc, Facing(s.facing.yaw, mc.config.end_walk_pitch_deg), tol_deg=2.0, stepping=False)
        s = await mc.snap(F3)
    return MotorResult.success(keep(evidence), data={"placed": placed, "reached": reached, "last_block": (support.x, support.y, support.z), "position": (s.position.x, s.position.y, s.position.z) if s.position else None})


async def _bridge_lava_check(mc: MotorContext, s: Snapshot, pos: Vec3 | None, *, stepping: bool | None) -> Snapshot:
    """No lava within the lava margin of the feet, and (a view-limited reading) every column
    there verified, looking around first if needed (``gate.nether.walled_crossings``)."""
    if pos is None:
        if s.hazards_known:
            return s  # a whole-range reading with no lava to place: nothing to check against
        mc.soft_refusal("motor.hazards_unreadable", "lava next to the bridge cannot be ruled out (position unknown)")
        return s
    margin = mc.risk.lava_avoid_margin_blocks
    chk = lava_check(mc, s, pos, margin)
    if chk.readable and not chk.complete and chk.unverified and not chk.lava and not chk.lava_unlocated:
        s = await survey_lava(mc, s, pos, margin, stepping=stepping)
        chk = lava_check(mc, s, pos, margin)
    if chk.lava or chk.lava_unlocated:
        mc.hard_stop("motor.refused_over_lava", f"lava within the margin (gate.nether.walled_crossings): {chk.describe()}")
    if not chk.readable or chk.unverified:
        mc.soft_refusal("motor.hazards_unreadable", f"lava next to the bridge cannot be ruled out: {chk.describe()}")
    return s


def _low_near_face_point(mc: MotorContext, snap: Snapshot, cell: BlockPos, h: Heading) -> Vec3 | None:
    """An aim point on the near face of ``cell`` (the face toward the player) kept below the
    eye, so probing a feet- or head-level cell never lifts the camera to the horizon."""
    pos = snap.position
    if pos is None:
        return None
    eye = mc.eye(pos)
    near_x = cell.x + 0.5 - 0.5 * h.dx + 0.02 * h.dx
    near_z = cell.z + 0.5 - 0.5 * h.dz + 0.02 * h.dz
    y = min(cell.y + 0.5, eye.y - 0.15)
    if y <= cell.y + 0.02:
        return None  # the cell is entirely above the eye: no below-eye point exists
    return Vec3(near_x, y, near_z)


# --- tunnel --------------------------------------------------------------------------------------------------------------------

TUNNEL_LAVA_LIGHT = 8
"""F3 block light at the feet at or above which the tunnel looks into its open cells ahead for lava before each step
(lava gives light 15, one less per block: lava within ~7 blocks). Live 2026-10-22: lava held beside a cell the lead had
opened (out of sight from behind) ran back along the 1-wide floor, and the next step walked into it (light 0 -> 15)."""

TUNNEL_LIGHT_RISE = 4
"""A rise of the feet's block light by this much since the last step, after new cells were opened ahead, stops the tunnel
with the cell ahead plugged even when no lava is seen: something bright (lava, almost always, in netherrack) has come
into view out of sight (live 2026-10-22, twice: light 0 -> 15 as a hidden wall source ran down the floor). A steady
light (a portal, a lit area) never triggers it; nor does a rise that ends under :data:`TUNNEL_LIGHT_STOP`."""

TUNNEL_LIGHT_STOP = 9
"""The feet's block light a rise must reach to stop the tunnel: brighter than lit redstone ore can make it (9 at the ore,
8 beside it), as lava within 6 blocks does. Live 2026-10-27 EC2 i1: redstone ore lit by the digging took the light 0 -> 6;
the tunnel stopped and plugged itself, the pilot found no lava and gave up its search at that level."""


def _light_rose(prev: int | None, light: int | None) -> bool:
    return light is not None and light >= TUNNEL_LIGHT_STOP and light - (prev or 0) >= TUNNEL_LIGHT_RISE

TUNNEL_LEAD = 3
"""Cells of the walking column a tunnel keeps open ahead of the player: each new face is broken from two to three blocks
back, so lava it lets out is sealed (or stops the tunnel) before it reaches the feet. Live 2026-10-21 RSG-9: a head
block broken right in front of the face let a pocket of Nether lava pour onto the player, 17 -> 0 in under 2 s; Nether
lava runs a block every 10 ticks. The far face stays within reach (its near side 2.5 blocks from the feet)."""


async def tunnel(mc: MotorContext, heading: Heading | str | float, n: int, *, width: int = 2, trench: bool = True, tool: str | None = None, allow_outside_ring: bool = False) -> MotorResult:
    """Tunnel ``n`` cells along ``heading`` at the current feet level.

    ``width=2, trench=True`` (default) is the Nether pattern: the left column is cut too, with
    its floor one block lower, so lava released ahead runs into the trench while the player
    walks the high side. ``width=1`` is the plain 1x2 tunnel (tagged ``tunnel_1x2_plain``).
    The walking column is cut :data:`TUNNEL_LEAD` cells ahead of the player, so every face is broken from a few blocks
    back. Every break is followed by a lava check; exposed lava (or an unknown hazard channel) stops
    the tunnel. In the Nether the feet level must stay above the lava-sea clearance (the
    trench floor is one lower still): ``motor.below_lava_sea``. Reads are frozen under the TRAINING
    tick freeze (:meth:`MotorContext.frozen_reads`).
    """
    if width not in (1, 2):
        raise ValueError("width is 1 or 2")
    async with mc.frozen_reads():
        return await _tunnel(mc, heading, n, width=width, trench=trench, tool=tool, allow_outside_ring=allow_outside_ring)


async def _feet_light(mc: MotorContext) -> int | None:
    s, _pos, _here = await _feet(mc)
    light = getattr(getattr(s, "f3", None), "light_block", None)
    return light if isinstance(light, int) else None


async def _lava_ahead(mc: MotorContext, here: BlockPos, h: Heading, cells: int) -> BlockPos | None:
    """Lava in the open cells ahead (feet level), or in the walls beside them (feet and head level), looked for only when
    the feet's block light says lava is near (no probe in a dark tunnel). Live 2026-10-22, twice: the source sat in the
    wall beside a cell the lead had just opened and had not flowed in yet when the corridor was looked at; it ran down the
    floor during the next break and step."""
    s, _pos, _here = await _feet(mc)
    light = getattr(getattr(s, "f3", None), "light_block", None)
    if not (isinstance(light, int) and light >= TUNNEL_LAVA_LIGHT):
        return None

    def lava(pr: Any) -> BlockPos | None:
        """The cell lava was seen in by this probe: the probed cell, or any cell the fluid ray met on the way (lava that
        has already run into the corridor in front of a probed wall reads as that wall being empty)."""
        if pr.state is CellState.FLUID and pr.block_id is not None and "lava" in pr.block_id:
            return pr.cell
        tf = pr.snapshot.targeted_fluid if pr.snapshot is not None else None
        return tf[0] if tf is not None and "lava" in tf[1] else None

    open_cells: list[BlockPos] = []
    c = here
    for _ in range(max(1, cells)):
        c = h.step(c)
        pr = await probe_cell(mc, c, stepping=False)
        if (seen := lava(pr)) is not None:
            return seen
        if pr.state is not CellState.EMPTY:
            break  # the open corridor ends here
        open_cells.append(c)
    for c in open_cells:
        for side in (h.left, h.right):
            for dy in (0, 1):
                w = side.step(c).offset(0, dy, 0)
                # aim at the wall cell's face on the corridor (just inside it): seen from cells back, a ray to its centre
                # crosses the wall cells in between
                face = Vec3((c.x + w.x) / 2.0 + 0.5 + 0.05 * (w.x - c.x), w.y + 0.5, (c.z + w.z) / 2.0 + 0.5 + 0.05 * (w.z - c.z))
                pr = await probe_cell(mc, w, face, stepping=False)
                if (seen := lava(pr)) is not None:
                    return c if seen == w else seen  # the corridor cell the wall's lava flows into, or where it already is
    return None


FORTRESS_WALLS = ("nether_brick",)
"""Blocks a tunnel never cuts: a fortress wall (nether_bricks, its fences, stairs and slabs). The user 2026-10-22: approach
the fortress from under. Live 2026-10-23 RSG-9-r14: a tunnel at fortress level cut 4 nether bricks into a corridor beside a
wither skeleton, 20 -> 0."""


async def _plug(mc: MotorContext, cell: BlockPos) -> str | None:
    """A non-flammable block placed into ``cell`` at feet level (on its floor's top face; lava there is replaced) and one
    on top of it at head level (lava from a source at head height cannot pour over), or None when the first fails."""
    s, _pos, _here = await _feet(mc)
    item = next((it for it in SEAL_BLOCKS if s.hotbar_index_of(it) is not None), None)
    if item is None:
        return None
    try:
        r = await place_on(mc, BlockFace(cell.offset(0, -1, 0), Face.UP), item, allow_lava=True, stepping=False)
    except MotorAbort:
        return None
    if not r.ok:
        return None
    with contextlib.suppress(MotorAbort):
        await place_on(mc, BlockFace(cell, Face.UP), item, allow_lava=True, stepping=False)
    return item


async def _lava_retreat(mc: MotorContext, here: BlockPos, h: Heading, lava: BlockPos, *, why: str | None = None) -> MotorAbort:
    """Lava in the tunnel ahead: the cell between it and the player (the cell ahead, or the lava's own cell when that is
    the next one) gets a block, the player steps back one cell when it can, and the stop says what was done."""
    nxt = h.step(here)
    plug = await _plug(mc, nxt)
    stepped = False
    # back the way the tunnel came, else a side that is open (a tunnel started at a corridor's corner has solid rock
    # behind it: live 2026-10-22 the step back went into netherrack, the corridor ran east), the side away from the lava first
    sides = sorted((h.left.step(here), h.right.step(here)), key=lambda c: -((c.x - lava.x) ** 2 + (c.z - lava.z) ** 2))
    for back in (h.opposite.step(here), *sides):
        if await _solid(mc, back.offset(0, -1, 0)) is CellState.SOLID and await _solid(mc, back) is CellState.EMPTY and await _solid(mc, back.offset(0, 1, 0)) is CellState.EMPTY:
            try:
                await _step_into(mc, back)
                stepped = True
                break
            except MotorAbort:
                continue
    how = (f"the cell ahead ({nxt.x},{nxt.y},{nxt.z}) is blocked with {plug.removeprefix('minecraft:')}" if plug else "no stone block in the hotbar to plug it")
    how += ", and you stepped one cell away" if stepped else ""
    what = why or f"lava flowed into the tunnel at {lava.x},{lava.y},{lava.z}"
    return fail("motor.lava_ahead", f"{what}; {how}: back out (retrace) or dig around it from further back",
                data={"lava": [(lava.x + 0.5, lava.y + 0.5, lava.z + 0.5)], "plugged": plug, "stepped_back": stepped})


async def _tunnel(mc: MotorContext, heading: Heading | str | float, n: int, *, width: int, trench: bool, tool: str | None, allow_outside_ring: bool) -> MotorResult:
    h = Heading.parse(heading)
    s, pos, here = await _feet(mc)
    refuse_below_lava_sea(mc, s, here.y - (1 if width == 2 and trench else 0))
    level = here.y
    evidence: list = []
    done = 0
    opened: set[BlockPos] = set()  # walking-column cells this call cleared ahead
    try:
        if await _solid(mc, here.offset(0, -1, 0)) is not CellState.SOLID:
            # the feet cell has no floor: the player stands at an edge, held by its rim (live 2026-10-16 Fable run 7c:
            # at the end of a bridge the first centring walked into the void cell, a 45-block fall). Start from the
            # supported cell behind, or refuse.
            back = h.opposite.step(here)
            if await _solid(mc, back.offset(0, -1, 0)) is not CellState.SOLID:
                raise fail("motor.no_support", f"no floor under your own cell {here} nor the one behind it {back}: you stand at an edge")
            here = back
        for _ in range(n):
            mc.check_cancel()
            try:
                r = await center(mc, here)
            except MotorAbort as abort:
                r = abort.result
            if not r.ok:
                if "lava" in f"{r.reason} {r.detail}".lower():
                    raise await _lava_retreat(mc, here, h, h.step(here))  # lava came down the corridor during the last step
                raise MotorAbort(r)
            if width == 2:
                side = h.left.step(here)
                for dy in (1, 0) + ((-1,) if trench else ()):
                    await ensure_clear(mc, side.offset(0, dy, 0), tool=tool, evidence=evidence, refuse=FORTRESS_WALLS)
            front = h.step(here)
            refuse_outside_ring(mc, s, (here.x + 0.5, here.z + 0.5), (front.x + 0.5, front.z + 0.5), allow=allow_outside_ring)
            light_prev = await _feet_light(mc)  # before this step's breaks: a rise after them is what they revealed
            ahead = front
            for k in range(min(TUNNEL_LEAD, n - done)):  # never past the cells asked for
                ahead = h.step(ahead) if k else front
                for dy in (1, 0):
                    cell = ahead.offset(0, dy, 0)
                    if cell not in opened:
                        try:
                            await ensure_clear(mc, cell, tool=tool, evidence=evidence, refuse=FORTRESS_WALLS)
                        except MotorAbort as abort:
                            if "lava" in f"{abort.result.reason} {abort.result.detail}".lower():
                                raise await _lava_retreat(mc, here, h, cell, why=abort.result.detail) from abort
                            raise
                        opened.add(cell)
                        # after every break, before the next: the light of lava this break let into view reaches the
                        # feet at once, the lava itself only a block every 10 ticks (live 2026-10-22, twice from one save:
                        # a source beside the second lead cell flowed in while the third was being cut, and the player
                        # was hit before the checks after the lead ran)
                        light = await _feet_light(mc)
                        if _light_rose(light_prev, light):
                            raise await _lava_retreat(mc, here, h, cell, why=f"the light at your feet rose from {light_prev} to {light} when {cell.x},{cell.y},{cell.z} was opened (lava or fire out of sight)")
            lava = await _lava_ahead(mc, here, h, min(TUNNEL_LEAD, n - done))
            if lava is not None:
                raise await _lava_retreat(mc, here, h, lava)
            light = await _feet_light(mc)
            if _light_rose(light_prev, light):
                raise await _lava_retreat(mc, here, h, h.step(here), why=f"the light at your feet rose from {light_prev} to {light} as the cells ahead opened (lava or fire out of sight)")
            if await _solid(mc, front.offset(0, -1, 0)) is not CellState.SOLID:
                raise fail("motor.no_support", f"no floor under {front}")
            try:
                # a blocked step clears its cells again: a block the server put back, a fallen block, a stale read
                s = await _step_reclearing(mc, front, [front.offset(0, dy, 0) for dy in (1, 0)], tool=tool, evidence=evidence, refuse=FORTRESS_WALLS)
            except MotorAbort as abort:
                if "lava" in f"{abort.result.reason} {abort.result.detail}".lower():
                    # the walk itself saw lava come into the corridor: plug and back off before standing still beside it
                    _s, _p, now = await _feet(mc)
                    raise await _lava_retreat(mc, now, h, h.step(now)) from abort
                raise
            here = front
            done += 1
            evidence.append(s.f3_evidence(f"tunnelled to {here.x},{here.y},{here.z}"))
    except MotorAbort as abort:
        res = abort.result
        return res.model_copy(update={"evidence": tuple(keep(evidence)) + res.evidence, "partial": done > 0 or res.partial, "data": {**res.data, "cells": done}})
    if here.y != level:
        return MotorResult.failure("motor.fell", f"level changed {level} -> {here.y}", evidence=keep(evidence), partial=True, data={"cells": done})
    return MotorResult.success(keep(evidence), data={"cells": done, "position": (here.x, here.y, here.z)})
