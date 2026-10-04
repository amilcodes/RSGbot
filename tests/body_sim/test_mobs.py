"""Simplified mobs: numbers and rules from facts (creeper, enderman, blaze, piglin, golem, ...)."""

import math

import pytest

from rsg.bodies.sim.damage import DamageKind
from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import chest, fill, flat_world, give, place_player, run_until, set_block, wear
from rsg.core.body import KeyState
from rsg.core.units import Dimension, facing_to, Vec3

OW, NE = Dimension.OVERWORLD, Dimension.NETHER


def night(seed=0, **kw):
    w = flat_world(seed, half=40, day_time=18000, **kw)
    return w


def test_creeper_fuse_starts_at_trigger_distance_and_explodes_after_fuse():
    w = night(1)
    c = w.spawn_mob("creeper", OW, (0.5, 70, 10.5))
    n = run_until(w, lambda: c.fuse >= 0, 400)
    assert n > 0
    ev = w.events("creeper_fuse_started")[0]
    assert ev.data["distance"] <= w.rules.creeper_trigger_blocks
    run_until(w, lambda: c.removed, 100)
    boom = w.events("explosion")[-1]
    assert boom.data["source"] == "creeper"
    # swell 1 on the first tick, explosion on the tick it reaches fuse_s in ticks
    assert boom.tick - ev.tick + 1 == w.rules.creeper_fuse_ticks
    assert w.player.health < 20


def test_creeper_fuse_cancels_beyond_the_cancel_distance():
    w = night(2)
    c = w.spawn_mob("creeper", OW, (0.5, 70, 3.4))
    run_until(w, lambda: c.fuse >= 0, 40)
    w.action_set_keys(KeyState(back=True, sprint=False))
    w.player.yaw = 0.0
    run_until(w, lambda: c.fuse < 0 or c.removed, 60)
    assert not c.removed
    ev = w.events("creeper_fuse_cancelled")[0]
    assert ev.data["distance"] > w.rules.creeper_cancel_blocks
    assert w.player.health == 20


def test_creeper_fuse_cancels_when_line_of_sight_breaks():
    w = night(3)
    c = w.spawn_mob("creeper", OW, (0.5, 70, 3.4))
    run_until(w, lambda: c.fuse >= 0, 40)
    fill(w, -2, 70, 2, 2, 72, 2, "minecraft:stone")
    w.run(2)
    assert c.swell_dir < 0 and w.events("creeper_fuse_cancelled")
    run_until(w, lambda: c.swell == 0 or c.removed, 60)
    assert not c.removed and c.fuse < 0


def _quiet_night(seed):
    w = night(seed)
    w.config.natural_spawning = False
    w.player.saturation = 0.0
    w.player.hunger = 10
    return w


@pytest.mark.parametrize("dist", ["0", "1"])
def test_creeper_explodes_at_its_feet_with_the_fact_damage(dist):
    """The blast is centred on the creeper's feet (1.16.1 Creeper.explodeCreeper), so the
    geometry, not only the formula, reproduces creeper.damage_easy (point blank is lethal)."""
    w = _quiet_night(30 + int(dist))
    place_player(w, 0.5, 70, 0.5)
    c = w.spawn_mob("creeper", OW, (0.5, 70, 0.5 + float(dist)))
    c.wander_timer = 10**9
    run_until(w, lambda: c.removed, 100)
    _, kind, dealt, src = w.player.damage_log[0]
    assert (kind, src) == ("explosion", "creeper")
    assert dealt == pytest.approx(float(w.rules.value("creeper.damage_easy")[dist]), abs=0.05)
    assert w.player.alive is (dist != "0")


def test_creeper_swell_resumes_from_the_partial_value_after_a_short_retreat():
    """Swell counts down by one per tick out of range and resumes from there (no full reset):
    trigger, let it reach k, step out for m ticks, come back -> it blows fuse - (k - m) later."""
    w = _quiet_night(33)
    place_player(w, 0.5, 70, 0.5)
    c = w.spawn_mob("creeper", OW, (0.5, 70, 3.0))
    c.wander_timer = 10**9
    k, m = 12, 4
    assert run_until(w, lambda: c.swell >= k, 60) > 0 and c.swell == k
    place_player(w, 0.5, 70, 13.5)  # 10.5 blocks away: beyond the cancel distance
    w.run(m)
    assert c.swell == k - m and not c.removed and "fusing" in c.tags(w)
    place_player(w, 0.5, 70, 0.5)
    n = run_until(w, lambda: c.removed, 60)
    assert n == w.rules.creeper_fuse_ticks - (k - m)


