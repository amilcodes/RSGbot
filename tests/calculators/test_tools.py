"""The strategist tool surface: schemas, dispatch, typed errors and availability."""

import json
import re

import pytest

from rsg.calculators import tools
from rsg.calculators.base import REGISTRY
from rsg.calculators.tools import CalculatorToolbox, ToolArgumentError, UnknownTool
from rsg.core.availability import Availability
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import CalcResult

# minimal valid arguments for every tool (tools whose parameters all have defaults use {})
MINIMAL_ARGS: dict[str, dict] = {
    "barter_expected_yield": {},
    "barter_ingots_for_target": {"targets": {"ender_pearl": 14}},
    "barter_monte_carlo": {"trials": 500},
    "barter_success_probability": {"gold_blocks": 16},
    "barter_time": {"ingots": 50, "piglins": 3},
    "dragon_perch_odds": {},
    "dragon_perches_needed": {},
    "dragon_strafe_odds": {"distance": 40},
    "explosion_damage": {"source": "bed", "distance": 2},
    "explosion_safe_distance": {"source": "creeper"},
    "explosion_table": {"source": "bed"},
    "eyes_budget": {},
    "eyes_needed": {},
    "eyes_throws_supported": {},
    "fall_damage": {"distance": 12},
    "kills_for_drops": {"mob": "blaze", "target": 7},
    "loot_scenario": {"scenario": "ruined_portal_lighter"},
    "max_safe_fall": {},
    "nether_no_fortress_inner_four": {},
    "nether_quadrant_search_order": {},
    "nether_region_info": {"x": 10, "z": -20},
    "nether_structures_monte_carlo": {"trials": 500},
    "pearls_combined_probability": {"ingots": 40, "enderman_kills": 10},
    "stronghold_distance_monte_carlo": {"trials": 1000},
    "suggest_next_throw": {"throws": [{"x": 0, "z": 0, "yaw": 45.0}]},
    "triangulate_stronghold": {"throws": [{"x": 0, "z": 0, "yaw": 45.0}, {"x": -200, "z": -200, "yaw": 50.0}]},
    "triangulation_range_error": {"aim_error_deg": 0.3, "baseline": 300, "distance": 1000},
    "triangulation_two_ray": {"x1": 0, "z1": 0, "yaw1": 0, "x2": 100, "z2": 900, "yaw2": 90},
}
NEEDS_DATA = {"loot_simulate"}


def test_every_tool_is_covered_by_this_test():
    assert set(tools.tool_names()) == set(MINIMAL_ARGS) | NEEDS_DATA


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


@pytest.mark.parametrize("style", ["anthropic", "openai_chat", "openai_responses"])
def test_descriptions_are_strict_and_self_contained(style):
    descs = tools.tool_descriptions(style)
    assert len(descs) == len(REGISTRY)
    for d in descs:
        if style == "anthropic":
            name, desc, schema = d["name"], d["description"], d["input_schema"]
        elif style == "openai_chat":
            assert d["type"] == "function"
            name, desc, schema = d["function"]["name"], d["function"]["description"], d["function"]["parameters"]
        else:
            name, desc, schema = d["name"], d["description"], d["parameters"]
        assert re.fullmatch(r"[a-z][a-z0-9_]{1,63}", name) and len(desc) > 40
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        text = json.dumps(schema)
        assert "$ref" not in text and "$defs" not in text
        assert "data" not in schema["properties"]  # context parameters never reach the model
        for node in _walk(schema):
            if "properties" in node:  # every model (top level and nested, e.g. a throw) is closed
                assert node.get("additionalProperties") is False, name


@pytest.mark.parametrize("name", sorted(MINIMAL_ARGS))
def test_every_tool_dispatches_with_minimal_args(facts, name):
    res = tools.call_tool(name, MINIMAL_ARGS[name], facts=facts)
    assert isinstance(res, CalcResult)
    json.dumps(res.model_dump(mode="json"))  # JSON-ready
    if name != "triangulation_range_error":
        assert res.fact_ids_used, name
    if res.method == "monte_carlo":
        assert res.seed is not None and res.samples


def test_toolbox_call_json_is_compact(facts):
    box = CalculatorToolbox(facts)
    out = box.call_json("barter_success_probability", {"targets": {"fire_resistance": 1}, "ingots": 45})
    assert out["value"]["probability"] == 0.886914
    assert out["method"] == "closed_form" and "barter.table_1_16_1" in out["fact_ids_used"]


