"""Tool dispatch: calculators and the goal-graph planner, errors as tool results, events."""

from __future__ import annotations

import json

import pytest

from rsg.calculators.tools import CalculatorToolbox, tool_names
from rsg.core.events import EventBus, MemorySink
from rsg.knowledge import GoalGraph
from rsg.llm.base import ToolCall
from rsg.strategist.events import StrategistToolCalled
from rsg.strategist.tools import PLAN_TOOL_NAME, StrategistToolbox, inventory_from_digest


@pytest.fixture
def bus_sink():
    bus = EventBus(run_id="t")
    sink = MemorySink()
    bus.add_sink(sink)
    return bus, sink


@pytest.fixture
def toolbox(kb, bus_sink):
    return StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph, bus=bus_sink[0])


def test_specs_cover_every_calculator_and_the_planner_sorted(toolbox):
    specs = toolbox.specs()
    names = [s.name for s in specs]
    assert names == sorted(names)
    assert set(names) == set(tool_names()) | {PLAN_TOOL_NAME}
    assert len(names) == len(tool_names()) + 1
    for s in specs:
        assert s.input_schema["type"] == "object" and s.description
    assert toolbox.specs() == specs  # deterministic (stable cache prefix)


async def test_calculator_dispatch_returns_numbers_with_fact_ids(toolbox, bus_sink):
    res = await toolbox.execute(ToolCall(id="c1", name="eyes_budget", arguments={"eyes": 14, "throws": 4}))
    assert not res.is_error and res.call_id == "c1"
    payload = json.loads(res.content)
    assert payload["value"]["eyes"] == 14 and 0.99 < payload["value"]["probability"] < 0.995
    assert "eye.shatter_chance" in payload["fact_ids_used"]
    ev = bus_sink[1].of(StrategistToolCalled)
    assert len(ev) == 1 and ev[0].tool == "eyes_budget" and not ev[0].is_error and "eye.shatter_chance" in ev[0].fact_ids_used


async def test_barter_numbers_come_from_the_calculator(toolbox):
    res = await toolbox.execute(ToolCall(id="c2", name="barter_ingots_for_target", arguments={"targets": {"ender_pearl": 12}}))
    assert not res.is_error
    payload = json.loads(res.content)
    assert "barter.pearl.weight" in payload["fact_ids_used"]


@pytest.mark.parametrize(
    "call,needle",
    [
        (ToolCall(id="x", name="no_such_tool", arguments={}), "unknown tool"),
        (ToolCall(id="x", name="eyes_budget", arguments={"eyes": "many"}), "invalid arguments"),
        (ToolCall(id="x", name="eyes_budget", arguments={"bogus": 1}), "invalid arguments"),
        (ToolCall(id="x", name="eyes_budget", arguments={}, argument_error="tool input was not a JSON object"), "invalid arguments"),
    ],
)
async def test_errors_become_error_results(toolbox, bus_sink, call, needle):
    res = await toolbox.execute(call)
    assert res.is_error and needle in res.content
    assert bus_sink[1].of(StrategistToolCalled)[-1].is_error


async def test_loot_simulation_without_jar_is_unavailable_not_guessed(toolbox):
    res = await toolbox.execute(
        ToolCall(id="l", name="loot_simulate", arguments={"tables": ["chests/ruined_portal"], "groups": {"lighter": ["flint_and_steel"]}})
    )
    assert res.is_error
    assert "unavailable" in res.content and "do not guess" in res.content


async def test_plan_tool_uses_the_verified_inventory_when_have_is_omitted(toolbox, digest):
    inv = inventory_from_digest(digest)
    assert inv == {"gold_ingot": 40, "ender_pearl": 6, "bread": 5}
    run = toolbox.executor(inv)
    res = await run(ToolCall(id="p", name=PLAN_TOOL_NAME, arguments={"targets": {"minecraft:ender_eye": 2}}))
    assert not res.is_error
    payload = json.loads(res.content)
    assert payload["inventory_source"] == "ledger"  # M01's label: verified, from the digest
    assert "have_source" not in payload  # one provenance label only
    unknown = await toolbox.executor(None)(ToolCall(id="p2", name=PLAN_TOOL_NAME, arguments={"targets": {"minecraft:shield": 1}}))
    assert json.loads(unknown.content)["inventory_source"] == "unknown_planned_as_empty"
    given = await run(ToolCall(id="p3", name=PLAN_TOOL_NAME, arguments={"targets": {"minecraft:shield": 1}, "have": {"minecraft:iron_ingot": 1}}))
    assert json.loads(given.content)["inventory_source"] == "have_argument"  # a hypothetical, never "verified"
    null_have = await run(ToolCall(id="p4", name=PLAN_TOOL_NAME, arguments={"targets": {"minecraft:shield": 1}, "have": None}))
    assert json.loads(null_have.content)["inventory_source"] == "ledger"


async def test_plan_tool_argument_errors(toolbox):
    res = await toolbox.execute(ToolCall(id="p", name=PLAN_TOOL_NAME, arguments={}))
    assert res.is_error and "targets" in res.content
    res = await toolbox.execute(ToolCall(id="p", name=PLAN_TOOL_NAME, arguments={"targets": {"minecraft:shield": 1}, "extra": 1}))
    assert res.is_error


def test_inventory_from_digest_is_none_when_unknown():
    assert inventory_from_digest(None) is None
    assert inventory_from_digest({"inventory": {"known": False, "items": None}}) is None
    assert inventory_from_digest({"inventory": {"known": True, "items": {"a": 1, "b": -1, "c": True}}}) == {"a": 1}


async def test_results_are_truncated_and_inline_mode_works(kb):
    tb = StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph, result_max_chars=50, run_in_thread=False)
    res = await tb.execute(ToolCall(id="c", name="eyes_budget", arguments={}))
    assert "[truncated" in res.content and not res.is_error


def test_subset_and_unknown_names(kb):
    tb = StrategistToolbox(CalculatorToolbox(kb.facts), GoalGraph(kb.facts), names=["eyes_budget", PLAN_TOOL_NAME])
    assert tb.names == (PLAN_TOOL_NAME, "eyes_budget") or tb.names == tuple(sorted(["eyes_budget", PLAN_TOOL_NAME]))
    with pytest.raises(ValueError):
        StrategistToolbox(CalculatorToolbox(kb.facts), None, names=[PLAN_TOOL_NAME])
    assert StrategistToolbox(None, None).specs() == ()


def test_availability_reports(toolbox):
    reps = toolbox.availability()
    assert reps[0].component == "strategist.tools"
    assert any(r.component == "calculators.loot" for r in reps)
