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
* Nether digs stay ``config.lava_sea_clearance_blocks`` above the lava sea
  (``nether.lava_sea_y``; ``motor.below_lava_sea``);
* the trench tunnel keeps a 2-wide cut with the left floor one block lower (Tutorial:Nether
  survival); the plain 1x2 tunnel exists only as the separately tagged skill.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from rsg.core.body import KeyState, LookMode
from rsg.core.evidence import EvidenceKind
from rsg.core.observation import HazardKind, HazardObservation, ObsChannel
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees, yaw_to

from ..context import F3, MotorAbort, MotorContext, fail
from ..geometry import BlockFace, Heading, cell_feet_center, feet_block, horizontal_distance
from ..result import MotorResult
from ..sense import Snapshot, keep
from .aim import look_to
from .blocks import CellState, aim_at_block, break_target, guard_use_target, lava_near, probe_cell

HAZARDS = ObsChannel.HAZARDS


@dataclass
class HazardAssessment:
    hazards_known: bool = True  # False: the hazard channel was unknown; ``near_edge`` is then forced
    near_edge: bool = False
    drop_ahead: HazardObservation | None = None
    void_ahead: HazardObservation | None = None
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


def assess_hazards(mc: MotorContext, snap: Snapshot, pos: Vec3, heading_yaw: float, *, reach: float = 0.9) -> HazardAssessment:
    """Classify the hazard channel relative to the feet and the travel heading (``reach``:
    how far the next move can carry the hitbox centre).

    An unknown hazard channel forces ``near_edge`` (sneak) and ``hazards_known=False``; the
    F3 ground probe and the targeted fluid still apply.
    """
    out = HazardAssessment(hazards_known=snap.hazards_known)
    if not out.hazards_known:
        out.near_edge = True
    limit = mc.risk.max_voluntary_drop_blocks
    margin = mc.risk.edge_sneak_margin_blocks
    ahead = _ahead_cells(pos, heading_yaw, reach + 0.3, mc.facts.player_width / 2.0)
    for hz in snap.hazards_of(HazardKind.DROP, HazardKind.VOID):
        if hz.position is None:
            continue
        deep = hz.kind is HazardKind.VOID or hz.depth_blocks is None or hz.depth_blocks > limit
        if not deep:
            continue
        cell = (math.floor(hz.position.x), math.floor(hz.position.z))
        gx = max(cell[0] - pos.x, 0.0, pos.x - (cell[0] + 1))
        gz = max(cell[1] - pos.z, 0.0, pos.z - (cell[1] + 1))
        if math.hypot(gx, gz) <= margin:
            out.near_edge = True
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
        if tb is None or tb.y < floor_y - limit:
            out.near_edge = True
    near = lava_near(mc, snap, pos)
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
    return out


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
        await mc.ensure_running()
        await mc.body.look(dy, dp, LookMode.REL)
        snap = await mc.snap(*need)
    return snap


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
    allow_outside_ring: bool = False,
    pitch: float | None = None,
    max_ticks: int | None = None,
) -> MotorResult:
    """Walk to the (x, z) of ``target`` within ``tol`` blocks, F3-guided.

    Sneaks near edges and lava, whenever the hazard channel is unknown, and for the final
    approach; jumps single-block steps when blocked (``allow_jump``; default: not in the End,
    where jumping near the dragon is gated); stops with a typed reason before lava, a void
    edge or a deep drop ahead. Never sprints. In the End a target beyond the pillar ring
    (moving outward) is refused unless ``allow_outside_ring``.
    """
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
    start, start_health = pos, s.health
    best = horizontal_distance(pos, goal)
    stall = 0
    ticks_used = 0
    limit = max_ticks if max_ticks is not None else 10**9
    for _ in range(cfg.walk_max_steps):
        mc.check_cancel()
        dist = horizontal_distance(pos, goal)
        if dist <= tol:
            s = await mc.settle(4)
            pos = s.position or pos
            if horizontal_distance(pos, goal) <= tol + 0.1:
                ev = s.f3_evidence(f"at {pos.x:.2f},{pos.z:.2f} ({horizontal_distance(pos, goal):.2f} from target)", before=(start.x, start.y, start.z), after=(pos.x, pos.y, pos.z))
                return MotorResult.success([ev], data={"position": (pos.x, pos.y, pos.z), "ticks": ticks_used})
        if ticks_used >= limit:
            break
        heading = yaw_to(pos, goal) if dist > 1e-6 else (s.facing.yaw if s.facing else 0.0)
        s = await _face_heading(mc, s, heading, _walk_pitch(mc, s, pitch), need=(F3, HAZARDS))
        pos = s.position or pos
        hz = assess_hazards(mc, s, pos, heading, reach=min(0.6, dist))
        progressed = horizontal_distance(start, pos) > 0.5
        if hz.lava_ahead:
            ev = s.evidence(ObsChannel.HAZARDS, EvidenceKind.READING, f"lava within {mc.risk.lava_avoid_margin_blocks:g} blocks ahead")
            raise fail("motor.lava_ahead", f"lava within {mc.risk.lava_avoid_margin_blocks:g} blocks ahead", evidence=keep([ev]), partial=progressed, data={"lava": [(p.x, p.y, p.z) for p in hz.lava_ahead]})
        if hz.void_ahead is not None:
            raise fail("motor.void_ahead", "void edge ahead", partial=progressed)
        if hz.drop_ahead is not None and not allow_drop:
            d = hz.drop_ahead
            raise fail("motor.drop_ahead", f"drop of {d.depth_blocks} blocks ahead", partial=progressed, data={"depth": d.depth_blocks})
        sneaking = sneak if sneak is not None else (hz.near_edge or dist < cfg.fine_approach_blocks)
        speed = mc.facts.speed_bps("sneak" if sneaking else "walk") / 20.0
        ticks = max(1, min(cfg.walk_chunk_ticks, int(math.floor(dist / speed)) or 1))
        hud = s.hud
        swim = bool(hud.underwater) if hud is not None and hud.underwater is not None else False
        await mc.move(KeyState(forward=True, sneak=sneaking, jump=swim), ticks)
        ticks_used += ticks
        s = await mc.snap(F3, HAZARDS)
        new = s.position
        if new is None:
            raise fail("motor.f3_unreadable", "position unknown while walking")
        if s.dead:
            raise fail("core.death", "died while walking")
        if start_health is not None and s.health is not None and start_health - s.health >= mc.risk.alarm_health_drop_hp:
            raise fail("motor.took_damage", f"health {start_health:g} -> {s.health:g}", evidence=keep([s.hud_evidence("health dropped")]), partial=True)
        if pos.y - new.y > mc.risk.max_voluntary_drop_blocks + 0.5:
            raise fail("motor.fell", f"dropped {pos.y - new.y:.1f} blocks", evidence=keep([s.f3_evidence("fell")]), partial=True)
        moved = horizontal_distance(pos, new)
        d_new = horizontal_distance(new, goal)
        if moved < 0.3 * ticks * speed or d_new > best + 0.5:
            stall += 1
            if allow_jump and not sneaking and stall <= 3:
                await mc.move(KeyState(forward=True, jump=True), cfg.walk_jump_ticks)
                ticks_used += cfg.walk_jump_ticks
                s = await mc.snap(F3, HAZARDS)
                new = s.position or new
            if stall >= cfg.walk_stall_steps:
                raise fail("motor.blocked", f"no progress at {new.x:.1f},{new.y:.1f},{new.z:.1f}", evidence=keep([s.f3_evidence("stuck")]), partial=horizontal_distance(start, new) > 0.5)
        else:
            stall = 0
        best = min(best, horizontal_distance(new, goal))
        pos = new
    raise fail("motor.no_progress", f"{horizontal_distance(pos, goal):.2f} blocks short", evidence=keep([s.f3_evidence("walk ended")]), partial=horizontal_distance(start, pos) > 0.5)


