"""``overworld.walk_to`` side-steps around a blocked walk (live W1 2026-10-06: the arbiter re-issued
the same blocked walk 13 times at one spot; the skill had no detour)."""

from __future__ import annotations

from rsg.bodies.sim.testkit import fill, flat_world
from rsg.core.outcome import OutcomeStatus
from rsg.skills.overworld.walk import WALK_TO


async def test_a_short_wall_is_walked_around(make_harness, run_skill):
    w = flat_world(seed=9, half=40, walk_inertia=True)
    fill(w, -1, 70, 3, 1, 71, 3, "minecraft:stone")  # a 3-wide, 2-high wall across the path
    h = await make_harness(w)
    out = await run_skill(h, WALK_TO, {"x": 0.5, "z": 8.5, "tol": 0.6})
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert "detours 1" in out.detail or "detours 2" in out.detail, out.detail
    p = h.world.player
    assert abs(p.x - 0.5) <= 0.7 and abs(p.z - 8.5) <= 0.7


async def test_a_long_wall_still_fails_blocked_after_two_detours(make_harness, run_skill):
    w = flat_world(seed=9, half=40, walk_inertia=True)
    fill(w, -20, 70, 3, 20, 71, 3, "minecraft:stone")
    h = await make_harness(w)
    out = await run_skill(h, WALK_TO, {"x": 0.5, "z": 8.5, "tol": 0.6})
    assert out.status is not OutcomeStatus.SUCCEEDED
    assert out.reason == "motor.blocked"
    assert abs(h.world.player.z - 2.5) <= 1.0  # back at the wall: the detours end, nothing loops
