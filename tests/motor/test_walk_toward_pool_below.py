"""2026-10-09 [portal-pure], live S2_portal (attempt 044242): the pool lay 4 blocks below the bank the player stood on,
10 blocks out. The pixel hazard reading puts lava on a plane 1 block above the feet (a lower bound of its distance),
so the pool read 1-2 blocks ahead and every walk toward it (goto the lava, walk_bearing) stopped at once with
``motor.lava_ahead``. Under minimal safety a pixel estimate the F3 fluid line explains (it read lava farther along that
bearing, lower down) is no lava there: the walk goes on, and lava the F3 line read within the stopping distance still
stops it. Standard safety keeps the 2-block margin on every sighting."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills_overworld"))

from test_portal_pixel_hazards import pixel_hazards  # noqa: E402

from rsg.bodies.sim.testkit import fill, flat_world  # noqa: E402
from rsg.core.units import Vec3  # noqa: E402
from rsg.motor import MotorConfig  # noqa: E402


def bank_world(seed: int):
    """A 5x4 pool flush with the ground (lava at Y 68), a bank 3 blocks up from z -1 with steps down at z -2 and -3,
    the player on the bank at (0.5, 72, 0.5) facing the pool (north)."""
    w = flat_world(seed, floor_y=69, half=16, clear=14)
    fill(w, -16, 69, -1, 16, 71, 16, "minecraft:stone")
    fill(w, -16, 69, -2, 16, 70, -2, "minecraft:stone")
    fill(w, -16, 69, -3, 16, 69, -3, "minecraft:stone")
    fill(w, -2, 67, -11, 2, 68, -8, "minecraft:lava")
    p = w.player
    p.x, p.y, p.z, p.yaw, p.pitch = 0.5, 72.0, 0.5, 180.0, 27.0
    return w


async def _walk(rig, safety: str):
    w = bank_world(71)
    r = await rig(w, config=MotorConfig(safety=safety))
    # the live sighting this was written for: the pool's lower layer, seen beside the F3-verified surface, lands on the
    # raised plane 1 b ahead (70ab826 measured both layers in the shared emulation, and the standard walk then went
    # down the bank: the sighting this test is about was gone, not the margin)
    pixel_hazards(r.mc.body, raised=True, measured_layers=0)
    # the F3 line has read the pool once (find_lava / a look at it): its near row
    s = await r.mc.snap()
    from rsg.motor.geometry import facing_toward

    goal = facing_toward(r.mc.eye(s.position), Vec3(0.5, 68.85, -7.5), s.facing.yaw)
    assert (await r.m.aim.look_to(goal, tol_deg=0.5, stepping=None)).ok
    from rsg.motor.hazards import memory

    memory(r.mc).observe(r.mc, await r.mc.snap())
    res = await r.m.move.walk_to(Vec3(0.5, 69.0, -5.5), 0.5)
    return w, res


async def test_minimal_walks_down_the_bank_to_the_pool(rig):
    w, res = await _walk(rig, "minimal")
    assert res.ok, (res.reason, res.detail)
    p = w.player
    assert abs(p.z + 5.5) <= 0.6 and p.alive and p.health == 20.0  # two blocks from the pool's near row, unhurt


async def test_minimal_still_stops_short_of_lava_on_the_path(rig):
    w = bank_world(72)
    r = await rig(w, config=MotorConfig(safety="minimal"))
    pixel_hazards(r.mc.body, raised=True)
    res = await r.m.move.walk_to(Vec3(0.5, 69.0, -9.5), 0.3)  # the goal is inside the pool
    assert not res.ok and res.reason == "motor.lava_ahead", (res.reason, res.detail)
    p = w.player
    assert p.alive and p.health == 20.0 and p.z > -7.0  # stopped before the pool's near row (z -8)


async def test_standard_keeps_its_margin_on_the_sighting(rig):
    w, res = await _walk(rig, "standard")
    assert not res.ok and res.reason == "motor.lava_ahead"