def test_enderman_is_provoked_by_a_head_stare_of_the_fact_duration_only():
    w = flat_world(4, half=40)
    e = w.spawn_mob("enderman", OW, (0.5, 70, 20.5))
    e.wander_timer = 10**9
    p = w.player
    feet = facing_to(Vec3(*p.eye()), Vec3(0.5, 70.1, 20.5))
    p.yaw, p.pitch = feet.yaw, feet.pitch
    w.run(40)
    assert not e.aggro
    head = facing_to(Vec3(*p.eye()), Vec3(*e.head()))
    p.yaw, p.pitch = head.yaw, head.pitch
    ticks, rng = w.rules.enderman_provoke
    w.run(ticks - 1)
    assert not e.aggro
    w.run(1)
    assert e.aggro and w.events("enderman_provoked")
    assert any(s.key == "subtitles.entity.enderman.stare" for s in w.sounds)


def test_enderman_cannot_enter_a_two_high_cell():
    w = flat_world(5, half=40)
    fill(w, -2, 70, -2, 2, 71, 2, "minecraft:netherrack")
    fill(w, -1, 70, -1, 1, 71, 1, "minecraft:air")
    fill(w, -2, 72, -2, 2, 72, 2, "minecraft:netherrack")
    fill(w, 2, 70, 0, 2, 71, 0, "minecraft:air")  # 1-wide, 2-high opening
    e = w.spawn_mob("enderman", OW, (6.5, 70, 0.5))
    e.provoke(w)
    w.run(200)
    assert e.x >= 2.0, "a 2.9-tall enderman never gets inside a 2-high cell"


def test_enderman_pearl_drop_rate_on_player_kills():
    w = flat_world(6)
    pearls = 0
    n = 600
    for i in range(n):
        e = w.spawn_mob("enderman", OW, (10.5, 70, 10.5))
        e.hurt(w, 100.0, DamageKind.MELEE, by_player=True)
    pearls = sum(e.stack.count for e in w.entities.values() if getattr(e, "kind", "") == "item" and e.stack.item == "minecraft:ender_pearl")
    assert pearls / n == pytest.approx(w.rules.num("enderman.pearl_drop_chance"), abs=0.06)


def test_projectiles_make_endermen_teleport_instead_of_hurting():
    w = flat_world(7, half=40)
    e = w.spawn_mob("enderman", OW, (0.5, 70, 6.5))
    give(w, ("minecraft:snowball", 1))
    p = w.player
    f = facing_to(Vec3(*p.eye()), Vec3(*e.center()))
    p.yaw, p.pitch = f.yaw, f.pitch
    start = (e.x, e.z)
    w.press_use()
    w.release_use()
    w.run(10)
    assert e.health == e.max_health and (e.x, e.z) != start


def test_blaze_cycle_timing_and_rods_only_from_player_kills():
    w = flat_world(8, dim=NE, half=40)
    b = w.spawn_mob("blaze", NE, (0.5, 72, 8.5))
    shots = []
    for _ in range(400):
        w.step()
        shots += [s.tick for s in w.sounds if s.key == "subtitles.entity.blaze.shoot" and s.tick == w.tick - 1]
    cyc = w.rules.blaze_cycle
    assert len(shots) >= 3
    assert shots[1] - shots[0] == cyc["spacing"] and shots[2] - shots[1] == cyc["spacing"]
    if len(shots) >= 4:
        assert shots[3] - shots[2] == cyc["rest"] + cyc["charge"] + 1 or shots[3] - shots[2] >= cyc["rest"]
    rods_player = rods_other = 0
    for i in range(400):
        m = w.spawn_mob("blaze", NE, (20.5, 72, 20.5))
        m.hurt(w, 100.0, DamageKind.MELEE, by_player=True)
        m2 = w.spawn_mob("blaze", NE, (22.5, 72, 20.5))
        m2.hurt(w, 100.0, DamageKind.FALL)
    for e in w.entities.values():
        if getattr(e, "kind", "") == "item" and e.stack.item == "minecraft:blaze_rod":
            if e.x < 21.5:
                rods_player += 1
            else:
                rods_other += 1
    assert rods_other == 0
    assert rods_player / 400 == pytest.approx(w.rules.num("blaze.rod_drop_chance"), abs=0.07)


