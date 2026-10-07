"""Gait regression on seeded courses (requests.md 14:58: "constant crouching and jumping").

Simulator with vanilla walking inertia and the pixel body's view-limited hazard reading
(:func:`test_hazard_coverage.view_limited`): on flat ground the walk keeps >= 3.5 blocks per IGT
second without a single sneak or jump; on mixed courses (grass, a 1-high plateau, a 1-deep ditch,
a pond and a 4-deep pit beside the path) every jump is a real 1-high step, nobody falls more than
two blocks and nobody enters the water. Scored from simulator ground truth (:mod:`gaitcourse`).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gaitcourse import GaitProbe, build_course  # noqa: E402
from test_hazard_coverage import view_limited  # noqa: E402

from rsg.bodies.sim.testkit import flat_world  # noqa: E402


@pytest.mark.parametrize("seed", [100, 101, 102])
async def test_flat_ground_walks_fast_without_sneaking_or_jumping(rig, seed):
    w = flat_world(seed=seed, half=40, walk_inertia=True)
    w.player.yaw = (seed * 71) % 360 - 180.0
    target = (0.5 + (seed % 5) - 2, 24.5)
    r = await rig(w)
    view_limited(r)
    probe = GaitProbe(w, target).install()
    res = await r.m.move.walk_to(target, 0.5)
    rep = probe.report()
    assert res.ok, res
    assert rep["bps_igt"] >= 3.5, rep
    assert rep["sneak_toggles"] == 0 and rep["jumps"] == 0, rep
    gm = res.data["gait_metrics"]
    assert gm["stops"] == 0 and gm["glances"] == 0, gm


@pytest.mark.parametrize("seed", [103, 104, 106])
async def test_mixed_course_jumps_only_real_steps_and_never_falls_or_swims(rig, seed):
    c = build_course(seed)
    r = await rig(c.world)
    view_limited(r)
    probe = GaitProbe(c.world, c.target).install()
    res = await r.m.move.walk_to(c.target, 0.5)
    rep = probe.report()
    assert res.ok, (res, c.features)
    assert rep["jumps"] >= 1 and rep["false_jumps"] == 0, rep
    assert rep["falls_gt2"] == 0 and rep["water_entries"] == 0, rep
    gm = res.data["gait_metrics"]
    assert gm["step_jumps"] == gm["jumps"], gm


async def test_every_walk_publishes_one_gait_report(rig):
    """The micro-bench scores gait from these events (rsg.live.bench.gait_from_events)."""
    w = flat_world(seed=7, half=40, walk_inertia=True)
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 10.5), 0.5)
    assert res.ok
    res2 = await r.m.move.walk_to((40.5, 60.5), 0.5, max_ticks=5)
    assert not res2.ok
    reps = [e for e in r.h.sink.events if getattr(e, "kind", None) == "gait_report"]
    assert [x.ok for x in reps] == [True, False] and reps[1].reason == res2.reason
    assert reps[0].metrics["blocks"] > 9.0 and reps[0].metrics["bps_igt"] > 3.5 and reps[0].target == (0.5, 10.5)


async def test_a_corner_step_beside_a_wall_is_not_jumped_at_again_and_again(rig):
    """Live W1 2026-10-06 (validation trial 1): a 1-high block diagonally ahead of a 2-high wall drew
    61 jumps. A step must lie in the cells the hitbox sweeps, and a jump that leaves the feet where they
    were marks the block as no step."""
    from rsg.bodies.sim.testkit import fill

    w = flat_world(seed=9, half=40, walk_inertia=True)
    fill(w, -4, 70, 3, 4, 71, 3, "minecraft:stone")  # a 2-high wall across the path
    fill(w, -4, 70, 2, -1, 70, 2, "minecraft:stone")  # a 1-high ledge on its left, beside the path
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 8.5), 0.5)
    assert not res.ok and res.reason == "motor.blocked"
    gm = res.data["gait_metrics"]
    assert gm["jumps"] <= 1, gm


async def test_a_step_without_headroom_is_judged_once_and_remembered_across_walks(rig):
    """Live W1 2026-10-06 (v5 trial 2): a 1-high block with no headroom above it drew 5 jumps per walk
    in 13 walks in a row. The next jump came before the last one was judged, so the step was never
    marked; and every skill call has its own MotorContext. Now a jump is judged before the next one
    and the failed step is kept in the run's shared set (ctx.extras["motor.failed_steps"])."""
    from rsg.bodies.sim.testkit import fill
    w = flat_world(seed=9, half=40, walk_inertia=True)
    fill(w, -4, 70, 3, 4, 70, 3, "minecraft:stone")  # a 1-high step across the path ...
    fill(w, -4, 72, 3, 4, 72, 4, "minecraft:stone")  # ... with a ceiling over it at head height
    fill(w, -4, 71, 4, 4, 71, 4, "minecraft:stone")  # and a wall behind it
    r = await rig(w)
    shared: set = set()
    r.ctx.extras["motor.failed_steps"] = shared
    res = await r.m.move.walk_to((0.5, 8.5), 0.5)
    assert not res.ok and res.reason == "motor.blocked"
    gm = res.data["gait_metrics"]
    assert gm["jumps"] <= 2 and gm["failed_jumps"] >= 1, gm
    assert shared
    from rsg.motor import Motor

    m2 = Motor(r.ctx)  # the next skill call: a new MotorContext over the same run
    res2 = await m2.move.walk_to((0.5, 8.5), 0.5)
    assert res2.data["gait_metrics"]["jumps"] == 0, res2.data["gait_metrics"]


async def test_one_fast_frame_without_a_position_does_not_end_the_walk(rig):
    """Live W1 2026-10-06: 10 of 70 walks ended motor.f3_unreadable on a single fast motor frame
    whose position line was unreadable. The walk reads again (full path) before it gives up."""
    w = flat_world(seed=9, half=40, walk_inertia=True)
    r = await rig(w)
    mc = r.m.mc
    real = mc.snap_motor
    calls = {"n": 0}

    class _NoPosition:
        def __init__(self, s):
            self._s = s

        def __getattr__(self, k):
            return getattr(self._s, k)

        position = None

    async def flaky(*need):
        calls["n"] += 1
        s = await real(*need)
        return _NoPosition(s) if calls["n"] == 3 else s

    mc.snap_motor = flaky
    res = await r.m.move.walk_to((0.5, 10.5), 0.5)
    assert calls["n"] > 3 and res.ok, res
