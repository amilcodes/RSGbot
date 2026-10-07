"""Hard-safety rules that must fail closed: unknown perception never counts as "safe" or
"done", and dangerous items and targets are refused whatever the caller asks.

Covers the failure paths behind the review findings: F3 lost mid-break, unknown hazards,
unknown HUD / dimension for use and throw, beds / anchors / chests under the crosshair, lava
buckets, the End pillar ring and jumps, the Nether lava-sea clearance, the staircase-up step
bound, GUI slot dropout, smelt evidence freshness and the enderman look guard.
"""

import pytest

from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import bed, chest, fill, flat_world, give, place_player, set_block
from rsg.core.observation import ObsChannel, ScreenType
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor import BlockFace, Face
from rsg.motor.skills import MOTOR_SKILLS

PICK = "minecraft:stone_pickaxe"
END = dict(dim=Dimension.END, floor="minecraft:end_stone")
NETHER = dict(dim=Dimension.NETHER, floor="minecraft:netherrack")


def _name(w, x, y, z):
    return w.block_name(w.player.dim, x, y, z)


# --- breaking ---------------------------------------------------------------------------------------------------


async def test_f3_lost_while_breaking_is_never_a_break(rig):
    w = flat_world(seed=1)
    set_block(w, 0, 70, 2, "minecraft:stone")  # by hand: a slow break
    r = await rig(w)
    original = r.mc.wait
    calls = {"n": 0}

    async def wait_and_hide_f3(ticks):
        await original(ticks)
        calls["n"] += 1
        if calls["n"] == 2:
            w.client.f3 = False  # the overlay disappears halfway through the attack

    r.mc.wait = wait_and_hide_f3
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2))
    assert not res.ok and res.reason == "motor.f3_unreadable", res
    assert res.to_outcome(r.ctx.call).status.value == "failed"
    assert _name(w, 0, 70, 2) == "minecraft:stone"


async def test_unknown_hazards_after_a_break_stop_a_staircase(rig):
    w = flat_world(seed=2, perception_dropout={"hazards": 1.0})
    give(w, (PICK, 1))
    fill(w, -6, 60, -6, 6, 69, 6, "minecraft:stone")
    r = await rig(w)
    res = await r.m.move.staircase_down(64, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.hazards_unreadable", res
    set_block(w, 1, 70, 0, "minecraft:stone")
    blk = await r.m.blocks.break_target(BlockPos(1, 70, 0), tool=PICK)
    assert blk.ok and blk.data["lava_exposed"] is None  # unknown, not "no lava"


# --- hazards unknown ----------------------------------------------------------------------------------------------


async def test_unknown_hazards_refuse_bridging_and_flammables_and_slow_walking(rig):
    w = flat_world(seed=3, perception_dropout={"hazards": 1.0})
    give(w, ("minecraft:cobblestone", 16), ("minecraft:oak_planks", 4))
    r = await rig(w)
    res = await r.m.move.sneak_bridge("south", 3, "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.hazards_unreadable"
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert not res.ok and res.reason == "motor.hazards_unreadable"
    assert _name(w, 0, 70, 2) == "minecraft:air"
    seen = []
    original, original_set = r.mc.move, r.mc.set_keys

    async def record(keys, ticks):
        if keys.forward:
            seen.append(keys.sneak)
        return await original(keys, ticks)

    async def record_set(keys):  # the continuous gait holds its keys across captures
        if keys.forward:
            seen.append(keys.sneak)
        return await original_set(keys)

    r.mc.move = record
    r.mc.set_keys = record_set
    res = await r.m.move.walk_to((0.5, 4.5))
    assert res.ok, res
    assert seen and all(seen)  # every move sneaked: an unknown hazard channel is never "no edge"
    assert res.data["gait_metrics"]["sneak_toggles"] <= 1  # ... and the sneak is held, not toggled per chunk


# --- items: use, throw, eat ------------------------------------------------------------------------------------------


async def test_pearl_throw_with_unknown_dimension_is_refused(rig):
    w = flat_world(seed=4, **END)
    give(w, ("minecraft:ender_pearl", 3))
    r = await rig(w)
    w.client.f3 = False
    res = await r.m.items.throw("minecraft:ender_pearl")
    assert not res.ok and res.reason in ("motor.refused_pearl_in_end", "motor.f3_unreadable"), res
    assert w.player.inventory.count("minecraft:ender_pearl") == 3


async def test_use_fails_closed_on_an_unreadable_hud_or_f3(rig):
    w = flat_world(seed=5, perception_dropout={"hud": 1.0})
    give(w, ("minecraft:cobblestone", 4))
    r = await rig(w)
    res = await r.m.items.use(1)
    assert not res.ok and res.reason == "motor.hud_unreadable"
    assert w.player.inventory.count("minecraft:cobblestone") == 4
    w2 = flat_world(seed=5, **END)
    give(w2, ("minecraft:ender_pearl", 2))
    r2 = await rig(w2)
    await r2.m.items.select("minecraft:ender_pearl")
    w2.client.f3 = False
    res = await r2.m.items.use(1)
    assert not res.ok and res.reason in ("motor.refused_pearl_in_end", "motor.f3_unreadable")
    assert w2.player.inventory.count("minecraft:ender_pearl") == 2


async def test_generic_use_never_throws_a_pearl_or_empties_lava(rig):
    w = flat_world(seed=6)
    give(w, ("minecraft:ender_pearl", 2), ("minecraft:lava_bucket", 1))
    r = await rig(w)
    await r.m.items.select("minecraft:ender_pearl")
    res = await r.m.items.use(1)
    assert not res.ok and res.reason == "motor.refused_pearl"
    assert w.player.inventory.count("minecraft:ender_pearl") == 2
    await r.m.items.select("minecraft:lava_bucket")
    await r.m.aim.look_to(Facing(0.0, 60.0))
    res = await r.m.items.use(1)
    assert not res.ok and res.reason == "motor.refused_lava_bucket"
    assert w.player.inventory.count("minecraft:lava_bucket") == 1


async def test_a_held_bed_is_not_used_in_the_nether(rig):
    w = flat_world(seed=7, **NETHER)
    give(w, ("minecraft:red_bed", 1))
    r = await rig(w)
    await r.m.items.select("minecraft:red_bed")
    await r.m.aim.look_to(Facing(0.0, 60.0))
    res = await r.m.items.use(1)
    assert not res.ok and res.reason == "motor.refused_bed_dimension"
    assert w.player.inventory.count("minecraft:red_bed") == 1


async def test_a_targeted_bed_in_the_nether_blocks_eating_and_opening(rig):
    w = flat_world(seed=8, **NETHER)
    give(w, ("minecraft:bread", 3))
    w.player.hunger = 10
    bed(w, 0, 70, 2)
    r = await rig(w)
    await r.m.aim.look_at_point(Vec3(0.5, 70.3, 2.2))
    s = await r.mc.snap()
    assert s.targeted_block_id is not None and s.targeted_block_id.endswith("_bed")
    res = await r.m.items.eat(food="minecraft:bread", until_hunger=20)
    assert not res.ok and res.reason == "motor.refused_bed_dimension"
    assert w.player.inventory.count("minecraft:bread") == 3 and w.player.health == 20
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CHEST_SMALL,))
    assert not res.ok and res.reason == "motor.refused_bed_dimension"
    assert w.player.alive and w.player.health == 20


