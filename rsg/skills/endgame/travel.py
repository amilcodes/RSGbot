"""Overland travel for the stronghold hunt: hundreds of blocks of trees, hills and water.

:func:`travel_overland` walks toward a target in segments with the motor's ``walk_to``
(F3-guided, sneaks near edges, stops before lava, voids and deep drops) and handles what
stops it:

* a tree, a wall or a step in the way (``motor.blocked`` / ``motor.no_progress``):
  :func:`clear_ahead` looks at the cells in front: a solid cell at feet height (a step, a
  hillside) is climbed with a one-cell motor staircase step (it clears the cells above the
  step and jumps), so hills are climbed rather than tunnelled into; trunks and leaves (never
  climbed: a canopy is surrounded by drops) and anything at head height only are cut with a
  one-cell 1x2 tunnel
  (``motor.tunnel(width=1, trench=False)``; the plain cut is gated only in the Nether, and
  this traveller refuses to run there);
* a drop ahead: taken only when the planning fall damage (fact formula, rounded up) is
  within ``travel_drop_hp_budget`` and health stays above the retreat threshold; otherwise a
  side detour;
* lava or a void ahead: a side detour, never a blind step;
* damage, a fall or death: the travel stops with the motor's reason.

Every leg is verified by the F3 position; the result carries the last F3 evidence.
"""

from __future__ import annotations

import math
from typing import Awaitable, Callable

from rsg.core.units import Dimension, Vec3, wrap_degrees, yaw_to
from rsg.motor import MotorResult
from rsg.motor.context import F3
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot, keep

from .base import EndgameRun, SkillFailure

Check = Callable[[Snapshot], Awaitable[None]]

_BLOCKED = ("motor.blocked", "motor.no_progress")
_FATAL = ("core.death", "motor.took_damage", "motor.fell")
_DETOUR = ("motor.lava_ahead", "motor.void_ahead", "motor.drop_ahead", "motor.no_support", "motor.lava_exposed", "motor.target_occluded", "motor.unbreakable", "motor.cell_refilled", "motor.break_timeout")


async def _pos(run: EndgameRun) -> tuple[Snapshot, Vec3]:
    s = await run.snap(F3)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(run.evidence))
    return s, s.position


TREE_SUFFIXES = ("_log", "_leaves", "_wood", "_stem", "_hyphae")


def _is_tree(block_id: str | None) -> bool:
    """Trunks and leaves are cut through, never climbed (a canopy is surrounded by drops)."""
    return block_id is not None and block_id.endswith(TREE_SUFFIXES)


async def clear_ahead(run: EndgameRun, yaw: float) -> bool:
    """Get past what blocks the walk along ``yaw``: climb a one-block step or cut a 1x2 hole.

    Returns True when the player moved one cell forward (or up). Never breaks the block
    underfoot or overhead (the motor primitives refuse it) and stops on exposed lava.
    """
    s, pos = await _pos(run)
    if s.dimension is Dimension.NETHER:
        return False  # the plain 1x2 cut is gated in the Nether (gate.nether.walled_crossings)
    here = feet_block(pos)
    h = Heading.from_yaw(yaw)
    front = h.step(here)
    feet_probe = await run.m.blocks.probe(front)
    if feet_probe.state is CellState.UNKNOWN:
        return False
    if feet_probe.state is CellState.FLUID and feet_probe.block_id and "lava" in feet_probe.block_id:
        return False
    if feet_probe.state is CellState.SOLID and not _is_tree(feet_probe.block_id):
        # a step or a hillside: climb it (a one-cell staircase step clears the cells above the
        # step and jumps); never tunnel level into a hill, which leads underground
        r = run.keep(await run.m.move.staircase_up(here.y + 1, h, max_steps=1))
        if r.ok:
            return True
        if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        return False
    r = run.keep(await run.m.move.tunnel(h, 1, width=1, trench=False))
    if r.ok:
        return True
    return False