def test_golem_cannot_hit_a_player_standing_high_enough():
    w = flat_world(9, half=40)
    fill(w, 5, 70, 5, 5, 73, 5, "minecraft:dirt")
    place_player(w, 5.5, 74, 5.5)
    g = w.spawn_mob("iron_golem", OW, (6.5, 70, 6.5))
    g.on_hurt_by_player(w)
    w.run(100)
    assert w.player.health == 20.0
    assert w.rules.num("golem.cannot_attack_above") <= 74 - 70


def test_golem_drops_iron_in_the_fact_range():
    w = flat_world(10)
    lo, hi = w.rules.value("golem.iron_drop_range")
    for _ in range(30):
        g = w.spawn_mob("iron_golem", OW, (8.5, 70, 8.5))
        g.hurt(w, 1000.0, DamageKind.MELEE, by_player=True)
    stacks = [e.stack.count for e in w.entities.values() if getattr(e, "kind", "") == "item" and e.stack.item == "minecraft:iron_ingot"]
    assert len(stacks) == 30 and min(stacks) >= lo and max(stacks) <= hi


def test_piglins_neutral_with_gold_armour_hostile_without():
    w = flat_world(11, dim=NE, half=40)
    pg = w.spawn_mob("piglin", NE, (0.5, 70, 6.5), persistent=True)
    wear(w, "minecraft:golden_boots")
    w.run(100)
    assert w.player.health == 20 and not pg.aggro
    w.player.inventory.armor["feet"] = None
    w.run(100)
    assert w.player.health < 20


def test_hitting_a_piglin_angers_it_and_stops_bartering():
    w = flat_world(12, dim=NE, half=40)
    wear(w, "minecraft:golden_boots")
    pg = w.spawn_mob("piglin", NE, (0.5, 70, 2.0), persistent=True)
    pg.hurt(w, 1.0, DamageKind.MELEE, by_player=True)
    assert pg.never_barter and pg.angry_ticks > 0 and w.events("piglin_angered")


def test_breaking_gold_angers_piglins_within_the_fact_radius_without_line_of_sight():
    w = flat_world(13, dim=NE, half=40)
    wear(w, "minecraft:golden_boots")
    r = w.rules.num("piglin.gold_anger_radius")
    near = w.spawn_mob("piglin", NE, (0.5, 70, r - 2), persistent=True)
    far = w.spawn_mob("piglin", NE, (0.5, 70, -(r + 4)), persistent=True)
    fill(w, -3, 70, 3, 3, 73, 3, "minecraft:netherrack")  # wall: no line of sight
    set_block(w, 1, 70, 1, "minecraft:gold_block")
    w.remove_block(NE, 1, 70, 1, by_player=True)
    assert near.angry_ticks > 0 and far.angry_ticks == 0


@pytest.mark.parametrize("angers", [True, False])
def test_nether_gold_ore_anger_follows_the_core_fact(angers):
    overrides = {} if angers else {"nether_gold_ore.mining_angers_piglins": False}
    w = flat_world(14, dim=NE, half=40, fact_overrides=overrides)
    wear(w, "minecraft:golden_boots")
    pg = w.spawn_mob("piglin", NE, (0.5, 70, 6.5), persistent=True)
    set_block(w, 1, 70, 1, "minecraft:nether_gold_ore")
    w.remove_block(NE, 1, 70, 1, by_player=True)
    assert (pg.angry_ticks > 0) is angers


def test_opening_a_chest_angers_only_piglins_that_see_it():
    w = flat_world(14, dim=NE, half=40)
    wear(w, "minecraft:golden_boots")
    chest(w, 0, 70, 2, [SimStack("minecraft:gold_ingot", 3)])
    seeing = w.spawn_mob("piglin", NE, (0.5, 70, 8.5), persistent=True)
    hidden = w.spawn_mob("piglin", NE, (8.5, 70, -8.5), persistent=True)
    fill(w, 4, 70, -12, 4, 74, -4, "minecraft:netherrack")
    fill(w, 4, 70, -4, 12, 74, -4, "minecraft:netherrack")
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    assert w.player.window is not None
    assert seeing.angry_ticks > 0 and hidden.angry_ticks == 0


