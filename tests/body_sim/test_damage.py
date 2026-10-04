"""Damage pipeline: Easy scaling, armour, immunity, shield arcs, fire resistance, hazards."""

import math

import pytest

from rsg.bodies.sim.damage import DamageKind, explode, hurt_player
from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import fill, flat_world, place_player, run_until, set_block, wear
from rsg.core.observation import DeathCause
from rsg.core.units import Dimension


def _w(seed: int = 0):
    w = flat_world(seed)
    w.player.saturation = 0.0
    w.player.hunger = 10
    return w


def test_easy_scaling_applies_to_melee_and_explosions_only():
    w = _w()
    assert hurt_player(w, 3.0, DamageKind.MELEE, source="zombie") == pytest.approx(2.5)
    w.player.hurt_time = 0
    assert hurt_player(w, 5.0, DamageKind.FALL, source="fall") == pytest.approx(5.0)
    w.player.hurt_time = 0
    assert hurt_player(w, 5.0, DamageKind.PROJECTILE, source="arrow") == pytest.approx(5.0)  # conservative: not scaled


def test_immunity_window_lets_only_the_excess_through():
    w = _w()
    assert hurt_player(w, 4.0, DamageKind.LAVA, source="lava") == 4.0
    assert hurt_player(w, 4.0, DamageKind.LAVA, source="lava") == 0.0
    assert hurt_player(w, 6.0, DamageKind.LAVA, source="lava") == pytest.approx(2.0)
    w.run(10)
    assert hurt_player(w, 4.0, DamageKind.LAVA, source="lava") == 4.0


def test_iron_armour_formula_and_unreduced_kinds():
    w = _w()
    for slot in ("helmet", "chestplate", "leggings", "boots"):
        wear(w, f"minecraft:iron_{slot}")
    assert w.player.inventory.armor_points() == (15.0, 0.0)
    assert hurt_player(w, 5.0, DamageKind.LAVA, source="lava") == pytest.approx(2.5)  # reduced
    w.player.hurt_time = 0
    assert hurt_player(w, 5.0, DamageKind.FALL, source="fall") == pytest.approx(5.0)  # fall ignores armour


def test_shield_blocks_frontal_melee_not_from_behind_and_never_bed_blasts():
    w = _w()
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    w.player.yaw = 0.0  # facing +z
    w.press_use()
    w.run(w.rules.shield_raise_ticks)
    front = (w.player.x, 71.0, w.player.z + 2)
    back = (w.player.x, 71.0, w.player.z - 2)
    assert hurt_player(w, 6.0, DamageKind.MELEE, source_pos=front, source="zombie") == 0.0
    assert hurt_player(w, 6.0, DamageKind.MELEE, source_pos=back, source="zombie") > 0
    w.player.hurt_time = 0
    assert hurt_player(w, 10.0, DamageKind.EXPLOSION, source_pos=front, source="bed") > 0
    w.player.hurt_time = 0
    assert hurt_player(w, 10.0, DamageKind.EXPLOSION, source_pos=front, source="creeper") == 0.0
    assert w.player.inventory.offhand.damage > 0


def test_shield_needs_the_raise_delay():
    w = _w()
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    w.press_use()
    front = (w.player.x, 71.0, w.player.z + 2)
    assert hurt_player(w, 6.0, DamageKind.MELEE, source_pos=front, source="zombie") > 0


def test_fire_resistance_negates_lava_but_not_blaze_fireballs_conservatively():
    w = _w()
    w.player.add_effect("fire_resistance", 200)
    assert hurt_player(w, 4.0, DamageKind.LAVA, source="lava") == 0.0
    assert hurt_player(w, 5.0, DamageKind.PROJECTILE, source="small_fireball", already_scaled=True) == 5.0
    w2 = flat_world(1, fact_overrides={"fire_resistance.blocks_blaze_fireball": True})
    w2.player.add_effect("fire_resistance", 200)
    assert hurt_player(w2, 5.0, DamageKind.PROJECTILE, source="small_fireball", already_scaled=True) == 0.0