def test_typed_errors(facts):
    box = CalculatorToolbox(facts)
    with pytest.raises(UnknownTool):
        box.call("no_such_tool", {})
    with pytest.raises(ToolArgumentError, match="invalid arguments"):
        box.call("kills_for_drops", {"mob": "blaze", "target": 7, "extra": 1})
    with pytest.raises(ToolArgumentError, match="invalid arguments"):
        box.call("fall_damage", {})
    with pytest.raises(ToolArgumentError, match="exactly one"):
        box.call("explosion_damage", {"distance": 1})
    with pytest.raises(NotConfigured):
        box.call("loot_simulate", {"tables": ["chests/buried_treasure"], "groups": {"iron": ["iron_ingot"]}})


def test_toolbox_injects_game_data(facts):
    data = {"chests/x": {"pools": [{"rolls": 1, "entries": [{"type": "minecraft:item", "name": "minecraft:iron_ingot"}]}]}}
    box = CalculatorToolbox(facts, game_data=data)  # type: ignore[arg-type]
    res = box.call("loot_simulate", {"tables": ["chests/x"], "groups": {"iron": ["iron_ingot"]}, "trials": 100})
    assert res.value["groups"]["iron"]["mean"] == 1.0


def test_availability_without_and_with_jar(facts, tmp_path):
    default = CalculatorToolbox.from_settings(Settings(), facts)
    reports = {r.component: r for r in default.availability()}
    assert reports["calculators"].availability is Availability.AVAILABLE
    assert reports["calculators.loot"].availability is Availability.DEGRADED
    missing = CalculatorToolbox(facts, jar_path=tmp_path / "1.16.1.jar")
    assert missing.game_data() is None
    loot_report = {r.component: r for r in missing.availability()}["calculators.loot"]
    assert loot_report.availability is Availability.DEGRADED and "not found" in loot_report.enable_hint
    # the lookup fallback still answers playbook loot questions
    assert missing.call("loot_scenario", {"scenario": "iron7_buried_treasure"}).method == "lookup"
    fake = CalculatorToolbox(facts, game_data={})  # type: ignore[arg-type]
    assert {r.component: r for r in fake.availability()}["calculators.loot"].availability is Availability.UNTESTED


def test_open_client_jar_is_marked_untested():
    assert getattr(tools.open_client_jar, "__rsg_untested__", "")
    with pytest.raises(NotConfigured):
        tools.open_client_jar(None)


def test_tool_text_is_lint_clean_against_rejected_claims():
    """Tool descriptions are prompt text for the strategist: no superseded or corrupted claim may appear."""
    from rsg.core.knowledge import lint_text_against_rejected_claims

    text = json.dumps(tools.tool_descriptions("anthropic"))
    assert lint_text_against_rejected_claims(text) == []


@pytest.mark.parametrize("name", sorted(MINIMAL_ARGS))
def test_no_tool_uses_a_rejected_fact(facts, name):
    from rsg.core.knowledge import FactStatus

    res = tools.call_tool(name, MINIMAL_ARGS[name], facts=facts)
    assert all(facts.effective_status(f) is not FactStatus.REJECTED for f in res.fact_ids_used)


# --- rejected jars, data errors, bounds and rendered descriptions -----------------------------------------------------


def _fake_jar(path, version_id):
    import zipfile

    with zipfile.ZipFile(path, "w") as z:
        if version_id is not None:
            z.writestr("version.json", json.dumps({"id": version_id, "name": version_id}))
    return path


@pytest.mark.parametrize("kind", ["wrong_version", "no_version_json", "not_a_zip"])
def test_rejected_jar_is_reported_cached_and_falls_back(facts, tmp_path, monkeypatch, kind):
    if kind == "wrong_version":
        jar = _fake_jar(tmp_path / "1.16.5.jar", "1.16.5")
    elif kind == "no_version_json":
        jar = _fake_jar(tmp_path / "odd.jar", None)
    else:
        jar = tmp_path / "corrupt.jar"
        jar.write_bytes(b"this is not a zip file")
    box = CalculatorToolbox(facts, jar_path=jar)
    report = {r.component: r for r in box.availability()}["calculators.loot"]
    assert report.availability is Availability.UNAVAILABLE
    assert "rejected" in report.detail and "1.16.1" in report.enable_hint
    assert box.jar_error is not None
    # cached: the jar is not reopened on later calls
    calls = []
    monkeypatch.setattr(tools, "open_client_jar", lambda p: calls.append(p))
    res = box.call("loot_scenario", {"scenario": "iron7_buried_treasure"})
    assert res.method == "lookup" and "rejected" in res.notes
    with pytest.raises(NotConfigured, match="rejected"):
        box.call("loot_simulate", {"tables": ["chests/buried_treasure"], "groups": {"iron": ["iron_ingot"]}})
    assert calls == []
    # barter tools are unaffected (no jar data to cross-check)
    assert box.call("barter_success_probability", {"gold_blocks": 16}).value["probability"] > 0.9


