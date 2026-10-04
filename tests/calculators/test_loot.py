"""Loot-table engine on synthetic tables (no Mojang data), the fact fallback, and the jar-backed
figures as an untested integration test."""

import os

import numpy as np
import pytest

from rsg.calculators import loot
from rsg.calculators.loot import LootContext, LootEngine, UnsupportedLootFeature
from rsg.core.errors import NotConfigured


def item(name, weight=1, functions=(), conditions=()):
    e = {"type": "minecraft:item", "name": f"minecraft:{name}", "weight": weight}
    if functions:
        e["functions"] = list(functions)
    if conditions:
        e["conditions"] = list(conditions)
    return e


def uniform(lo, hi):
    return {"type": "minecraft:uniform", "min": float(lo), "max": float(hi)}


def set_count(spec):
    return {"function": "minecraft:set_count", "count": spec}


SYNTH = {
    "chests/simple": {"pools": [{"rolls": 2, "entries": [item("iron_ingot", functions=[set_count(uniform(1, 3))]), {"type": "minecraft:empty", "weight": 1}]}]},
    "chests/nested": {
        "pools": [
            {"rolls": uniform(1, 1), "entries": [{"type": "minecraft:loot_table", "name": "minecraft:chests/simple"}]},
            {
                "rolls": {"type": "minecraft:binomial", "n": 4, "p": 0.5},
                "entries": [item("gold_ingot", conditions=[{"condition": "minecraft:random_chance", "chance": 0.5}])],
            },
        ]
    },
    "chests/weights": {"pools": [{"rolls": 1, "entries": [item("a", weight=1), item("b", weight=3)]}]},
    "chests/composites": {
        "pools": [
            {
                "rolls": 1,
                "entries": [
                    {
                        "type": "minecraft:alternatives",
                        "children": [item("never", conditions=[{"condition": "minecraft:random_chance", "chance": 0.0}]), item("alt")],
                    }
                ],
            },
            {"rolls": 1, "entries": [{"type": "minecraft:group", "children": [item("g1"), item("g2")]}]},
            {
                "rolls": 1,
                "entries": [
                    {
                        "type": "minecraft:sequence",
                        "children": [item("s1"), item("s_stop", conditions=[{"condition": "minecraft:killed_by_player", "inverse": True}]), item("s3")],
                    }
                ],
            },
        ]
    },
    "entities/mob": {
        "pools": [
            {
                "rolls": 1,
                "entries": [
                    item(
                        "porkchop",
                        functions=[
                            set_count(uniform(1, 3)),
                            {"function": "minecraft:looting_enchant", "count": uniform(0, 1)},
                            {"function": "minecraft:limit_count", "limit": {"max": 3}},
                            {
                                "function": "minecraft:furnace_smelt",
                                "conditions": [{"condition": "minecraft:entity_properties", "entity": "this", "predicate": {"flags": {"is_on_fire": True}}}],
                            },
                            {"function": "minecraft:enchant_randomly"},
                        ],
                    )
                ],
            },
            {
                "rolls": 1,
                "conditions": [{"condition": "minecraft:killed_by_player"}],
                "entries": [item("bonus", conditions=[{"condition": "minecraft:random_chance_with_looting", "chance": 0.0, "looting_multiplier": 1.0}])],
            },
        ]
    },
    "bad/function": {"pools": [{"rolls": 1, "entries": [item("x", functions=[{"function": "minecraft:set_potion"}])]}]},
    "bad/condition": {"pools": [{"rolls": 1, "entries": [item("x", conditions=[{"condition": "minecraft:match_tool"}])]}]},
    "bad/tag": {"pools": [{"rolls": 1, "entries": [{"type": "minecraft:tag", "name": "minecraft:logs", "expand": True}]}]},
    "bad/provider": {"pools": [{"rolls": {"type": "minecraft:score", "target": "this"}, "entries": [item("x")]}]},
}


def _many(engine, path, n=20000, seed=0):
    rng = np.random.default_rng(seed)
    return [engine.roll(path, rng) for _ in range(n)]


def test_rolls_counts_and_empty_entries():
    rolls = _many(LootEngine(SYNTH), "chests/simple")
    iron = np.array([r["iron_ingot"] for r in rolls])
    assert iron.mean() == pytest.approx(2.0, abs=0.05)  # 2 rolls x 1/2 x mean 2
    assert (iron > 0).mean() == pytest.approx(0.75, abs=0.01)
    assert iron.max() == 6


def test_nested_tables_binomial_rolls_and_entry_conditions():
    rolls = _many(LootEngine(SYNTH), "chests/nested")
    assert np.mean([r["gold_ingot"] for r in rolls]) == pytest.approx(1.0, abs=0.03)
    assert np.mean([r["iron_ingot"] for r in rolls]) == pytest.approx(2.0, abs=0.05)
    assert LootEngine(SYNTH).expected_rolls("chests/nested") == pytest.approx(3.0)


def test_weights():
    rolls = _many(LootEngine(SYNTH), "chests/weights")
    assert np.mean([r["b"] for r in rolls]) == pytest.approx(0.75, abs=0.01)


