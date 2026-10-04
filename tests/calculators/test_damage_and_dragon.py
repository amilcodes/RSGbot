"""Explosion, fall and dragon calculators: report figures, fact cross-checks, fact-driven behaviour."""

import pytest

from rsg.calculators import dragon, explosion, fall

# --- explosions -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("distance, expected", [(0, 36.5), (2, 26.7), (4, 18.3)])
def test_bed_damage_easy(facts, distance, expected):
    res = explosion.explosion_damage(facts, source="bed", distance=distance)
    assert res.value["damage"] == pytest.approx(expected, abs=0.05)
    assert res.value["damage"] == pytest.approx(facts.value("bed.damage_easy_unshielded").value[str(distance)], abs=0.05)
    assert set(res.fact_ids_used) >= {"explosion.power", "explosion.formula", "difficulty.easy_mob_damage_rule"}


def test_bed_fully_blocked_is_one(facts):
    res = explosion.explosion_damage(facts, source="bed", distance=1.5, exposure=0.0)
    assert res.value["damage"] == facts.num("bed.damage_fully_blocked") == 1
    assert not res.value["lethal"]


@pytest.mark.parametrize("distance, expected", [(0, 22.5), (1, 17.5)])
def test_creeper_damage_easy(facts, distance, expected):
    res = explosion.explosion_damage(facts, source="creeper", distance=distance)
    assert res.value["damage"] == pytest.approx(expected, abs=0.05)
    assert res.value["damage"] == pytest.approx(facts.value("creeper.damage_easy").value[str(distance)], abs=0.05)


def test_normal_difficulty_and_armor(facts):
    assert explosion.explosion_damage(facts, source="bed", distance=0, difficulty="normal").value["damage"] == pytest.approx(71.0)
    # full iron (15 points, toughness 0): researchers' table 32.1 (Easy bed, 0 blocks), 37.8 (Normal creeper, 0 blocks)
    assert explosion.explosion_damage(facts, source="bed", distance=0, armor=15).value["damage"] == pytest.approx(32.1, abs=0.05)
    nc = explosion.explosion_damage(facts, source="creeper", distance=0, armor=15, difficulty="normal")
    assert nc.value["damage"] == pytest.approx(37.8, abs=0.05)
    assert "armor.damage_reduction" in nc.notes


def test_out_of_range_and_power_override(facts):
    out = explosion.explosion_damage(facts, source="bed", distance=10.5)
    assert out.value["in_range"] is False and out.value["damage"] == 0.0
    assert explosion.explosion_damage(facts, power=6, distance=0, difficulty="normal").value["damage"] == pytest.approx(85.0)
    with pytest.raises(ValueError):
        explosion.explosion_damage(facts, source="bed", power=5, distance=1)
    with pytest.raises(ValueError):
        explosion.explosion_damage(facts, distance=1)
    with pytest.raises(ValueError, match="unknown explosion source"):
        explosion.explosion_damage(facts, source="nuke", distance=1)


def test_damage_is_monotone_in_distance_and_exposure(facts):
    t = explosion.explosion_table(facts, source="end_crystal", distances=[0, 1, 2, 4, 6, 8, 10, 12, 13])
    dmg = [row["damage"] for row in t.value["rows"]]
    assert dmg == sorted(dmg, reverse=True) and dmg[-1] == 0.0
    half = explosion.explosion_damage(facts, source="bed", distance=2, exposure=0.5).value["damage"]
    assert 1.0 < half < 26.7


def test_safe_distance(facts):
    bed = explosion.explosion_safe_distance(facts, source="bed")
    assert bed.value["safe_distance"] == pytest.approx(3.57, abs=0.02)  # "about 3.5 blocks on Easy"
    assert bed.value["damage_at_safe_distance"] < 20
    normal = explosion.explosion_safe_distance(facts, source="bed", difficulty="normal")
    assert normal.value["safe_distance"] == pytest.approx(6.0, abs=0.2)  # "about 6 blocks on Normal"
    assert explosion.explosion_safe_distance(facts, source="ghast_fireball").value["safe_distance"] == 0.0
    with pytest.raises(ValueError):
        explosion.explosion_safe_distance(facts, source="bed", hp=5, margin_hp=5)


def test_explosion_follows_the_formula_fact(with_facts):
    fb = with_facts({"difficulty.easy_mob_damage_rule": "D"})  # pretend Easy did not scale explosions
    assert explosion.explosion_damage(fb, source="bed", distance=0).value["damage"] == pytest.approx(71.0)


# --- falls ------------------------------------------------------------------------------------------------------------


def test_fall_damage_cited_and_planning(facts):
    r = fall.fall_damage(facts, distance=23.5)
    assert r.value["cited_damage"] == 20 and r.value["planning_damage"] == 21 and r.value["lethal"]
    assert r.value["cited_lethal_distance_full_health"] == 23.5
    assert fall.fall_damage(facts, distance=3.0).value["planning_damage"] == 0
    assert fall.fall_damage(facts, distance=0.5).value["cited_damage"] == 0  # never negative
    r2 = fall.fall_damage(facts, distance=10.2, hp=8)
    assert r2.value["cited_damage"] == 7 and r2.value["planning_damage"] == 8 and r2.value["lethal"] and not r2.value["lethal_cited"]


def test_max_safe_fall(facts):
    assert fall.max_safe_fall(facts).value["max_safe_distance"] == pytest.approx(22.0)
    assert fall.max_safe_fall(facts, hp=10).value["max_safe_distance"] == pytest.approx(12.0)
    # margin_hp is health that must REMAIN: 17 blocks -> 14 damage leaves exactly 6
    assert fall.max_safe_fall(facts, hp=20, margin_hp=6).value["max_safe_distance"] == pytest.approx(17.0)
    assert fall.max_safe_fall(facts, hp=20, margin_hp=2).value["max_safe_distance"] == pytest.approx(21.0)
    full = fall.max_safe_fall(facts).value
    assert full["max_safe_distance"] < full["cited_lethal_distance_full_health"]
    with pytest.raises(ValueError):
        fall.max_safe_fall(facts, hp=4, margin_hp=4)


