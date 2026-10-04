"""The dragon perch model and crystals (facts: perch probability, healing, immunities ...)."""

import math

import pytest

from rsg.bodies.sim.damage import DamageKind
from rsg.bodies.sim.dragon import EndCrystal
from rsg.bodies.sim.scenarios import build_scenario
from rsg.core.units import Dimension

END = Dimension.END


def _crystals(w):
    return [e for e in w.entities.values() if isinstance(e, EndCrystal) and not e.removed]


@pytest.mark.parametrize("alive", [0, 2, 5, 10])
def test_perch_probability_matches_one_over_three_plus_c(alive):
    w = build_scenario("end_crystals", seed=1)
    cs = _crystals(w)
    assert len(cs) == 10
    for c in cs[alive:]:
        c.removed = True
    d = w.dragon
    n = 6000
    hits = sum(d.end_path(w) for _ in range(n))
    p = 1.0 / (3 + alive)
    assert hits / n == pytest.approx(p, abs=4 * math.sqrt(p * (1 - p) / n))
    assert w.rules.perch_probability(alive) == pytest.approx(p)


def test_no_crystals_perch_within_six_path_ends_about_ninety_percent():
    w = build_scenario("end_crystals", seed=2)
    for c in _crystals(w):
        c.removed = True
    d = w.dragon
    trials = 3000
    ok = 0
    for _ in range(trials):
        ok += any(d.end_path(w) for _ in range(6))
    assert ok / trials == pytest.approx(1 - (2 / 3) ** 6, abs=0.025)


def test_crystals_heal_the_dragon_within_range():
    w = build_scenario("end_crystals", seed=3)
    d = w.dragon
    d.health = 150.0
    hp, rng = w.rules.dragon_crystal_heal
    w.run(200, stop_on_death=False)
    assert d.health == pytest.approx(min(200.0, 150.0 + hp * 20), abs=hp * 2)
    for c in _crystals(w):
        c.removed = True
    h = d.health
    w.run(100, stop_on_death=False)
    assert d.health == h


def test_perched_dragon_takes_head_melee_ignores_arrows_and_takes_off_after_threshold():
    w = build_scenario("perched_dragon", seed=4)
    d = w.dragon
    w.run(int(w.rules.dragon["landing_ticks"]) + 2, stop_on_death=False)
    assert d.phase == "perched"
    assert w.events("dragon_first_vision")[0].data["seen"] is True
    assert d.hurt_part(w, 9.0, DamageKind.PROJECTILE, head=True, by_player=True) == 0.0
    total = 0.0
    while d.phase == "perched":
        total += d.hurt_part(w, 9.0, DamageKind.MELEE, head=True, by_player=True)
    assert total > w.rules.num("dragon.sitting_takeoff_damage")
    assert total - 9.0 <= w.rules.num("dragon.sitting_takeoff_damage")
    assert w.events("dragon_takeoff")[-1].data["reason"] == "damage"


def test_hidden_first_perch_makes_later_perches_short():
    w = build_scenario("perched_dragon", seed=5)
    d = w.dragon
    w.player.y = 20.0  # out of sight below the island during the first perch
    w.player.on_ground = True
    d._land(w)
    assert d.first_vision is False and d.perch_len == int(w.rules.dragon["hidden_perch_ticks"])
    w.player.y = 70.0
    d._land(w)
    assert d.perch_len == int(w.rules.dragon["hidden_perch_ticks"])  # first result reused