def test_barter_table_is_cross_checked_against_the_jar(facts, jar_table):
    from rsg.calculators import barter
    from rsg.calculators.base import CalculatorDataError, FactReader

    r = FactReader(facts)
    good = CalculatorToolbox(facts, game_data={barter.BARTER_TABLE_PATH: jar_table(r)})  # type: ignore[arg-type]
    rep = {x.component: x for x in good.availability()}
    assert rep["calculators.barter"].availability is Availability.UNTESTED
    assert good.call("barter_ingots_for_target", {}).value["ingot_quantiles"]["0.5"] == 44
    bad = CalculatorToolbox(facts, game_data={barter.BARTER_TABLE_PATH: jar_table(r, ender_pearl=(10, 4, 8))})  # type: ignore[arg-type]
    rep = {x.component: x for x in bad.availability()}
    assert rep["calculators.barter"].availability is Availability.UNAVAILABLE and "ender_pearl" in rep["calculators.barter"].detail
    with pytest.raises(CalculatorDataError, match="disagrees with the client jar"):
        bad.call("barter_success_probability", {"gold_blocks": 16})
    # non-barter tools still work
    assert bad.call("fall_damage", {"distance": 10}).value["planning_damage"] == 7
    # game data without the table: the check could not be made, barter stays usable, availability says so
    partial = CalculatorToolbox(facts, game_data={})  # type: ignore[arg-type]
    rep = {x.component: x for x in partial.availability()}
    assert rep["calculators.barter"].availability is Availability.DEGRADED
    assert partial.call("barter_success_probability", {"gold_blocks": 16}).value["probability"] > 0.9


def test_data_problems_are_not_argument_errors(with_facts):
    from rsg.calculators.base import CalculatorDataError

    broken_formula = CalculatorToolbox(with_facts({"fall.damage_formula": "floor(d - "}))
    with pytest.raises(CalculatorDataError) as exc:
        broken_formula.call("fall_damage", {"distance": 10})
    assert not isinstance(exc.value, ToolArgumentError)
    wrong_shape = CalculatorToolbox(with_facts({"dragon.health": "lots"}))
    with pytest.raises(CalculatorDataError):
        wrong_shape.call("dragon_perches_needed", {})
    inconsistent = CalculatorToolbox(with_facts({"barter.total_weight": 999}))
    with pytest.raises(CalculatorDataError, match="inconsistent barter facts"):
        inconsistent.call("barter_ingots_for_target", {})


def test_unbounded_arguments_are_refused_by_the_schema(facts):
    box = CalculatorToolbox(facts)
    with pytest.raises(ToolArgumentError, match="invalid arguments"):
        box.call("barter_success_probability", {"ingots": 50_000})
    with pytest.raises(ToolArgumentError, match="invalid arguments"):
        box.call("pearls_combined_probability", {"enderman_kills": 50_000})
    with pytest.raises(ToolArgumentError, match="invalid arguments"):
        box.call("barter_ingots_for_target", {"targets": {"ender_pearl": 100_000}})
    with pytest.raises(ToolArgumentError, match="invalid arguments"):
        box.call("barter_monte_carlo", {"trials": 1_000_000})
    # large but allowed values still answer
    assert box.call("pearls_combined_probability", {"enderman_kills": 1100}).value["probability"] == pytest.approx(1.0)


def test_descriptions_render_fact_placeholders(facts, with_facts):
    text = json.dumps(tools.tool_descriptions("anthropic"))
    assert "{{" not in text
    by_name = {d["name"]: d for d in tools.tool_descriptions("anthropic")}
    assert "examines an ingot for 6 s" in by_name["barter_time"]["description"]
    assert "0.16" in json.dumps(by_name["nether_structures_monte_carlo"]["input_schema"])
    slower = CalculatorToolbox(with_facts({"barter.examine_seconds": 7}))
    rendered = {d["name"]: d for d in slower.descriptions()}
    assert "examines an ingot for 7 s" in rendered["barter_time"]["description"]
    # unknown placeholders are left visible rather than silently dropped
    from rsg.calculators.base import render_fact_placeholders

    assert render_fact_placeholders("x {{no.such_fact}} y", facts) == "x {{no.such_fact}} y"
    assert render_fact_placeholders("{{recipe.gold_block_ingots}}", facts) == "9"