async def test_place_against_a_chest_sneaks_instead_of_opening_it(rig):
    w = flat_world(seed=9)
    give(w, ("minecraft:cobblestone", 4))
    chest(w, 0, 70, 2, [SimStack("minecraft:iron_ingot", 3)])
    r = await rig(w)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 70, 2), Face.UP), "minecraft:cobblestone")
    assert res.ok, res
    assert _name(w, 0, 71, 2) == "minecraft:cobblestone"
    assert w.player.window is None  # the chest never opened


async def test_lava_buckets_are_refused_by_place_on_and_the_skill_params(rig):
    w = flat_world(seed=10)
    give(w, ("minecraft:lava_bucket", 1))
    r = await rig(w)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:lava_bucket")
    assert not res.ok and res.reason == "motor.refused_lava_bucket"
    place = next(s for s in MOTOR_SKILLS if s.spec.name == "motor.place_block").spec
    for bucket in ("minecraft:lava_bucket", "minecraft:water_bucket"):
        with pytest.raises(ValueError):
            place.validate_params({"x": 0, "y": 69, "z": 2, "face": "up", "item": bucket})


# --- movement rules -------------------------------------------------------------------------------------------------


async def test_end_walks_stay_inside_the_pillar_ring(rig):
    w = flat_world(seed=11, half=48, **END)
    r = await rig(w)
    res = await r.m.move.walk_to((60.5, 0.5))
    assert not res.ok and res.reason == "motor.refused_outside_pillar_ring"
    assert abs(w.player.x - 0.5) < 1e-6
    w2 = flat_world(seed=11, half=48, **END)
    place_player(w2, 41.5, 70.0, 0.5, yaw=-90.0, pitch=35.0)
    r2 = await rig(w2)
    res = await r2.m.move.walk_to((44.5, 0.5))
    assert not res.ok and res.reason == "motor.refused_outside_pillar_ring"
    res = await r2.m.move.tunnel("east", 4)  # digging outward across the ring is refused too
    assert not res.ok and res.reason == "motor.refused_outside_pillar_ring"
    res = await r2.m.move.walk_to((38.5, 0.5))  # inward is fine
    assert res.ok, res


