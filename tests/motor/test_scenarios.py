"""Primitives on the body_sim scenario library (practice scenarios for the B3 primitive build).

* end_arrival_gap: walk to the platform edge (stops at the void), sneak-bridge west along
  z = 0 until the island (or its overhang) is reached, never falling;
* stronghold_dig_site: throw an eye and align on it with move-pause-check; the F3 yaw
  points at the stronghold within a fifth of a degree;
* lava_pool_portal_site: walking into the pool is stopped at the lava margin.
"""

import math

import pytest

from rsg.bodies.sim import SimConfig
from rsg.core.bodylock import Priority
from rsg.core.outcome import Issuer, SkillCall
from rsg.motor import Motor


async def _rig(scenario, seed, config=None, **params):
    from rsg.bodies.sim import SimHarness

    h = await SimHarness.create(scenario, seed=seed, config=config, **params)
    call = SkillCall(skill="test.scenario", tick_budget=100_000, issued_by=Issuer.TEST, stage_epoch=0)
    ctx, _ = await h.context(call, Priority.SKILL)
    return h, Motor(ctx)


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
async def test_end_arrival_gap_bridge(seed):
    h, m = await _rig("end_arrival_gap", seed)
    p = h.world.player
    x0 = p.x
    r = await m.move.walk_to((p.x - 10.0, p.z), 0.3)
    assert not r.ok and r.reason == "motor.void_ahead"  # stopped at the platform edge
    r = await m.move.sneak_bridge("west", 60, "minecraft:cobblestone")
    assert r.ok, r
    assert r.data["reached"] in ("ground", "wall")
    gap = h.world.scenario_meta["arrival"]["gap"]
    assert r.data["placed"] >= gap - 2
    assert p.alive and p.y == 49.0 and abs(p.z - 0.5) < 0.5 and p.x < x0 - gap + 2
    assert not h.truth.deaths
    assert p.pitch > 0  # camera pitched down the whole time on the bridge


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_stronghold_dig_site_eye_alignment(seed):
    h, m = await _rig("stronghold_dig_site", seed, config=SimConfig(seed=seed, fov=30.0, natural_spawning=False, look_noise_deg=0.05))
    w = h.world
    r = await m.items.throw("minecraft:ender_eye")
    assert r.ok, r
    r = await m.aim.align_on_eye()
    assert r.ok, r
    tx, tz = w.scenario_meta["target"]
    fx, _, fz = r.data["thrown_from"]
    true = math.degrees(math.atan2(-(tx - fx), tz - fz))
    assert abs(math.remainder(r.data["yaw"] - true, 360.0)) < 0.2
    assert not h.clock.paused and h.clock.pause_count > 0


@pytest.mark.parametrize("seed", [1, 2])
async def test_lava_pool_portal_site_walk_stops_at_the_margin(seed):
    h, m = await _rig("lava_pool_portal_site", seed)
    w = h.world
    p = w.player
    s = await m.mc.snap()
    lava = [hz for hz in (s.hazards or ()) if hz.kind.value == "lava" and hz.position is not None]
    assert lava, "the scenario faces its lava pool"
    target = min(lava, key=lambda hz: hz.distance_est or 1e9).position
    r = await m.move.walk_to((target.x, target.z), 0.3)
    assert not r.ok and r.reason == "motor.lava_ahead"
    assert p.fire_ticks == 0 and p.health == 20.0 and p.alive


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_end_arrival_bridge_never_looks_up_to_the_horizon(seed):
    """gate.end.camera_down_while_moving / gate.enderman.never_look_at_head: every look the
    bridge makes toward the island (including the wall probes of the next cell) stays below
    the horizon."""
    h, m = await _rig("end_arrival_gap", seed)
    p = h.world.player
    pitches = []
    body = m.mc.body
    original = body.look

    async def look(*a, **kw):
        res = await original(*a, **kw)
        pitches.append(p.pitch)
        return res

    body.look = look
    await m.move.walk_to((p.x - 10.0, p.z), 0.3)
    r = await m.move.sneak_bridge("west", 60, "minecraft:cobblestone")
    assert r.ok, r
    assert pitches and min(pitches) > 0.0, min(pitches)