async def center(mc: MotorContext, cell: BlockPos | None = None, tol: float | None = None) -> MotorResult:
    """Shuffle (sneaking) to the centre of ``cell`` (default: the current feet cell)."""
    s = await mc.snap(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    c = cell or feet_block(pos)
    t = tol if tol is not None else mc.config.center_tol
    goal = cell_feet_center(c)
    if horizontal_distance(pos, goal) <= t:
        return MotorResult.success([s.f3_evidence(f"centred in {c.x},{c.y},{c.z}")], data={"cell": (c.x, c.y, c.z)})
    # centring stays within the current cell: the End ring rule concerns moves between cells
    return await walk_to(mc, goal, t, sneak=True, allow_jump=False, allow_outside_ring=True)


# --- digging helpers ----------------------------------------------------------------------------------------------------


async def ensure_clear(mc: MotorContext, cell: BlockPos, *, tool: str | None = None, evidence: list | None = None) -> None:
    """Make ``cell`` passable: break it if solid, refuse lava, stop on exposed lava."""
    probe = await probe_cell(mc, cell)
    if probe.state is CellState.UNKNOWN:
        raise fail("motor.f3_unreadable", f"cannot probe {cell}")
    if probe.state is CellState.FLUID:
        if probe.block_id is not None and "lava" in probe.block_id:
            raise fail("motor.lava_ahead", f"lava in {cell}", data={"lava": [(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)]})
        return
    if probe.state is CellState.EMPTY:
        return
    if probe.state is CellState.OCCLUDED:
        raise fail("motor.target_occluded", f"{probe.occluder} hides {cell}")
    r = await break_target(mc, cell, tool=tool, stepping=False)
    if not r.ok:
        raise MotorAbort(r)
    if evidence is not None:
        evidence.extend(r.evidence)
    exposed = r.data.get("lava_exposed")
    if exposed:
        raise fail("motor.lava_exposed", f"breaking {cell} exposed lava", evidence=r.evidence, data={"lava": r.data.get("lava")})
    if exposed is None:
        raise fail("motor.hazards_unreadable", f"broke {cell} but the hazard channel is unknown: exposed lava cannot be ruled out", evidence=r.evidence)


async def _solid(mc: MotorContext, cell: BlockPos, *, top: bool = True) -> CellState:
    """Probe ``cell`` through its top face centre (what the feet would stand on)."""
    point = Vec3(cell.x + 0.5, cell.y + 0.98, cell.z + 0.5) if top else None
    p = await probe_cell(mc, cell, point)
    if p.state is CellState.FLUID and p.block_id and "lava" in p.block_id:
        raise fail("motor.lava_ahead", f"lava in {cell}")
    return p.state


async def _feet(mc: MotorContext) -> tuple[Snapshot, Vec3, BlockPos]:
    s = await mc.snap(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    return s, pos, feet_block(pos)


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
    if pos is None or feet_block(pos) != cell:
        raise fail("motor.no_progress", f"feet in {feet_block(pos) if pos else None}, wanted {cell}")
    return s


# --- staircases ------------------------------------------------------------------------------------------------------------


async def staircase_down(mc: MotorContext, target_y: int, heading: Heading | str | float | None = None, *, tool: str | None = None, max_steps: int = 64, allow_outside_ring: bool = False) -> MotorResult:
    """Descend to feet level ``target_y`` by a 1-wide diagonal staircase (never straight down).

    Each step clears the front column (head, feet, one below), checks the block two below
    the front (the next floor) is solid, and steps down. Stops with ``motor.opening_found``
    when the next floor is air (a cave or structure), ``motor.lava_exposed`` / ``lava_ahead``
    on lava, ``motor.hazards_unreadable`` when a break's lava check could not be made, and
    ``motor.unbreakable`` at bedrock. In the Nether the target stays above the lava-sea
    clearance (``motor.below_lava_sea``); in the End no step leaves the pillar ring outward.
    """
    s, pos, here = await _feet(mc)
    h = Heading.parse(heading if heading is not None else (s.facing.yaw if s.facing else 0.0))
    if target_y < here.y:
        refuse_below_lava_sea(mc, s, target_y)
    start_y = here.y
    evidence: list = []
    steps = 0
    try:
        while here.y > target_y and steps < max_steps:
            mc.check_cancel()
            r = await center(mc, here)
            if not r.ok:
                raise MotorAbort(r)
            front = h.step(here)
            refuse_outside_ring(mc, s, (here.x + 0.5, here.z + 0.5), (front.x + 0.5, front.z + 0.5), allow=allow_outside_ring)
            for dy in (1, 0, -1):
                await ensure_clear(mc, front.offset(0, dy, 0), tool=tool, evidence=evidence)
            floor_state = await _solid(mc, front.offset(0, -2, 0))
            if floor_state is CellState.EMPTY:
                raise fail("motor.opening_found", f"air below {front.offset(0, -1, 0)}", data={"opening": (front.x, front.y - 2, front.z)})
            if floor_state is not CellState.SOLID:
                raise fail("motor.no_support", f"next floor {front.offset(0, -2, 0)} is {floor_state.value}")
            s = await _step_into(mc, front.offset(0, -1, 0), sneak=False)
            here = feet_block(s.position)  # type: ignore[arg-type]
            evidence.append(s.f3_evidence(f"stepped down to y {here.y}"))
            steps += 1
    except MotorAbort as abort:
        res = abort.result
        return res.model_copy(update={"evidence": tuple(keep(evidence)) + res.evidence, "partial": steps > 0 or res.partial, "data": {**res.data, "steps": steps, "feet_y": here.y}})
    if here.y > target_y:
        return MotorResult.failure("motor.target_reached_partial", f"stopped at y {here.y}", evidence=keep(evidence), partial=steps > 0, data={"steps": steps, "feet_y": here.y})
    return MotorResult.success(keep(evidence), detail=f"descended {start_y - here.y} blocks", data={"steps": steps, "feet_y": here.y})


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
    ``motor.no_support``: the primitive never jumps blind.
    """
    s, pos, here = await _feet(mc)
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
            for dy in (0, 1, 2):
                await ensure_clear(mc, front.offset(0, dy, 0), tool=tool, evidence=evidence)
            if await _solid(mc, front.offset(0, -1, 0)) is not CellState.SOLID:
                raise fail("motor.no_support", f"no floor under {front}")
            s = await _step_into(mc, front)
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
                    raise fail("motor.lava_ahead", f"lava in {front}", data={"lava": [(front.x + 0.5, front.y + 0.5, front.z + 0.5)]})
                raise fail("motor.no_support", f"{probe.block_id} in the step cell {front}")
            if step_state is CellState.EMPTY:
                if level_moves >= max_steps:
                    break
                if await _solid(mc, front.offset(0, -1, 0)) is not CellState.SOLID:
                    raise fail("motor.no_support", f"no step and no floor at {front}")
                for dy in (1, 2):
                    await ensure_clear(mc, front.offset(0, dy, 0), tool=tool, evidence=evidence)
                s = await _step_into(mc, front)
                here = front
                level_moves += 1
                continue
            # SOLID: a step up
            for dy in (1, 2, 3):
                await ensure_clear(mc, front.offset(0, dy, 0), tool=tool, evidence=evidence)
            s = await _step_into(mc, front.offset(0, 1, 0), jump=True)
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
    if not allow_over_lava and not s.hazards_known:
        raise fail("motor.hazards_unreadable", "lava next to the bridge cannot be ruled out")
    if not allow_over_lava and lava_near(mc, s, pos):
        raise fail("motor.refused_over_lava", "lava within the margin (gate.nether.walled_crossings)")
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
            if not allow_over_lava and not s.hazards_known:
                raise fail("motor.hazards_unreadable", "lava next to the bridge cannot be ruled out", evidence=keep(evidence), partial=placed > 0)
            if s.position is not None and not allow_over_lava and lava_near(mc, s, s.position):
                raise fail("motor.refused_over_lava", "lava within the margin", evidence=keep(evidence), partial=placed > 0)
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


async def tunnel(mc: MotorContext, heading: Heading | str | float, n: int, *, width: int = 2, trench: bool = True, tool: str | None = None, allow_outside_ring: bool = False) -> MotorResult:
    """Tunnel ``n`` cells along ``heading`` at the current feet level.

    ``width=2, trench=True`` (default) is the Nether pattern: the left column is cut too, with
    its floor one block lower, so lava released ahead runs into the trench while the player
    walks the high side. ``width=1`` is the plain 1x2 tunnel (tagged ``tunnel_1x2_plain``).
    Every break is followed by a lava check; exposed lava (or an unknown hazard channel) stops
    the tunnel. In the Nether the feet level must stay above the lava-sea clearance (the
    trench floor is one lower still): ``motor.below_lava_sea``.
    """
    if width not in (1, 2):
        raise ValueError("width is 1 or 2")
    h = Heading.parse(heading)
    s, pos, here = await _feet(mc)
    refuse_below_lava_sea(mc, s, here.y - (1 if width == 2 and trench else 0))
    level = here.y
    evidence: list = []
    done = 0
    try:
        for _ in range(n):
            mc.check_cancel()
            r = await center(mc, here)
            if not r.ok:
                raise MotorAbort(r)
            if width == 2:
                side = h.left.step(here)
                for dy in (1, 0) + ((-1,) if trench else ()):
                    await ensure_clear(mc, side.offset(0, dy, 0), tool=tool, evidence=evidence)
            front = h.step(here)
            refuse_outside_ring(mc, s, (here.x + 0.5, here.z + 0.5), (front.x + 0.5, front.z + 0.5), allow=allow_outside_ring)
            for dy in (1, 0):
                await ensure_clear(mc, front.offset(0, dy, 0), tool=tool, evidence=evidence)
            if await _solid(mc, front.offset(0, -1, 0)) is not CellState.SOLID:
                raise fail("motor.no_support", f"no floor under {front}")
            s = await _step_into(mc, front)
            here = front
            done += 1
            evidence.append(s.f3_evidence(f"tunnelled to {here.x},{here.y},{here.z}"))
    except MotorAbort as abort:
        res = abort.result
        return res.model_copy(update={"evidence": tuple(keep(evidence)) + res.evidence, "partial": done > 0 or res.partial, "data": {**res.data, "cells": done}})
    if here.y != level:
        return MotorResult.failure("motor.fell", f"level changed {level} -> {here.y}", evidence=keep(evidence), partial=True, data={"cells": done})
    return MotorResult.success(keep(evidence), data={"cells": done, "position": (here.x, here.y, here.z)})

