"""``overworld.walk_to``: walk to a surface position given by its (x, z) coordinates.

The plain walk (``rsg.motor`` ``walk_to``: continuous gait, F3-confirmed floor, sneak only near a
confirmed edge, jumps only onto a confirmed 1-high step) as a skill, so a directive can ask for it:
the micro-bench's gait task W1 ("walk 20-30 blocks over mixed terrain") and any plan step that
names a coordinate. No digging. A walk the motor reports ``motor.blocked`` (a wall, a trunk, a
step the jump could not climb) gets up to ``MAX_DETOURS`` side-steps of ``DETOUR_BLOCKS`` blocks to
the left, then the right of the heading before the target is tried again (live W1 2026-10-06: the
arbiter re-issued the same blocked walk 13 times at one spot); other failures end the skill with
the motor's reason (the gather / approach skills own the dig-through fallbacks).
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Vec3
from rsg.skills.survival.base import SkillFailure

from .base import FieldRun, FieldSkill, field_spec

NAME = "overworld.walk_to"
MAX_DETOURS = 2
DETOUR_BLOCKS = 3.0


class WalkParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x: float | None = None
    z: float | None = None
    tol: float = Field(0.6, ge=0.2, le=3.0)


async def _walk(run: FieldRun, p: WalkParams) -> Outcome:
    await run.require_overworld()
    if p.x is None or p.z is None:
        raise SkillFailure("overworld.no_target", "overworld.walk_to needs x and z")
    goal = Vec3(p.x, 0.0, p.z)
    # R2 (commander.resumable_skills; None otherwise): a re-issued walk to the same goal resumes its request: the
    # detours an earlier attempt tried are kept, so the next side-step alternates instead of repeating them
    req = await run.open_request(x=p.x, z=p.z)
    tried: list[tuple[float, float]] = req.state.setdefault("walk.detours", []) if req is not None else []
    start_d = _flat_dist(run, goal)
    r = await run.m.move.walk_to(goal, p.tol)
    run.keep(r)
    gm = dict((r.data or {}).get("gait_metrics") or {})
    detours: list[tuple[float, float]] = []
    sides = [90.0, -90.0]
    while not r.ok and r.reason == "motor.blocked" and len(detours) < MAX_DETOURS:
        _, here = await run.feet()
        heading = math.degrees(math.atan2(-(goal.x - here.x), goal.z - here.z))  # Minecraft yaw toward the goal
        side = sides[(len(detours) + len(tried)) % 2]
        y = math.radians(heading + side)
        wp = (here.x - math.sin(y) * DETOUR_BLOCKS, here.z + math.cos(y) * DETOUR_BLOCKS)
        detours.append(wp)
        run.trace(f"blocked at {here.x:.1f},{here.z:.1f}: side-step {'left' if side > 0 else 'right'} to {wp[0]:.1f},{wp[1]:.1f}")
        d = await run.m.move.walk_to(Vec3(wp[0], 0.0, wp[1]), 1.0)
        run.keep(d)
        if not d.ok and d.reason != "motor.blocked":
            r = d
            break
        r = await run.m.move.walk_to(goal, p.tol)
        run.keep(r)
        gm = dict((r.data or {}).get("gait_metrics") or {})
    run.data.update({"target": (p.x, p.z), "gait": gm, "detours": detours})
    if req is not None:
        tried.extend(detours)
    if run.receipt is not None:
        # R1: the route (R6 layer L2 reads it) and what is left of the walk
        end_d = _flat_dist(run, goal)
        if start_d is not None and end_d is not None:
            run.receipt.route((goal.x, 0.0, goal.z), start_d, end_d, r.ok, "" if r.ok else r.reason)
            run.receipt.set("left_b", round(end_d, 1), "b")
        if detours:
            run.receipt.set("detours", len(detours))
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    return run.succeeded(
        f"within {p.tol:g} of ({p.x:.1f}, {p.z:.1f}): {gm.get('blocks')} blocks at {gm.get('bps_igt')} b/s IGT, "
        f"sneak toggles {gm.get('sneak_toggles')}, jumps {gm.get('jumps')} ({gm.get('step_jumps')} onto confirmed steps), stops {gm.get('stops')}, detours {len(detours)}"
    )


def _flat_dist(run: FieldRun, goal: Vec3) -> float | None:
    """Horizontal distance from the last F3 position to the goal (no capture; None when unknown)."""
    last = run.mc.last
    pos = last.position if last is not None else None
    return None if pos is None else math.hypot(goal.x - pos.x, goal.z - pos.z)


WALK_TO = FieldSkill(
    field_spec(NAME, "Walk to a surface (x, z) with the continuous gait (no digging, no detours)", WalkParams, 1200, 2400, risk=RiskClass.LOW),
    _walk,
)

__all__ = ["NAME", "WALK_TO", "WalkParams"]