def test_death_animation_then_exit_portal_then_credits():
    w = build_scenario("perched_dragon", seed=6)
    d = w.dragon
    w.run(int(w.rules.dragon["landing_ticks"]) + 2, stop_on_death=False)
    d.health = 5.0
    d.hurt_part(w, 9.0, DamageKind.MELEE, head=True, by_player=True)
    assert d.phase == "dying"
    for e in list(w.entities.values()):
        if e.kind == "area_effect_cloud":
            e.removed = True
    p = w.player
    p.x, p.z = 30.5, 0.5
    p.y = float(w.store(END).surface_y(30, 0))
    ticks = int(w.rules.num("dragon.death_animation_ticks"))
    w.run(ticks - 1, stop_on_death=False)
    assert not w.dragon_killed
    w.run(2, stop_on_death=False)
    assert w.dragon_killed and w.dragon is None
    fx, fy, fz = w.end_gen.fountain
    assert w.block_name(END, fx + 1, fy, fz) == "minecraft:end_portal"
    p = w.player
    p.x, p.y, p.z = fx + 1.5, float(fy), fz + 0.5
    w.run(1, stop_on_death=False)
    assert p.credits_seen and p.screen_special == "credits" and w.events("credits")


def test_breath_cloud_is_magic_damage_at_the_fact_rate():
    w = build_scenario("perched_dragon", seed=7)
    from rsg.bodies.sim.entities import AreaCloud

    p = w.player
    p.health = 20.0
    p.saturation = 0.0
    p.hunger = 10
    w.spawn(AreaCloud(END, p.x, p.y, p.z, 3.0, 200, w.rules.num("dragon.breath_damage_per_second")))
    for slot in ("helmet", "chestplate", "leggings", "boots"):
        from rsg.bodies.sim.testkit import wear

        wear(w, f"minecraft:iron_{slot}")
    w.dragon.removed = True
    w.dragon = None
    w.run(40, stop_on_death=False)
    breath = [d for d in p.damage_log if d[1] == "dragon_breath"]
    assert sum(d[2] for d in breath) == pytest.approx(w.rules.num("dragon.breath_damage_per_second") * 2, abs=3.01)


def test_crystal_punch_is_lethal_and_destroying_a_healing_crystal_hurts_the_dragon():
    w = build_scenario("end_crystals", seed=8)
    d = w.dragon
    c = min(_crystals(w), key=lambda c: math.dist((c.x, c.y, c.z), d.center()))
    h = d.health
    healing = d._healing_crystal(w)
    p = w.player
    pil = w.end_gen.pillars[c.pillar]
    assert pil["radius"] >= 2
    p.x, p.y, p.z = c.x + 1.5, float(pil["top"] + 1), c.z
    p.on_ground = True
    c.destroy(w, by_player=True, cause="melee")
    assert not p.alive  # point-blank power-6 blast (end_crystal.melee_outcome: lethal)
    if healing is c:
        assert d.health <= h - 10.0 + 1e-6
    assert w.events("crystal_destroyed")


def test_body_part_hits_take_a_quarter_plus_at_most_one():
    """1.16.1 EnderDragon.hurt(part): amount / 4 + min(amount, 1) off the head."""
    w = build_scenario("perched_dragon", seed=2)
    d = w.dragon
    assert d.hurt_part(w, 8.0, DamageKind.MELEE, head=False, by_player=True) == pytest.approx(8.0 / 4 + 1.0)
    assert d.hurt_part(w, 0.4, DamageKind.MELEE, head=False, by_player=True) == pytest.approx(0.4 / 4 + 0.4)


@pytest.mark.parametrize("override", [None, 12.0])
def test_perched_bed_damage_is_the_conservative_zero_until_validated(override):
    from rsg.bodies.sim.world import SimConfig

    cfg = SimConfig(seed=4, fact_overrides={} if override is None else {"dragon.bed_damage_perched": override})
    w = build_scenario("perched_dragon", seed=4, config=cfg)
    d = w.dragon
    w.run(int(w.rules.dragon["landing_ticks"]) + 2, stop_on_death=False)
    assert d.phase == "perched"
    h = d.health
    hx, hy, hz = d.head_pos()
    d.hurt_by_explosion(w, 40.0, "bed", (hx, hy - 1.0, hz))
    if override is None:
        assert d.health == h  # dragon.bed_damage_perched untested: conservative 0
        assert "dragon.bed_damage_perched" in w.rules.describe()["harsh_policies"]
    else:
        assert h - d.health == pytest.approx(override)
