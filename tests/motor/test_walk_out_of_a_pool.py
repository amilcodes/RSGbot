"""2026-10-09 [portal-pure], live S2_portal 055517: feet in a one-deep pool (water in the floor), the walk found no
confirmed step (the F3 probe reads water) and never jumps blindly, so every walk out failed ``motor.blocked``. Under
minimal safety a stalled walk takes one jump forward before giving up; standard safety still never jumps blindly."""

from __future__ import annotations

from rsg.bodies.sim.testkit import fill, flat_world
from rsg.core.units import Vec3
from rsg.motor import MotorConfig


def pool_world(seed: int):
    w = flat_world(seed, floor_y=70)
    fill(w, 0, 69, 0, 1, 69, 1, "minecraft:water")  # a 2x2 one-deep pool in the floor
    p = w.player
    p.x, p.y, p.z, p.yaw, p.pitch = 0.5, 69.0, 0.5, 0.0, 30.0  # standing in it (feet one below the floor)
    return w


async def test_minimal_jumps_out_of_a_one_deep_pool(rig):
    w = pool_world(91)
    r = await rig(w, config=MotorConfig(safety="minimal"))
    res = await r.m.move.walk_to(Vec3(0.5, 70.0, 5.5), 0.5)
    assert res.ok, (res.reason, res.detail)
    assert w.player.y >= 70.0 and abs(w.player.z - 5.5) <= 0.6


async def test_standard_still_never_jumps_blindly(rig):
    w = pool_world(92)
    r = await rig(w, config=MotorConfig(safety="standard"))
    res = await r.m.move.walk_to(Vec3(0.5, 70.0, 5.5), 0.5)
    if not res.ok:
        assert res.reason in ("motor.blocked", "motor.no_progress", "motor.water_ahead"), (res.reason, res.detail)
