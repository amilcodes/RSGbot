"""Formula evaluator safety and SimRules resolution against the core facts."""

import math

import pytest

from rsg.bodies.sim.formula import FormulaError, evaluate
from rsg.bodies.sim.rules import SIM_FACTS_PATH, SimRules, load_sim_facts
from rsg.core.knowledge import FactBase, FactStatus, lint_fact_dict


@pytest.fixture(scope="module")
def rules() -> SimRules:
    return SimRules()


def test_sim_tables_lint_clean_and_namespaced():
    import yaml

    doc = yaml.safe_load(SIM_FACTS_PATH.read_text())
    assert doc["version"] == "1.16.1"
    for raw in doc["facts"]:
        assert raw["id"].startswith("sim."), raw["id"]
        assert lint_fact_dict(raw) == []
    fb = load_sim_facts()
    core = FactBase.load_core()
    assert set(core.ids()) <= set(fb.ids())


def test_formula_grammar_and_refusals():
    assert evaluate("floor(d - 3)", d=10.7) == 7
    assert evaluate("1/(3 + c)", c=0) == pytest.approx(1 / 3)
    assert evaluate("min(D, D/2 + 1)", D=43) == 22.5
    assert evaluate("impact = (1 - d/(2P)) * exposure; damage = 7 * P * (impact^2 + impact) + 1", P=3, d=0, exposure=1) == 43
    for bad in ("__import__('os')", "a.b", "[1,2]", "x if y else z", "open('f')", "2 ** lambda: 1", "True"):
        with pytest.raises(FormulaError):
            evaluate(bad, a=1, x=1, y=1, z=1)
    with pytest.raises(FormulaError):
        evaluate("floor(d - 3)")  # missing variable


def test_explosion_damage_reproduces_the_fact_tables(rules):
    bed = rules.value("bed.damage_easy_unshielded")
    power = rules.explosion_powers["bed"]
    for dist, expect in bed.items():
        assert rules.easy_scale(rules.explosion_raw(power, float(dist), 1.0)) == pytest.approx(float(expect), abs=0.05)
    assert rules.easy_scale(rules.explosion_raw(power, 0.0, 0.0)) == pytest.approx(rules.num("bed.damage_fully_blocked"))
    creeper = rules.value("creeper.damage_easy")
    for dist, expect in creeper.items():
        assert rules.easy_scale(rules.explosion_raw(rules.explosion_powers["creeper"], float(dist), 1.0)) == pytest.approx(float(expect), abs=0.05)
    assert rules.explosion_raw(3, 6.0, 1.0) == 0.0  # beyond 2 x power


def test_fall_and_easy_rule_from_facts(rules):
    # budgeted with the game's ceil(d - 3) (sim.conservatism.fall_damage_ceil)
    assert [rules.fall_damage(d) for d in (0, 3, 3.9, 4, 10, 23.5)] == [0, 0, 1, 1, 7, 21]
    assert rules.fall_damage(rules.num("fall.lethal_distance")) >= 20
    # Normal mob damage in sim.mobs scaled by the Easy rule reproduces the explicit Easy facts
    assert rules.easy_scale(rules.mobs["enderman"]["damage"]) == rules.num("enderman.damage_easy")
    assert rules.easy_scale(rules.mobs["piglin"]["damage"]) == rules.num("piglin.sword_damage_easy")
    assert rules.easy_scale(rules.mobs["blaze"]["damage"]) == rules.num("blaze.melee_damage_easy")
    assert rules.easy_scale(rules.mobs["zombie"]["damage"]) == 2.5


def test_conservative_values_and_policy_fallbacks():
    r = SimRules()
    assert r.value("fire_resistance.blocks_blaze_fireball") is False  # conflicting -> conservative
    assert r.value("daycycle.sleep_window_start_tick") == 12542
    assert "fire_resistance.blocks_blaze_fireball" in r.describe()["conservative_used"]
    # untested safety-relevant policy string -> the harsh behaviour: the boat never helps
    assert r.boat_fall_exceptions is None and not r.boat_cancels_fall(20.0)
    assert "boat.fall_immunity_exceptions" in r.describe()["harsh_policies"]
    # overriding (or validating) the fact restores the cited exceptions
    rb = SimRules(r.facts, overrides={"boat.fall_immunity_exceptions": [12, 13, 49, 51]})
    assert rb.boat_fall_exceptions == (12, 13, 49, 51) and rb.boat_cancels_fall(20.0) and not rb.boat_cancels_fall(12.5)
    # the untested perched-dragon bed damage resolves to its conservative 0
    assert r.dragon_bed_damage_perched() == 0.0
    assert "dragon.bed_damage_perched" in r.describe()["harsh_policies"]
    assert SimRules(r.facts, overrides={"dragon.bed_damage_perched": None}).dragon_bed_damage_perched() is None
    r2 = SimRules(overrides={"fire_resistance.blocks_blaze_fireball": True})
    assert r2.value("fire_resistance.blocks_blaze_fireball") is True
    assert r2.describe()["overrides"] == ["fire_resistance.blocks_blaze_fireball"]


def test_derived_constants(rules):
    assert rules.creeper_fuse_ticks == 30 and rules.creeper_trigger_blocks == 3 and rules.creeper_cancel_blocks == 7
    assert rules.blaze_cycle == {"charge": 60, "fireballs": 3, "spacing": 6, "rest": 100}
    assert rules.smelt_ticks == 200 and rules.barter_examine_ticks == 120 and rules.item_despawn_ticks == 6000
    assert sum(w for _, w, _, _ in rules.barter_entries) == rules.num("barter.total_weight")
    assert rules.perch_probability(0) == pytest.approx(1 / 3) and rules.perch_probability(10) == pytest.approx(1 / 13)
    assert rules.armor_reduce(5, 15) == pytest.approx(2.5)
    assert rules.cooldown_multiplier(25, 0.8) == pytest.approx(1.0)
    assert rules.cooldown_multiplier(0, 0.8) == pytest.approx(0.2 + (0.5 / 25) ** 2 * 0.8)
    assert rules.mob_reach(0.6, 0.6) == pytest.approx(math.sqrt(1.44 + 0.6))
    assert rules.status("dragon.breath_damage_per_second") is FactStatus.CONFLICTING
