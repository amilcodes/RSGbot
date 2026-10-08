"""Reflex failure paths: retreats never walk into what was behind the camera, the shooter
retreat uses dead reckoning, the cornered-creeper shield never fires the main hand's item,
and the water-bucket window comes from facts and holds on long falls."""

import pytest

from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
from rsg.core.bodylock import Priority
from rsg.core.outcome import Issuer, OutcomeStatus, SkillCall
from rsg.core.ruleset import TimingTier
from rsg.core.skill import run_skill_call
from rsg.core.units import Dimension
from rsg.motor import get_reflex, run_primitive
from rsg.motor.geometry import nearest
from rsg.motor.reflexes.skills import CREEPER, _shield_toward, break_line_of_sight, retreat


async def _run(rig, w, name, *, tier=TimingTier.REALTIME, budget=None):
    r = await rig(w, tier=tier)
    reflex = get_reflex(name)
    call = SkillCall(skill=name, tick_budget=budget or reflex.spec.default_tick_budget, issued_by=Issuer.REFLEX, stage_epoch=0)
    ctx, lease = await r.h.context(call, Priority.REFLEX)
    out = await run_skill_call(reflex, ctx)
    return r, out


def _lava_behind(w):
    # facing south (+z); a lava strip in the floor 1.5 blocks behind the feet at z 0.5
    fill(w, 0, 69, -3, 0, 69, -2, "minecraft:lava")


async def test_retreat_and_eat_never_backs_into_lava_behind(rig):
    w = flat_world(seed=21, half=30)
    give(w, ("minecraft:bread", 3))
    w.player.hunger = 10
    _lava_behind(w)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)  # looking at the zombie, horizon pitch
    w.spawn_mob("zombie", w.player.dim, (0.5, 70.0, 4.5))
    r, out = await _run(rig, w, "reflex.retreat_and_eat", budget=400)
    p = w.player
    assert p.alive and p.fire_ticks == 0, (p.x, p.z, p.fire_ticks)
    assert p.z > -1.0  # never stepped onto the lava cells
    if out.status is OutcomeStatus.SUCCEEDED:
        assert p.fire_ticks == 0


@pytest.mark.parametrize("tier", [TimingTier.REALTIME, TimingTier.PAUSE])
async def test_retreat_turns_and_reassesses_before_moving(rig, tier):
    w = flat_world(seed=22, half=30)
    _lava_behind(w)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    r = await rig(w, tier=tier)
    s, moved = await retreat(r.mc, 180.0, 20)  # straight toward the unseen lava
    p = w.player
    assert p.fire_ticks == 0 and p.z > -1.0
    assert moved > 0.3  # it found a sideways heading instead
    assert p.pitch >= r.mc.config.walk_pitch_deg - 5.0  # turned with the camera pitched down


async def test_retreat_in_the_end_keeps_the_camera_down(rig):
    w = flat_world(seed=23, half=30, dim=Dimension.END, floor="minecraft:end_stone")
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    r = await rig(w)
    pitches = []
    original = r.mc.move

    async def record(keys, ticks):
        pitches.append(w.player.pitch)
        return await original(keys, ticks)

    r.mc.move = record
    await retreat(r.mc, 90.0, 15)
    assert pitches and min(pitches) >= r.mc.config.end_walk_pitch_deg - 5.0


async def test_every_heading_blocked_is_no_escape_not_a_blind_step(rig):
    w = flat_world(seed=24, half=30)
    for x0, z0, x1, z1 in ((-4, -4, 4, -1), (-4, 2, 4, 4), (-4, -4, -1, 4), (2, -4, 4, 4)):
        fill(w, x0, 69, z0, x1, 69, z1, "minecraft:lava")  # an island of one cell
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    r = await rig(w)
    res = await run_primitive(retreat(r.mc, 180.0, 20))
    assert not res.ok and res.reason == "reflex.no_escape"
    assert w.player.fire_ticks == 0 and abs(w.player.x - 0.5) < 0.2 and abs(w.player.z - 0.5) < 0.2


async def test_break_line_of_sight_without_blocks_retreats_by_dead_reckoning(rig):
    w = flat_world(seed=25, half=40, dim=Dimension.NETHER, floor="minecraft:netherrack")
    w.spawn_mob("blaze", w.player.dim, (0.5, 70.0, 9.5))
    r = await rig(w)
    res = await run_primitive(break_line_of_sight(r.mc))
    assert res.data["wall_blocks"] == 0
    assert res.data["moved"] > 2.0, res  # not the one-chunk stop of a perception-based stop condition


async def test_cornered_shield_switches_away_from_a_pearl(rig):
    w = flat_world(seed=26, half=30)
    give(w, ("minecraft:ender_pearl", 4), ("minecraft:stone_pickaxe", 1))
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    w.spawn_mob("creeper", w.player.dim, (0.5, 70.0, 5.5))
    r = await rig(w)
    await r.m.items.select("minecraft:ender_pearl")
    s = await r.mc.snap()
    c = nearest(s.detections_of(CREEPER))
    assert c is not None
    res = await run_primitive(_shield_toward(r.mc, s, c, fuse_ticks=10, moved=0.0))
    assert res.ok and not res.verified, res  # unverified: the HUD shows no blocking state
    assert w.player.inventory.count("minecraft:ender_pearl") == 4  # the pearl was never thrown
    assert w.player.inventory.held.item == "minecraft:stone_pickaxe"


async def test_cornered_shield_without_an_inert_slot_fails(rig):
    w = flat_world(seed=27, half=30)
    for item in ("ender_pearl", "bread", "cobblestone", "dirt", "oak_log", "apple", "snowball", "egg", "torch"):
        give(w, (f"minecraft:{item}", 1))
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    w.spawn_mob("creeper", w.player.dim, (0.5, 70.0, 5.5))
    r = await rig(w)
    s = await r.mc.snap()
    c = nearest(s.detections_of(CREEPER))
    res = await run_primitive(_shield_toward(r.mc, s, c, fuse_ticks=10, moved=0.0))
    assert not res.ok and res.reason == "reflex.no_shield"
    assert w.player.inventory.count("minecraft:ender_pearl") == 1


@pytest.mark.parametrize("tier", [TimingTier.REALTIME, TimingTier.PAUSE])
async def test_water_bucket_save_on_long_falls(rig, tier):
    """Falls of 60+ blocks: the window comes from facts, each tick is decided from a fresh F3
    read, a save is claimed only when the landing was seen unhurt, and a fall too fast for
    the reach window is reported (never as success)."""
    saved = 0
    for height in range(60, 68):
        w = flat_world(seed=28, clear=80)
        give(w, ("minecraft:water_bucket", 1))
        place_player(w, 0.5, 70.0 + height, 0.5)
        w.player.on_ground = False
        r = await rig(w, tier=tier)
        res = await run_primitive(get_reflex("reflex.water_bucket_save")._body(r.mc))
        window = r.mc.facts.block_reach - r.mc.facts.eye_height
        assert res.data["window_blocks"] == pytest.approx(window)
        if res.ok:
            saved += 1
            assert res.verified and w.player.alive and w.player.health == 20, (height, res)
        else:
            assert res.reason in ("reflex.landed_hurt", "core.death", "reflex.still_threatened"), (height, res)
        if tier is TimingTier.PAUSE:
            assert not r.h.clock.paused
    assert saved >= 3  # most phases of a terminal-velocity fall are caught inside the reach window