def _lava_death_seconds(armour: bool) -> float:
    w = _w(3)
    if armour:
        for slot in ("helmet", "chestplate", "leggings", "boots"):
            wear(w, f"minecraft:iron_{slot}")
    fill(w, -2, 69, -2, 2, 69, 2, "minecraft:lava")
    fill(w, -2, 70, -2, 2, 71, 2, "minecraft:lava")
    place_player(w, 0.5, 69.2, 0.5)
    n = run_until(w, lambda: not w.player.alive, 400)
    return n / 20.0


def test_lava_death_times_bracket_the_fact_values():
    c = SimStack  # noqa: F841
    w = flat_world()
    lc = w.rules.lava_contact
    t = _lava_death_seconds(False)
    assert lc["death_unarmoured_s"] - 0.5 <= t <= lc["death_unarmoured_s"]
    t = _lava_death_seconds(True)
    assert lc["death_full_iron_s"] - 0.5 <= t <= lc["death_full_iron_s"]


def test_lava_death_destroys_the_inventory():
    w = _w(4)
    from rsg.bodies.sim.testkit import give

    give(w, ("minecraft:ender_pearl", 12), ("minecraft:cobblestone", 20))
    fill(w, -2, 69, -2, 2, 71, 2, "minecraft:lava")
    place_player(w, 0.5, 69.2, 0.5)
    run_until(w, lambda: not w.player.alive, 400)
    d = w.player.death
    assert d.cause is DeathCause.LAVA and d.items_lost and d.cause.items_lost
    w.run(20)
    assert not [e for e in w.entities.values() if getattr(e, "kind", "") == "item" and not e.removed]


def test_burning_after_lava_and_water_extinguishes():
    w = _w(5)
    w.player.fire_ticks = 100
    w.run(40)
    assert 20 - w.player.health == pytest.approx(2.0)
    set_block(w, 0, 70, 0, "minecraft:water")
    w.run(2)
    assert w.player.fire_ticks == 0


def test_drowning_after_air_runs_out():
    w = _w(6)
    fill(w, -1, 70, -1, 1, 73, 1, "minecraft:water")
    for y in range(70, 74):
        for x in (-2, 2):
            fill(w, x, y, -2, x, y, 2, "minecraft:stone")
        fill(w, -2, y, -2, 2, y, -2, "minecraft:stone")
        fill(w, -2, y, 2, 2, y, 2, "minecraft:stone")
    place_player(w, 0.5, 70, 0.5)
    w.run(int(w.rules.player["max_air_ticks"]) + 20)
    assert any(k == "drown" for _, k, _, _ in w.player.damage_log)


def test_void_kills_and_deletes_items():
    w = flat_world(7)
    from rsg.bodies.sim.testkit import give

    give(w, ("minecraft:blaze_rod", 3))
    fill(w, -1, 0, -1, 1, 69, 1, "minecraft:air")
    place_player(w, 0.5, 2, 0.5)
    w.player.on_ground = False
    run_until(w, lambda: not w.player.alive, 2000)
    assert w.player.death.cause is DeathCause.VOID and w.player.death.items_lost


def test_starvation_stops_at_the_easy_floor_and_regen_needs_hunger():
    w = _w(8)
    w.player.hunger = 0
    w.run(80 * 30)
    assert w.player.health == pytest.approx(w.rules.num("easy.starvation_floor_hp"))
    w.player.hunger = 18
    w.player.saturation = 0
    h = w.player.health
    w.run(81)
    assert w.player.health == pytest.approx(h + 1)
    w.player.hunger = 17
    h = w.player.health
    w.run(200)
    assert w.player.health == pytest.approx(h)


def test_explosion_behind_an_obsidian_block_deals_one_hp():
    w = _w(9)
    place_player(w, 0.5, 70, 0.5)
    fill(w, -2, 70, 2, 2, 72, 2, "minecraft:obsidian")
    explode(w, Dimension.OVERWORLD, (0.5, 70.5, 3.5), w.rules.explosion_powers["bed"], source="bed", destroy_blocks=False)
    assert 20 - w.player.health == pytest.approx(w.rules.num("bed.damage_fully_blocked"))
    assert w.block_name(Dimension.OVERWORLD, 0, 71, 2) == "minecraft:obsidian"


