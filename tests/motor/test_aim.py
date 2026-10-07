"""Aiming on SimBody: look_to under mouse noise, eye alignment, aiming at detections, sweeps."""

import math

import pytest

from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import flat_world, give, set_block
from rsg.core.observation import Detection
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.core.units import BlockPos, Facing
from rsg.motor import entities_rendered


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("tier", [TimingTier.PAUSE, TimingTier.REALTIME])
async def test_look_to_converges_under_mouse_noise(rig, seed, tier):
    r = await rig(flat_world(seed=seed, look_noise_deg=0.4), tier=tier)
    target = Facing((seed * 73) % 360 - 180, -40 + seed * 15)
    res = await r.m.aim.look_to(target, tol_deg=0.3)
    assert res.ok, res
    p = r.player
    assert abs(math.remainder(p.yaw - target.yaw, 360)) <= 0.35 and abs(p.pitch - target.pitch) <= 0.35
    assert all(e.provenance is Provenance.SIM for e in res.evidence)
    assert not r.h.clock.paused
    if tier is TimingTier.PAUSE:
        assert r.h.clock.pause_count >= 1
    else:
        assert r.h.clock.pause_count == 0


async def test_look_at_point_and_f3_hidden(rig):
    w = flat_world(seed=1)
    r = await rig(w)
    res = await r.m.aim.look_at_point(BlockPos(3, 69, 3).center())
    assert res.ok
    w.client.f3 = False  # overlay hidden: no closed loop is possible
    res = await r.m.aim.look_to(Facing(0, 0))
    assert not res.ok and res.reason == "motor.f3_unreadable"


def _true_bearing(w):
    sh = w.profile.nearest_stronghold(w.player.x, w.player.z)
    tx, tz = sh.chunk[0] * 16 + 8, sh.chunk[1] * 16 + 8
    return math.degrees(math.atan2(-(tx - w.player.x), tz - w.player.z))


@pytest.mark.parametrize("seed", [1, 2, 3, 6])
async def test_align_on_eye_reads_the_bearing_to_a_tenth_of_a_degree(rig, seed):
    w = flat_world(seed=seed, fov=30.0, look_noise_deg=0.05)
    give(w, ("minecraft:ender_eye", 2))
    r = await rig(w)
    t = await r.m.items.throw("minecraft:ender_eye")
    assert t.ok and t.data["throw_id"] == 1
    res = await r.m.aim.align_on_eye()
    assert res.ok, res
    err = abs(math.remainder(res.data["yaw"] - _true_bearing(w), 360))
    assert err < 0.15
    assert 0 < res.data["error_deg"] < 0.1
    assert res.data["thrown_from"] is not None and res.data["fov_verified"] is False
    assert r.h.clock.pause_count >= 1 and not r.h.clock.paused


async def test_align_on_eye_without_a_throw(rig):
    r = await rig(flat_world(seed=1, fov=30.0))
    res = await r.m.aim.align_on_eye()
    assert not res.ok and res.reason == "motor.eye_not_tracked"


async def test_aim_at_a_block_detection_puts_the_crosshair_on_it(rig):
    w = flat_world(seed=2)
    set_block(w, 4, 70, 6, "minecraft:gold_block")
    r = await rig(w)
    s = await r.mc.snap()
    det = next(d for d in s.detections if d.cls == "block.minecraft.gold_block")
    res = await r.m.aim.aim_at_detection(det, tol_px=2.0)
    assert res.ok, res
    assert res.data["mode"] == "angles"  # SimBody has no aim_at_screen
    s = await r.mc.snap()
    assert s.targeted_block == BlockPos(4, 70, 6)


async def test_aim_at_an_enderman_is_refused(rig):
    r = await rig(flat_world(seed=2))
    det = Detection(cls="entity.minecraft.enderman", yaw_offset_deg=10.0, pitch_offset_deg=-5.0, confidence=1.0, track_id=7)
    res = await r.m.aim.aim_at_detection(det)
    assert not res.ok and res.reason == "motor.refused_enderman_look"


async def test_aim_at_a_vanished_detection(rig):
    r = await rig(flat_world(seed=2))
    det = Detection(cls="entity.minecraft.zombie", yaw_offset_deg=10.0, pitch_offset_deg=0.0, confidence=1.0, track_id=999)
    res = await r.m.aim.aim_at_detection(det)
    assert not res.ok and res.reason == "motor.target_not_visible"


async def test_sweep_finds_the_bearing_of_an_entity_cluster(rig):
    w = flat_world(seed=3, fov=30.0)
    for i in range(6):
        w.drop_item(w.player.dim, (9.5 + i * 0.4, 70.2, 0.5 + (i % 2) * 0.4), SimStack("minecraft:cobblestone", 1), pickup_delay=10_000)
    r = await rig(w)
    res = await r.m.look.sweep(entities_rendered, step_deg=10.0, fov=None, pitch=0.0)
    assert res.ok, res
    assert abs(math.remainder(res.data["peak_yaw"] - (-90.0), 360)) <= 25.0  # the items lie east (+X)
    assert len(res.data["samples"]) == 36
    assert r.h.clock.pause_count >= 30 and not r.h.clock.paused


async def test_sweep_without_signal(rig):
    w = flat_world(seed=3)
    w.client.f3 = False
    r = await rig(w)
    res = await r.m.look.sweep(entities_rendered, step_deg=90.0, fov=None)
    assert not res.ok and res.reason == "motor.f3_unreadable"


def _lagging_reads(body):
    """The first capture after each turn returns the frame from before the turn (live background mode
    2026-10-07: the mod's frame export lags the look event; the proportional loop then re-commanded the
    same correction and pitch oscillated +-28 deg for 14 steps without converging)."""
    state = {"last": None, "stale": False}
    capture, look = body.capture, body.look

    async def lagging_capture(*a, **k):
        if state["stale"] and state["last"] is not None:
            state["stale"] = False
            return state["last"]
        state["last"] = await capture(*a, **k)
        return state["last"]

    async def turning_look(*a, **k):
        r = await look(*a, **k)
        state["stale"] = True
        return r

    body.capture, body.look = lagging_capture, turning_look


@pytest.mark.parametrize("target", [Facing(20.0, 70.0), Facing(-30.0, 31.0), Facing(10.0, -45.0)])
async def test_look_to_converges_when_the_first_read_after_a_turn_is_stale(rig, target):
    w = flat_world(seed=1)
    r = await rig(w)
    _lagging_reads(r.mc.body)
    res = await r.m.aim.look_to(target, tol_deg=0.5)
    assert res.ok, res
    assert abs(r.player.pitch - target.pitch) <= 0.6