async def travel_overland(
    run: EndgameRun,
    target: Vec3 | tuple[float, float],
    *,
    tol: float = 1.5,
    check: Check | None = None,
    max_legs: int | None = None,
) -> MotorResult:
    """Walk to the (x, z) of ``target`` across terrain; see the module docstring.

    ``check(snapshot)`` runs before each leg and may raise :class:`SkillFailure`.
    Raises ``SkillFailure("endgame.travel_failed")`` when the target cannot be reached.
    """
    cfg = run.ecfg
    tx, tz = (target.x, target.z) if isinstance(target, Vec3) else (float(target[0]), float(target[1]))
    goal_xz = Vec3(tx, 0.0, tz)
    detours = 0
    clears = 0
    best = math.inf
    since_best = 0
    last: MotorResult | None = None
    legs = max_legs if max_legs is not None else cfg.travel_max_legs
    for _ in range(legs):
        s, pos = await _pos(run)
        if check is not None:
            await check(s)
        dist = pos.horizontal_distance(goal_xz)
        if dist <= tol:
            return MotorResult.success(keep([s.f3_evidence(f"arrived {dist:.2f} from {tx:.1f},{tz:.1f}")]), data={"position": (pos.x, pos.y, pos.z), "detours": detours, "clears": clears})
        if dist < best - 2.0:
            best, since_best = dist, 0
        else:
            since_best += 1
            if since_best > 40:
                break
        seg = cfg.travel_segment_blocks
        if dist > seg:
            k = seg / dist
            goal = Vec3(pos.x + (tx - pos.x) * k, pos.y, pos.z + (tz - pos.z) * k)
            seg_tol = 1.0
        else:
            goal, seg_tol = Vec3(tx, pos.y, tz), tol
        r = await run.m.move.walk_to(goal, seg_tol)
        run.keep(r)
        last = r
        if r.ok:
            continue
        if r.reason in _FATAL:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        heading = yaw_to(pos, goal) if pos.horizontal_distance(goal) > 1e-6 else 0.0
        if r.reason in _BLOCKED and clears < cfg.travel_max_clears:
            clears += 1
            s2, p2 = await _pos(run)
            if await clear_ahead(run, yaw_to(p2, goal) if p2.horizontal_distance(goal) > 1e-6 else heading):
                continue
        if r.reason == "motor.drop_ahead":
            depth = r.data.get("depth")
            health = (await run.snap()).health
            if isinstance(depth, (int, float)) and health is not None:
                dmg = run.efacts.fall_damage(float(depth))
                if dmg <= cfg.travel_drop_hp_budget and health - dmg > run.risk.retreat_health_hp:
                    r2 = run.keep(await run.m.move.walk_to(goal, seg_tol, allow_drop=True, sneak=False))
                    if r2.ok or r2.reason not in _FATAL:
                        continue
                    raise SkillFailure.from_motor(r2, partial=bool(run.evidence))
        if r.reason not in _BLOCKED and r.reason not in _DETOUR:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if detours >= cfg.travel_max_detours:
            break
        detours += 1
        side = 90.0 if detours % 2 else -90.0
        d = cfg.travel_detour_blocks * (1 + (detours - 1) // 2)
        y = math.radians(wrap_degrees(heading + side))
        s, pos = await _pos(run)
        aside = Vec3(pos.x - math.sin(y) * d, pos.y, pos.z + math.cos(y) * d)
        r3 = run.keep(await run.m.move.walk_to(aside, 1.0))
        if not r3.ok and r3.reason in _FATAL:
            raise SkillFailure.from_motor(r3, partial=bool(run.evidence))
    s, pos = await _pos(run)
    raise SkillFailure(
        "endgame.travel_failed",
        f"stopped {pos.horizontal_distance(goal_xz):.0f} blocks from {tx:.0f},{tz:.0f}" + (f" ({last.reason})" if last else ""),
        partial=bool(run.evidence),
        data={"position": (pos.x, pos.y, pos.z), "remaining": pos.horizontal_distance(goal_xz)},
    )


__all__ = ["clear_ahead", "travel_overland"]