@pytest.mark.parametrize("dist", ["2", "4"])
def test_open_air_bed_blast_matches_the_fact_table(dist):
    w = _w(10)
    place_player(w, 0.5, 70, 0.5)
    explode(w, Dimension.OVERWORLD, (0.5, 70.0, 0.5 + float(dist)), w.rules.explosion_powers["bed"], source="bed", destroy_blocks=False)
    _, kind, dealt, src = w.player.damage_log[0]
    assert (kind, src) == ("explosion", "bed")
    assert dealt == pytest.approx(float(w.rules.value("bed.damage_easy_unshielded")[dist]), abs=0.15)


def test_ghast_blast_cannot_break_blocks_at_or_above_the_fact_resistance():
    w = _w(11)
    fill(w, 5, 70, 5, 7, 72, 7, "minecraft:cobblestone")
    fill(w, -7, 70, -7, -5, 72, -5, "minecraft:netherrack")
    explode(w, Dimension.OVERWORLD, (6.5, 71.5, 4.4), w.rules.explosion_powers["ghast_fireball"], source="ghast_fireball")
    explode(w, Dimension.OVERWORLD, (-6.5, 71.5, -4.4), w.rules.explosion_powers["ghast_fireball"], source="ghast_fireball")
    assert all(w.block_name(Dimension.OVERWORLD, x, y, 5) == "minecraft:cobblestone" for x in (5, 6, 7) for y in (70, 71, 72))
    assert any(w.block_name(Dimension.OVERWORLD, x, y, -5) == "minecraft:air" for x in (-7, -6, -5) for y in (70, 71, 72))
    assert w.blocks["minecraft:cobblestone"].blast_resistance >= w.rules.num("ghast.min_unbreakable_blast_resistance")


def test_explosion_spares_items_shielded_by_blocks_and_destroys_exposed_ones():
    w = _w(12)
    place_player(w, 20.5, 70, 20.5)
    fill(w, -2, 70, 2, 2, 72, 2, "minecraft:obsidian")
    hidden = w.drop_item(Dimension.OVERWORLD, (0.5, 70.1, 0.5), SimStack("minecraft:ender_pearl", 12), pickup_delay=10)
    exposed = w.drop_item(Dimension.OVERWORLD, (0.5, 70.1, 5.5), SimStack("minecraft:blaze_rod", 7), pickup_delay=10)
    hidden.vx = hidden.vy = hidden.vz = exposed.vx = exposed.vy = exposed.vz = 0.0
    explode(w, Dimension.OVERWORLD, (0.5, 70.0, 4.0), w.rules.explosion_powers["creeper"], source="creeper", destroy_blocks=False)
    assert not hidden.removed and hidden.stack.count == 12
    assert exposed.removed
    assert [e.data["item"] for e in w.events("item_destroyed")] == ["minecraft:blaze_rod"]


def test_a_shield_blocked_blast_still_knocks_the_player_back():
    w = _w(13)
    place_player(w, 0.5, 70, 0.5)
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    w.player.yaw = 0.0  # facing +z, toward the blast
    w.press_use()
    w.run(w.rules.shield_raise_ticks)
    p = w.player
    p.vx = p.vy = p.vz = 0.0
    out = explode(w, Dimension.OVERWORLD, (0.5, 70.0, 2.5), w.rules.explosion_powers["creeper"], source="creeper", destroy_blocks=False)
    assert out["dealt"].get("player", 0.0) == 0.0 and p.health == 20.0
    assert p.vz < -0.1  # pushed away from the blast all the same
    # and inside the damage-immunity window too
    w2 = _w(14)
    place_player(w2, 0.5, 70, 0.5)
    w2.player.hurt_time = 10
    w2.player.last_hurt = 100.0
    w2.player.vz = 0.0
    explode(w2, Dimension.OVERWORLD, (0.5, 70.0, 2.5), w2.rules.explosion_powers["creeper"], source="creeper", destroy_blocks=False)
    assert w2.player.vz < -0.1
