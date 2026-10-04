"""Every V01-V21 has a scenario module with a matching ref, a parsed spec and consistent targets."""

import importlib

import pytest

from rsg.core.knowledge import load_validation_facts
from rsg.validation.driver import DriverCapability
from rsg.validation.results import FactDecision
from rsg.validation.scenarios import SCENARIO_MODULES, get_scenario, load_scenarios
from rsg.validation.spec import VALIDATION_IDS, ValidationCatalog, experiment_name, parse_sample_target


def test_every_validation_fact_has_its_module():
    specs = load_validation_facts()
    assert [s.id for s in specs] == list(VALIDATION_IDS)
    assert sorted(SCENARIO_MODULES) == sorted(experiment_name(s) for s in specs)
    for s in specs:
        mod = importlib.import_module(s.scenario_ref)  # names match scenario_ref exactly
        assert mod.Scenario.validation_id == s.id
        assert mod.__doc__ and "Pass criterion" in mod.__doc__


def test_load_scenarios_binds_specs(catalog, facts):
    scs = load_scenarios(catalog)
    assert list(scs) == list(VALIDATION_IDS)
    for vid, sc in scs.items():
        assert sc.spec.id == vid and sc.scenario_ref == catalog.get(vid).scenario_ref
        for fid in sc.fact_ids:
            assert fid in facts
        declared = parse_sample_target(sc.spec.test.sample_size).count
        assert sc.sample_target == declared
        assert sc.requires and all(isinstance(c, DriverCapability) for c in sc.requires)
        plan = sc.plan()
        assert plan["pass_criterion"] == sc.spec.test.pass_criterion and plan["our_procedure"]


def test_no_runs_means_every_fact_inconclusive(facts):
    for vid, sc in load_scenarios().items():
        v = sc.evaluate([], facts)
        assert v.validation_id == vid and v.passed is None
        assert {f.fact_id for f in v.facts} == set(sc.fact_ids)
        assert all(f.decision is FactDecision.INCONCLUSIVE and f.measured_value is None for f in v.facts)
        assert v.overlays(["x"], "2026-10-04") == []


def test_catalog_lookups(catalog):
    assert catalog.get("v14_boat_fall").id == "V14" == catalog.get("rsg.validation.scenarios.v14_boat_fall").id == catalog.get("v14").id
    assert catalog.owner_of("bed.damage_fully_blocked") == "V06" and catalog.owner_of("kit.iron_ingots") is None
    assert len(catalog) == 21 and len(catalog.fact_ids()) >= 21
    assert get_scenario("V03").experiment == "v03_projectile_damage"
    with pytest.raises(KeyError):
        catalog.get("V99")


def test_sample_target_parsing():
    assert parse_sample_target("50 casts").count == 50
    assert parse_sample_target("100 ingots, 3 bastions").count == 100
    assert parse_sample_target("50 strongholds, 20 dragon fights, 100 seeds").count == 50
    t = parse_sample_target("all chest tables used")
    assert t.count is None and t.unit == "all chest tables used"


def test_mismatched_sample_target_is_refused(catalog):
    from rsg.validation.scenarios.v14_boat_fall import Scenario

    class Bad(Scenario):
        sample_target = 3

    with pytest.raises(ValueError):
        Bad(catalog)


def test_offline_capabilities_are_honest():
    """Scenarios RCON cannot serve declare what they need instead of faking it."""
    scs = load_scenarios()
    for vid in ("V09", "V10", "V20"):
        assert DriverCapability.INTEGRATED_WORLD in scs[vid].requires
    assert scs["V21"].requires == frozenset({DriverCapability.GAME_DATA})


def test_validation_catalog_rejects_duplicate_fact_owners(catalog):
    specs = list(catalog)
    dup = specs[1].model_copy(update={"fact_ids": specs[0].fact_ids})
    with pytest.raises(ValueError):
        ValidationCatalog([specs[0], dup])