async def test_end_walks_never_jump(rig):
    w = flat_world(seed=12, **END)
    fill(w, -3, 70, 3, 3, 70, 3, "minecraft:end_stone")  # a 1-high step across the path
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 6.5))
    assert not res.ok and res.reason in ("motor.blocked", "motor.no_progress")
    assert w.player.y == 70.0  # never jumped onto it
    assert w.player.pitch >= 35.0 - 1.0  # camera down while moving in the End


async def test_nether_digs_stay_above_the_lava_sea(rig):
    w = flat_world(seed=13, floor_y=36, **NETHER)
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.staircase_down(30, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.below_lava_sea"
    res = await r.m.move.tunnel("south", 3, tool=PICK)
    assert not res.ok and res.reason == "motor.below_lava_sea"
    assert w.player.y == 36.0


async def test_staircase_up_bounds_a_flat_run_by_max_steps(rig):
    w = flat_world(seed=14, half=30)
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.staircase_up(80, "south", tool=PICK, max_steps=3)
    assert not res.ok and res.reason == "motor.target_reached_partial", res
    assert res.data["level_moves"] == 3 and res.data["steps"] == 0
    assert 3.0 <= w.player.z <= 4.0


async def test_staircase_up_never_jumps_into_water(rig):
    w = flat_world(seed=15, half=30)
    give(w, (PICK, 1))
    fill(w, -2, 70, 2, 2, 70, 2, "minecraft:water")
    r = await rig(w)
    res = await r.m.move.staircase_up(75, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.no_support", res
    assert w.player.y == 70.0


# --- GUI ------------------------------------------------------------------------------------------------------------------


async def test_unreadable_slots_are_never_counted_as_empty(rig):
    w = flat_world(seed=16, perception_dropout={"screen": 1.0})
    give(w, ("minecraft:oak_log", 2))
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:oak_planks", 4)
    assert not res.ok and res.reason in ("motor.screen_unreadable", "motor.screen_not_open")


async def test_smelt_without_waiting_cites_the_read_after_loading(rig):
    w = flat_world(seed=17)
    give(w, ("minecraft:iron_ore", 3), ("minecraft:coal", 1))
    set_block(w, 0, 70, 2, "minecraft:furnace")
    r = await rig(w)
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.FURNACE,))
    assert res.ok, res
    s0 = await r.mc.snap(ObsChannel.SCREEN)
    res = await r.m.gui.smelt("minecraft:iron_ore", 3, "minecraft:coal", 1, wait=False)
    assert res.ok and res.verified, res
    ev = res.evidence[0]
    assert ev.stamp.tick > s0.tick  # captured after the clicks, not before
    assert ev.after == {"minecraft:coal": 1, "minecraft:iron_ore": 3} and ev.before == {"minecraft:coal": 0, "minecraft:iron_ore": 0}
    assert res.data["loaded_at_tick"] == ev.stamp.tick


# --- enderman look guard ----------------------------------------------------------------------------------------------


async def test_look_to_refuses_to_rest_on_an_enderman(rig):
    w = flat_world(seed=18, half=30, clear=12, perception_profile="oracle")
    w.spawn_mob("enderman", w.player.dim, (0.5, 70.0, 6.5))
    r = await rig(w)
    s = await r.mc.snap()
    dets = s.detections_of("entity.minecraft.enderman")
    assert dets, "the sim should detect the enderman in front"
    res = await r.m.aim.look_to(Facing(0.0, -10.0), tol_deg=1.0)
    assert not res.ok and res.reason == "motor.refused_enderman_look", res
    assert w.player.pitch >= 30.0  # looked down off it


# --- transient dropout on the channel an aiming loop depends on --------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_a_dropped_detection_read_is_retried_not_fatal(rig, seed):
    w = flat_world(seed=seed, perception_dropout={"detections": 0.4})
    set_block(w, 4, 70, 6, "minecraft:gold_block")
    r = await rig(w)
    s = await r.mc.snap(ObsChannel.DETECTIONS)
    det = next(d for d in s.detections if d.cls == "block.minecraft.gold_block")
    res = await r.m.aim.aim_at_detection(det, tol_px=2.0)
    assert res.ok, res


@pytest.mark.parametrize("seed", [1, 2])
async def test_a_dropped_eye_track_read_is_retried_not_fatal(rig, seed):
    w = flat_world(seed=seed, fov=30.0, perception_dropout={"eye_track": 0.3})
    give(w, ("minecraft:ender_eye", 2))
    r = await rig(w)
    t = await r.m.items.throw("minecraft:ender_eye")
    assert t.ok, t
    res = await r.m.aim.align_on_eye()
    assert res.ok, res