def test_composite_entries():
    out = LootEngine(SYNTH).roll("chests/composites", np.random.default_rng(1))
    assert out["alt"] == 1 and out["never"] == 0
    assert out["g1"] + out["g2"] == 1  # a group contributes its children as weighted choices
    assert out["s1"] + out["s3"] == 1 and out["s_stop"] == 0  # the sequence stops at the failing child


def test_mob_functions_and_context():
    plain = _many(LootEngine(SYNTH), "entities/mob", 4000)
    assert np.mean([r["porkchop"] for r in plain]) == pytest.approx(2.0, abs=0.05)
    assert all(r["cooked_porkchop"] == 0 and r["bonus"] == 0 for r in plain)
    looted = _many(LootEngine(SYNTH, context=LootContext(looting=3, on_fire=True)), "entities/mob", 4000)
    assert all(r["porkchop"] == 0 and 1 <= r["cooked_porkchop"] <= 3 for r in looted)  # smelted, capped at 3
    assert np.mean([r["bonus"] for r in looted]) == pytest.approx(1.0)  # chance 0 + 3 x 1.0
    not_player = _many(LootEngine(SYNTH, context=LootContext(killed_by_player=False, looting=3)), "entities/mob", 200)
    assert all(r["bonus"] == 0 for r in not_player)


@pytest.mark.parametrize("path", ["bad/function", "bad/condition", "bad/tag", "bad/provider"])
def test_unsupported_features_fail_loudly(path):
    with pytest.raises(UnsupportedLootFeature):
        LootEngine(SYNTH).roll(path, np.random.default_rng(0))


def test_missing_table():
    with pytest.raises(KeyError):
        LootEngine(SYNTH).roll("chests/nope", np.random.default_rng(0))


def test_loot_simulate_needs_data(facts):
    with pytest.raises(NotConfigured) as err:
        loot.loot_simulate(facts, tables=["chests/simple"], groups={"iron": ["iron_ingot"]})
    assert err.value.config_key == "paths.client_jar_path"


def test_loot_simulate_on_synthetic_data(facts):
    res = loot.loot_simulate(
        facts,
        tables=["chests/simple", "chests/weights"],
        groups={"iron": ["iron_ingot"], "letters": ["a", "b"]},
        at_least={"iron": 3},
        extra_uniform={"iron_ingot": (1, 1)},
        trials=5000,
        seed=4,
        data=SYNTH,
    )
    assert res.value["groups"]["letters"]["mean"] == 1.0
    assert res.value["groups"]["iron"]["mean"] == pytest.approx(3.0, abs=0.08)
    assert 0 < res.value["groups"]["iron"]["p_at_least"] < 1
    assert res.method == "monte_carlo" and res.seed == 4
    with pytest.raises(ValueError):
        loot.loot_simulate(facts, tables=["chests/simple"], groups={"iron": ["iron_ingot"]}, at_least={"gold": 1}, data=SYNTH)


def test_loot_scenario_falls_back_to_calculated_facts(facts):
    expected = {
        "iron7_village_weaponsmith_plus_golem": 0.31,
        "iron7_shipwreck_treasure": 0.61,
        "iron7_buried_treasure": 0.74,
        "iron7_shipwreck_and_buried": 0.97,
        "ruined_portal_lighter": 0.73,
        "ruined_portal_gold_armour": 0.61,
    }
    for scenario, p in expected.items():
        res = loot.loot_scenario(facts, scenario=scenario)
        assert res.method == "lookup" and res.value["probability"] == p and res.value["simulated"] is False
        assert "not a fresh simulation" in res.notes


def test_loot_scenario_simulates_when_data_is_given(facts):
    data = {
        "chests/buried_treasure": {"pools": [{"rolls": 1, "entries": [item("iron_ingot", functions=[set_count(uniform(5, 10))])]}]},
        "chests/village/village_weaponsmith": {"pools": [{"rolls": 1, "entries": [item("iron_ingot", functions=[set_count(4)])]}]},
    }
    bt = loot.loot_scenario(facts, scenario="iron7_buried_treasure", data=data, trials=6000, seed=1)
    assert bt.method == "monte_carlo" and bt.value["probability"] == pytest.approx(4 / 6, abs=0.02)
    assert bt.value["fact_reference"] == 0.74
    golem = loot.loot_scenario(facts, scenario="iron7_village_weaponsmith_plus_golem", data=data, trials=500)
    assert golem.value["probability"] == 1.0  # 4 + golem drop (3..5 from the fact) >= 7
    assert "golem.iron_drop_range" in golem.fact_ids_used


JAR = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")


@pytest.mark.untested_integration
@pytest.mark.skipif(not JAR, reason="needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
@pytest.mark.parametrize("scenario", sorted(loot.SCENARIOS))
def test_real_tables_reproduce_researchers_figures(facts, scenario):
    from rsg.calculators.tools import open_client_jar

    data = open_client_jar(JAR)
    res = loot.loot_scenario(facts, scenario=scenario, data=data, trials=20000, seed=11)
    assert res.value["probability"] == pytest.approx(res.value["fact_reference"], abs=0.03)