def test_fall_refuses_when_easy_scaling_fact_changes(with_facts):
    fb = with_facts({"difficulty.easy_does_not_reduce": ["lava", "fire"]})
    with pytest.raises(ValueError, match="Easy"):
        fall.fall_damage(fb, distance=5)


# --- dragon -----------------------------------------------------------------------------------------------------------


def test_perch_odds(facts):
    zero = dragon.dragon_perch_odds(facts, crystals=0, path_ends=6)
    assert zero.value["per_roll"] == pytest.approx(1 / 3)
    assert zero.value["p_perch_within"] == pytest.approx(0.90, abs=0.015)
    assert zero.value["path_ends_for_confidence"]["0.9"] == 6
    ten = dragon.dragon_perch_odds(facts, crystals=10)
    assert ten.value["per_roll"] == pytest.approx(1 / 13)
    assert ten.value["path_ends_for_confidence"]["0.9"] == 29  # researchers: "90% within 29"
    with pytest.raises(ValueError):
        dragon.dragon_perch_odds(facts, crystals=11)


def test_strafe_odds(facts):
    near = dragon.dragon_strafe_odds(facts, distance=10, crystals=10)
    assert near.value["p_strafe_after_failed_perch"] == pytest.approx(0.54, abs=0.01)
    far = dragon.dragon_strafe_odds(facts, distance=70, crystals=10)
    assert far.value["p_strafe_after_failed_perch"] == pytest.approx(0.17, abs=0.01)
    zero = dragon.dragon_strafe_odds(facts, distance=10, crystals=0)
    assert zero.value["p_strafe_after_failed_perch"] == pytest.approx(0.75, abs=0.01)
    assert "dragon.strafe_probability" in zero.notes


def test_perches_needed_axe_only_and_with_beds(facts, with_facts, overlay):
    axe = dragon.dragon_perches_needed(facts)
    assert axe.value["perches"] == 4 and axe.value["per_perch_plan"] == {"melee_hits": 6, "beds": 0}
    # bed damage is untested: the conservative value 0 keeps the plan at 4 perches and says so
    cons = dragon.dragon_perches_needed(facts, beds_per_perch=1)
    assert cons.value["perches"] == 4
    assert "dragon.bed_damage_perched" in cons.notes
    # once validation measures ~55 per bed, beds halve the perches
    fb = with_facts(overlays=[overlay("dragon.bed_damage_perched", 55)])
    beds = dragon.dragon_perches_needed(fb, beds_per_perch=1)
    assert beds.value["perches"] == 2 and beds.value["per_perch_plan"] == {"melee_hits": 5, "beds": 1}
    assert dragon.dragon_perches_needed(facts, beds_per_perch=1, bed_damage=60).value["perches"] == 2


def test_perches_need_all_crystals_gone(facts):
    res = dragon.dragon_perches_needed(facts, crystals=1)
    assert res.value["feasible"] is False and res.value["perches"] is None


def test_hits_until_takeoff():
    assert dragon.melee_hits_until_takeoff(9, 50) == 6
    assert dragon.melee_hits_until_takeoff(10, 50) == 6  # 50 does not exceed 50; the sixth hit does
    with pytest.raises(ValueError):
        dragon.melee_hits_until_takeoff(0, 50)


def test_dragon_follows_the_facts(with_facts):
    fb = with_facts({"dragon.perch_probability": "1/(2 + c)"})
    assert dragon.dragon_perch_odds(fb, crystals=0).value["per_roll"] == pytest.approx(0.5)
    fb2 = with_facts({"axe.stone.damage": 7})
    assert dragon.dragon_perches_needed(fb2).value["per_perch_damage"] == 56


def test_margin_semantics_are_shared_by_fall_and_explosion(facts):
    from rsg.calculators.base import survives

    assert survives(14, 20, 6) and not survives(15, 20, 6)
    assert survives(19, 20, 0) and not survives(20, 20, 0)  # 0 HP is never "safe"
    res = explosion.explosion_safe_distance(facts, source="bed", hp=20, margin_hp=4)
    d = res.value["safe_distance"]
    assert 20 - explosion.explosion_damage(facts, source="bed", distance=d).value["damage"] >= 4 - 1e-6


def test_perch_plan_counts_only_beds_before_takeoff():
    assert dragon.perch_plan(9, 55, 1, 50) == (100, 5, 1)
    assert dragon.perch_plan(9, 55, 3, 50) == (100, 5, 1)  # the first bed ends the perch
    assert dragon.perch_plan(9, 0, 0, 50) == (54, 6, 0)
    assert dragon.perch_plan(9, 3, 2, 50) == (51, 5, 2)  # weak beds: the second still lands before takeoff


@pytest.mark.parametrize("beds", [2, 3, 4])
def test_more_beds_never_plan_fewer_perches_than_one(facts, beds):
    one = dragon.dragon_perches_needed(facts, beds_per_perch=1, bed_damage=55)
    many = dragon.dragon_perches_needed(facts, beds_per_perch=beds, bed_damage=55)
    assert many.value["perches"] == one.value["perches"] == 2
    assert many.value["per_perch_plan"] == {"melee_hits": 5, "beds": 1}
    assert "one obsidian-shielded bed per perch" in many.notes
    # the strongest single-bed claim never yields a one-cycle kill
    assert dragon.dragon_perches_needed(facts, beds_per_perch=beds, bed_damage=100).value["perches"] >= 2
