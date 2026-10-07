"""End arrival: from the obsidian platform at (100, 49, 0) to inside the pillar ring. Never pearl.

``endgame.end_arrival``
    Read F3 (feet at the platform, facing west), turn hitboxes on (F3+B: endermen and the
    dragon's head become visible against the dark sky), pitch the camera down, classify the
    platform (``endgame.arrival``: open, gap, overhang or buried) and get in:

    * open / overhang: walk west into the ring;
    * gap: ``endgame.end_bridge_west`` (sneak-bridge due west along Z = 0, camera pitched
      down; where the bridge meets the island's side or underside, staircase up through it);
    * buried: ``endgame.end_staircase_west`` (mine a staircase up the west side to open sky).

    Then walk inside the ring between two pillars (``ring_waypoint``). Success: the F3
    position inside ``end.pillars.ring_radius`` of the fountain axis.

Rules kept here and in the motor: the camera stays pitched down while moving
(``gate.end.camera_down_while_moving``); jumps (a one-block step on the slope, a staircase
step) are made only after a look round finds no dragon within 20 blocks
(``gate.dragon.never_jump_near``; the skills refuse it themselves, so they carry no jump
tag); no pearl is ever thrown (``gate.end.never_pearl_over_void``); bridging refuses an
unreadable hazard channel.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict

from rsg.core.input_policy import Chord
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.units import Dimension, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import position, require_dimension
from .events import ArrivalClassified
from .geometry import ring_waypoint
from .memory import memory_for
from .signals import DRAGON_CLASSES

NAME_ARRIVAL = "endgame.end_arrival"
NAME_BRIDGE = "endgame.end_bridge_west"
NAME_STAIRCASE = "endgame.end_staircase_west"


# --- shared --------------------------------------------------------------------------------------------------------


HITBOX_TAG = "hitbox_visible"


def _entity_dets(s: Snapshot) -> list:
    return [d for d in (s.detections or ()) if d.cls.startswith(("entity.", "hitbox."))]


async def press_hitboxes_once(run: EndgameRun) -> bool:
    """Press F3+B, at most once per run (it is a toggle: a second blind press could turn the
    hitboxes off again). True when the chord was pressed now."""
    mem = memory_for(run)
    if mem.hitbox_pressed or mem.hitboxes_seen:
        return False
    await run.mc.ensure_running()
    r = await run.ctx.body.press_chord(Chord.F3_B)
    mem.hitbox_pressed = True
    if not r.ok:
        run.note(f"F3+B refused ({r.reason})")
        return False
    await run.mc.wait(2)
    return True


def note_hitbox_tags(run: EndgameRun, s: Snapshot) -> bool:
    """Record a ``hitbox_visible`` tag on any entity detection in ``s`` (hitboxes known on)."""
    if any(HITBOX_TAG in d.tags for d in _entity_dets(s)):
        memory_for(run).hitboxes_seen = True
        return True
    return False


async def ensure_hitboxes(run: EndgameRun) -> bool | None:
    """Turn F3+B hitboxes on: True when a detection shows them on, None when unknown.

    The chord is a toggle and the detector may never emit the ``hitbox_visible`` tag, so a
    missing tag is not "off": F3+B is pressed at most once per run (:func:`press_hitboxes_once`),
    only while no detection of this run has shown the tag, and never again after that."""
    mem = memory_for(run)
    for pitch in (-15.0, 10.0):
        s, pos = await position(run, ObsChannel.DETECTIONS)
        base = s.facing.yaw if s.facing else 0.0
        for k in range(4):
            await run.m.aim.look_to(Facing(wrap_degrees(base + 90.0 * k), pitch), tol_deg=5.0, stepping=False)
            s = await run.snap(F3, ObsChannel.DETECTIONS)
            if not _entity_dets(s):
                continue
            if note_hitbox_tags(run, s):
                return True
            if not await press_hitboxes_once(run):
                run.note("hitbox tag absent; F3+B already pressed this run (not toggled again)" if mem.hitbox_pressed else "hitbox state unknown")
                return None
            s = await run.snap(F3, ObsChannel.DETECTIONS)
            return True if note_hitbox_tags(run, s) else None
    run.note("hitbox state unknown (no entity in view)")
    return None


async def dragon_clear(run: EndgameRun, radius: float | None = None) -> bool:
    """A standing look round (no movement) finds no dragon within ``radius`` blocks (default
    the jump-guard radius of ``gate.dragon.never_jump_near``, ``dragon_jump_guard_blocks``).
    An unreadable detection channel on any look is not "clear" (False)."""
    guard = run.ecfg.dragon_jump_guard_blocks if radius is None else radius
    s, pos = await position(run, ObsChannel.DETECTIONS)
    base = s.facing.yaw if s.facing else 0.0
    for k in range(4):
        await run.m.aim.look_to(Facing(wrap_degrees(base + 90.0 * k), -10.0), tol_deg=5.0, stepping=False)
        s = await run.snap(F3, ObsChannel.DETECTIONS)
        if s.detections is None:
            await run.m.aim.look_to(Facing(base, run.mc.config.end_walk_pitch_deg), tol_deg=5.0, stepping=False)
            return False
        for d in s.detections or ():
            if d.cls.startswith(DRAGON_CLASSES) and (d.distance_est is None or d.distance_est <= guard):
                return False
    await run.m.aim.look_to(Facing(base, run.mc.config.end_walk_pitch_deg), tol_deg=5.0, stepping=False)
    return True


def inside_ring(run: EndgameRun, pos: Vec3) -> bool:
    cx, cz = run.efacts.exit_center_xz
    return math.hypot(pos.x - cx, pos.z - cz) <= run.efacts.ring_radius


async def open_above(run: EndgameRun) -> bool:
    """Nothing above the head within the F3 targeted-block range (open sky over the void)."""
    s = await run.snap(F3)
    yaw = s.facing.yaw if s.facing else 90.0
    r = await run.m.aim.look_to(Facing(yaw, -90.0), tol_deg=1.0, stepping=False)
    s = await run.snap(F3)
    out = r.ok and s.f3 is not None and s.targeted_block is None
    await run.m.aim.look_to(Facing(yaw, run.mc.config.end_walk_pitch_deg), tol_deg=3.0, stepping=False)
    return out


PLATFORM_TOLERANCE_BLOCKS = 1.0
"""The player counts as on the arrival platform within its half width plus this (one cell)."""

RING_INSIDE_MARGIN_BLOCKS = 4.0
"""``stop_inside_ring`` stops a walk this far inside the pillar ring (clear of the ring line)."""


async def end_walk(run: EndgameRun, tx: float, tz: float, *, tol: float = 1.0, max_legs: int = 40, allow_outside_ring: bool = False, stop_inside_ring: bool = False, unsneaked_drops: bool = True) -> bool:
    """Walk on the island (camera down) to (tx, tz) in short legs: a blocked leg climbs one step
    when a look round finds no dragon within the jump-guard radius, else side-steps; a short
    drop is taken within the fall-damage budget (an unsneaked step off an edge: callers declare
    ``unsneaked_move_near_edge``; ``unsneaked_drops=False`` side-steps instead); a void edge
    stops the walk. True when within ``tol`` (or, with ``stop_inside_ring``, once a few blocks
    inside the pillar ring)."""
    cfg = run.ecfg
    detours = 0
    cx, cz = run.efacts.exit_center_xz
    for _ in range(max_legs):
        s, pos = await position(run)
        d = math.hypot(tx - pos.x, tz - pos.z)
        if d <= tol:
            return True
        if stop_inside_ring and math.hypot(pos.x - cx, pos.z - cz) <= run.efacts.ring_radius - RING_INSIDE_MARGIN_BLOCKS:
            return True
        k = min(1.0, 8.0 / max(d, 1e-6))
        goal = Vec3(pos.x + (tx - pos.x) * k, pos.y, pos.z + (tz - pos.z) * k)
        jump_ok = await dragon_clear(run)
        r = await run.m.move.walk_to(goal, min(tol, 1.0) if k >= 1.0 else 1.0, allow_jump=jump_ok, allow_outside_ring=allow_outside_ring)
        run.keep(r)
        if r.ok:
            continue
        run.data["last_walk"] = f"{r.reason} {r.data.get('depth', '')}".strip()
        if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason in ("motor.blocked", "motor.no_progress") and jump_ok:
            yaw = math.degrees(math.atan2(-(goal.x - pos.x), goal.z - pos.z))
            st = run.keep(await run.m.move.staircase_up(feet_block(pos).y + 1, Heading.from_yaw(yaw), max_steps=1, allow_outside_ring=allow_outside_ring))
            if st.ok:
                continue
        if r.reason == "motor.void_ahead":
            return False
        if r.reason == "motor.drop_ahead" and unsneaked_drops and isinstance(r.data.get("depth"), (int, float)):
            # a short drop off a mound or a terrace: taken when the planning fall damage is
            # within the budget and health stays above the retreat threshold
            hp = (await run.snap()).health
            dmg = run.efacts.fall_damage(float(r.data["depth"]))
            if hp is not None and dmg <= cfg.travel_drop_hp_budget and hp - dmg > run.risk.retreat_health_hp:
                r2 = run.keep(await run.m.move.walk_to(goal, 1.0, allow_jump=False, allow_drop=True, sneak=False, allow_outside_ring=allow_outside_ring))
                if r2.ok or r2.reason not in ("core.death", "motor.took_damage", "motor.fell"):
                    continue
                raise SkillFailure.from_motor(r2, partial=bool(run.evidence))
        detours += 1
        if detours > 8:
            return False
        side = 90.0 if detours % 2 else -90.0
        yaw = math.degrees(math.atan2(-(goal.x - pos.x), goal.z - pos.z)) + side
        ax = pos.x - math.sin(math.radians(yaw)) * 4.0
        az = pos.z + math.cos(math.radians(yaw)) * 4.0
        run.keep(await run.m.move.walk_to(Vec3(ax, pos.y, az), 1.0, allow_jump=False, allow_outside_ring=allow_outside_ring))
    s, pos = await position(run)
    return math.hypot(tx - pos.x, tz - pos.z) <= tol


async def walk_into_ring(run: EndgameRun, *, max_legs: int = 40) -> Snapshot:
    """Walk (camera down) to a point inside the ring between two pillars (a terrace drop on the
    island is taken within the fall budget; a void edge stops the walk)."""
    cfg = run.ecfg
    s, pos = await position(run)
    tx, tz = ring_waypoint(pos.x, pos.z, run.efacts.ring_radius, pillar_count=run.efacts.pillar_count, fraction=cfg.arrival_target_fraction)
    # the walk stops once inside the ring (checked every leg) or at the waypoint, which is
    # inside the ring; a loose tolerance round the waypoint could stop it still outside
    for _ in range(3):
        s, pos = await position(run)
        if inside_ring(run, pos):
            return s
        if await end_walk(run, tx, tz, tol=2.0, max_legs=max_legs, stop_inside_ring=True):
            continue
        s, pos = await position(run)
        if inside_ring(run, pos):
            return s
        # blocked on the way to this gap between pillars: try the next gap round the ring
        a = math.atan2(tz, tx) + 2.0 * math.pi / max(1, run.efacts.pillar_count)
        r = math.hypot(tx, tz)
        tx, tz = r * math.cos(a), r * math.sin(a)
    s, pos = await position(run)
    if inside_ring(run, pos):
        return s
    raise SkillFailure("endgame.not_inside_ring", f"stopped {math.hypot(pos.x, pos.z):.0f} blocks from the centre (last: {run.data.get('last_walk', '')})", partial=bool(run.evidence))


async def _block_item(run: EndgameRun) -> str:
    from .common import first_owned

    item = await first_owned(run, run.cfg.building_blocks)
    if item is None:
        raise SkillFailure("endgame.missing_items", "no blocks to bridge or step with")
    return item


async def classify(run: EndgameRun) -> str:
    """open | gap | overhang | buried, from F3 probes around the platform (unknown fails closed).

    Beyond the platform's west edge (three cells west of its centre) at feet and head height:
    end stone there with no open sky above means buried; open sky with ground below that cell
    means open (overhang when the sky is closed); no ground means a gap."""
    s, pos = await position(run)
    here = feet_block(pos)
    west = Heading.WEST
    above = await open_above(run)
    beyond = west.step(here, 3)
    feet = await run.m.blocks.probe(beyond)
    head = await run.m.blocks.probe(beyond.offset(0, 1, 0))
    if CellState.UNKNOWN in (feet.state, head.state):
        raise SkillFailure("endgame.arrival_unclassified", "cells west of the platform unreadable")
    walled = feet.state is CellState.SOLID or head.state is CellState.SOLID
    if walled:
        return "open" if above else "buried"
    ground = await run.m.blocks.probe(beyond.offset(0, -1, 0))
    if ground.state is CellState.SOLID:
        return "open" if above else "overhang"
    if ground.state is CellState.EMPTY:
        return "gap"
    raise SkillFailure("endgame.arrival_unclassified", f"ground west of the platform reads {ground.state.value}")


async def bridge_west(run: EndgameRun) -> None:
    """Sneak-bridge due west along Z = 0 until ground or a wall; through a wall, staircase up."""
    cfg = run.ecfg
    item = await _block_item(run)
    s, pos = await position(run)
    # line up on Z = 0 at the platform's west edge
    run.keep(await run.m.move.walk_to(Vec3(math.floor(pos.x) - 1.5, pos.y, 0.5), 0.3, sneak=True, allow_outside_ring=True))
    s, pos = await position(run)
    run.keep(await run.m.move.center(feet_block(pos)))
    r = run.keep(await run.m.move.sneak_bridge(Heading.WEST, cfg.bridge_max_blocks, item, stop_at_ground=True))
    if not r.ok:
        raise SkillFailure("endgame.bridge_failed", f"{r.reason}: {r.detail}", partial=bool(run.evidence))
    reached = r.data.get("reached")
    if reached is None:
        raise SkillFailure("endgame.bridge_failed", f"{r.data.get('placed')} blocks bridged without reaching the island", partial=bool(run.evidence))
    if reached == "wall" or not await open_above(run):
        await staircase_west(run)


async def _extend_west(run: EndgameRun) -> bool:
    """Under the island's overhang with void below the next cell: clear the next cell's feet and
    head (the island's underside, in front, never overhead) and sneak-bridge one block into it."""
    item = await _block_item(run)
    s, pos = await position(run)
    here = feet_block(pos)
    front = Heading.WEST.step(here)
    for c in (front.offset(0, 1, 0), front):
        pr = await run.m.blocks.probe(c)
        if pr.state is CellState.SOLID:
            r = run.keep(await run.m.blocks.break_target(c))
            if not r.ok:
                return False
        elif pr.state is not CellState.EMPTY:
            return False
    r = run.keep(await run.m.move.sneak_bridge(Heading.WEST, 1, item, stop_at_ground=False))
    return r.ok


async def staircase_west(run: EndgameRun) -> None:
    """Staircase up toward the west (mining end stone, never breaking overhead) to open sky;
    under an overhang over the void each step is built first (:func:`_build_step`)."""
    cfg = run.ecfg
    retries = 0
    for _ in range(cfg.staircase_max_steps):
        if await open_above(run):
            s, pos = await position(run)
            front = Heading.WEST.step(feet_block(pos))
            f = await run.m.blocks.probe(front)
            h = await run.m.blocks.probe(front.offset(0, 1, 0))
            if f.state is not CellState.SOLID and h.state is not CellState.SOLID:
                return
        if not await dragon_clear(run):
            await run.mc.wait(20)
            continue
        s, pos = await position(run)
        r = run.keep(await run.m.move.staircase_up(feet_block(pos).y + 1, Heading.WEST, max_steps=1))
        if r.ok or r.reason == "motor.target_reached_partial":
            continue
        if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason == "motor.no_support":
            if not await _extend_west(run):
                raise SkillFailure("endgame.staircase_failed", f"no way west under the overhang ({r.detail})", partial=bool(run.evidence))
            continue
        if r.reason in ("motor.no_progress", "motor.blocked"):
            retries += 1
            if retries <= 3:
                continue
        if r.reason == "motor.unbreakable" and await open_above(run):
            return  # a pillar ahead on the surface: the walk in goes round it
        raise SkillFailure("endgame.staircase_failed", f"{r.reason}: {r.detail}", partial=bool(run.evidence))
    if not await open_above(run):
        raise SkillFailure("endgame.staircase_failed", "no open sky after the staircase", partial=bool(run.evidence))


async def _finish(run: EndgameRun, kind: str) -> Outcome:
    s = await walk_into_ring(run)
    s, pos = await position(run)
    run.add_evidence([s.f3_evidence(f"inside the pillar ring at {pos.x:.1f},{pos.z:.1f} ({math.hypot(pos.x, pos.z):.1f} from the centre)")])
    run.data.update({"arrival": kind, "position": (pos.x, pos.y, pos.z)})
    return run.succeeded(f"{kind} arrival; inside the ring {math.hypot(pos.x, pos.z):.0f} blocks from the centre")


# --- skills -----------------------------------------------------------------------------------------------------------

ARRIVAL_TAGS = ("leave_pillar_ring", "unsneaked_move_near_edge")
"""The arrival paths outside the pillar ring (the platform, the bridge along Z = 0, the walk
in): ``gate.end.inside_pillar_ring`` is inactive until the arrival is complete. The walk in
takes measured terrace drops off the island's slopes (a buried platform's staircase ends on
a terrace) by an unsneaked step: ``gate.edge.sneak_near_edge`` may withhold the arrival while
an edge is within its margin (the gates request in docs/modules/skills_endgame.md)."""


class ArrivalParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hitboxes: bool = True


async def _arrival(run: EndgameRun, p: ArrivalParams) -> Outcome:
    await require_dimension(run, Dimension.END)
    s, pos = await position(run)
    plat = run.efacts.platform_center
    if inside_ring(run, pos):
        run.add_evidence([s.f3_evidence("already inside the pillar ring")])
        return run.succeeded("already inside the ring")
    on_platform = math.hypot(pos.x - plat.x, pos.z - plat.z) <= run.efacts.platform_half_width + PLATFORM_TOLERANCE_BLOCKS
    if p.hitboxes:
        await ensure_hitboxes(run)
    await run.m.aim.look_to(Facing(90.0, run.mc.config.end_walk_pitch_deg), tol_deg=3.0, stepping=False)
    kind = await classify(run) if on_platform else "open"
    run.emit(ArrivalClassified, arrival=kind)
    run.add_evidence([s.f3_evidence(f"End arrival at {pos.x:.1f},{pos.y:.1f},{pos.z:.1f}: {kind}")])
    if kind == "gap":
        await bridge_west(run)
    elif kind == "buried":
        await staircase_west(run)
    return await _finish(run, kind)


END_ARRIVAL = EndgameSkill(
    endgame_spec(
        NAME_ARRIVAL,
        "End arrival: read F3 at (100, 49, 0), hitboxes on, camera down; walk, bridge or staircase west into the ring (never pearl)",
        ArrivalParams,
        4800,
        19200,
        tags=ARRIVAL_TAGS,
        phases=("end_arrival",),
        milestones=("end.inside_ring",),
        dimension=Dimension.END,
    ),
    _arrival,
)


async def _bridge(run: EndgameRun, p: object) -> Outcome:
    await require_dimension(run, Dimension.END)
    run.emit(ArrivalClassified, arrival="gap")
    await bridge_west(run)
    return await _finish(run, "gap")


END_BRIDGE_WEST = EndgameSkill(
    endgame_spec(
        NAME_BRIDGE,
        "Gap at the End platform: sneak-bridge due west along Z = 0, camera pitched down, then into the ring",
        None,
        4800,
        19200,
        tags=ARRIVAL_TAGS,
        phases=("end_arrival",),
        milestones=("end.inside_ring",),
        dimension=Dimension.END,
    ),
    _bridge,
)


async def _staircase(run: EndgameRun, p: object) -> Outcome:
    await require_dimension(run, Dimension.END)
    run.emit(ArrivalClassified, arrival="buried")
    await staircase_west(run)
    return await _finish(run, "buried")


END_STAIRCASE_WEST = EndgameSkill(
    endgame_spec(
        NAME_STAIRCASE,
        "Buried End platform: mine a staircase up the west side to open sky, then into the ring",
        None,
        4800,
        19200,
        tags=ARRIVAL_TAGS,
        phases=("end_arrival",),
        milestones=("end.inside_ring",),
        dimension=Dimension.END,
    ),
    _staircase,
)

__all__ = [
    "ArrivalParams",
    "END_ARRIVAL",
    "END_BRIDGE_WEST",
    "END_STAIRCASE_WEST",
    "bridge_west",
    "classify",
    "dragon_clear",
    "end_walk",
    "ensure_hitboxes",
    "inside_ring",
    "staircase_west",
    "walk_into_ring",
]