def test_baby_piglin_takes_gold_and_returns_nothing():
    w = flat_world(15, dim=NE, half=40)
    wear(w, "minecraft:golden_boots")
    baby = w.spawn_mob("piglin", NE, (0.5, 70, 4.5), persistent=True, baby=True)
    w.drop_item(NE, (0.5, 70.2, 3.5), SimStack("minecraft:gold_ingot", 1), pickup_delay=0)
    w.run(300)
    assert w.events("piglin_took_gold") and not w.events("barter")


def test_hoglins_avoid_warped_fungus():
    w = flat_world(16, dim=NE, half=40, floor="minecraft:warped_nylium")
    set_block(w, 0, 70, 0, "minecraft:warped_fungus")
    place_player(w, 1.5, 70, 1.5)
    h = w.spawn_mob("hoglin", NE, (12.5, 70, 0.5))
    w.run(300)
    d = math.hypot(h.x, h.z)
    assert d >= w.rules.num("hoglin.avoids_warped_fungus_blocks") - 1.5
    assert w.player.health == 20


def test_zombified_piglins_anger_as_a_group():
    w = flat_world(17, dim=NE, half=40)
    a = w.spawn_mob("zombified_piglin", NE, (3.5, 70, 3.5))
    b = w.spawn_mob("zombified_piglin", NE, (10.5, 70, 10.5))
    a.hurt(w, 1.0, DamageKind.MELEE, by_player=True)
    assert b.angry_ticks > 0


def test_silverfish_one_shot_vs_call_for_help():
    w = flat_world(18)
    s = w.spawn_mob("silverfish", OW, (3.5, 70, 3.5))
    assert w.rules.num("axe.stone.damage") >= w.rules.num("silverfish.health")
    s.hurt(w, w.rules.num("axe.stone.damage"), DamageKind.MELEE, by_player=True)
    assert s.removed and len(w.mobs("silverfish")) == 0
    s2 = w.spawn_mob("silverfish", OW, (3.5, 70, 3.5))
    s2.hurt(w, 2.0, DamageKind.MELEE, by_player=True)
    assert len(w.mobs("silverfish")) == 1 + int(w.rules.mob_motion["silverfish_call_for_help"])


def test_spawner_activates_only_within_the_fact_radius():
    w = flat_world(19, dim=NE, half=40)
    from rsg.bodies.sim.chunks import BlockEntity

    set_block(w, 0, 70, 0, "minecraft:spawner")
    w.store(NE).put_entity(BlockEntity("spawner", (0, 70, 0), {"mob": "blaze", "delay": 5}))
    r = w.rules.num("spawner.activation_radius")
    place_player(w, r + 3.5, 70, 0.5)
    w.run(200)
    assert not w.mobs("blaze")
    place_player(w, r - 3.5, 70, 0.5)
    w.run(40)
    blazes = w.mobs("blaze")
    assert 1 <= len(blazes) <= w.rules.spawner_cycle["max_spawns"]


def test_natural_spawning_respects_day_and_the_first_spawn_tick():
    w = flat_world(20, half=60, natural_spawning=True, day_time=1000)
    w.run(2000)
    assert not [m for m in w.mobs() if m.category == "monster"]
    w2 = flat_world(20, half=60, natural_spawning=True, day_time=w.rules.first_outdoor_spawn_tick + 10)
    w2.run(2000)
    assert [m for m in w2.mobs() if m.category == "monster"]


def test_warped_forest_spawns_only_endermen():
    w = flat_world(21, dim=NE, half=60, natural_spawning=True, floor="minecraft:warped_nylium")
    ng = w.nether_gen
    spot = next((x, z) for x in range(0, 4000, 37) for z in range(0, 4000, 41) if ng.biome_at(x, z) == "warped_forest")
    from rsg.bodies.sim.testkit import fill as _fill

    x, z = spot
    _fill(w, x - 40, 69, z - 40, x + 40, 69, z + 40, "minecraft:warped_nylium")
    _fill(w, x - 40, 70, z - 40, x + 40, 75, z + 40, "minecraft:air")
    place_player(w, x + 0.5, 70, z + 0.5)
    w.run(3000)
    natural = [e.data for e in w.events("mob_spawned") if e.data["reason"] == "natural"]
    in_forest = [d["mob"] for d in natural if ng.biome_at(d["pos"][0], d["pos"][2]) == "warped_forest"]
    assert in_forest and set(in_forest) == {"enderman"}
