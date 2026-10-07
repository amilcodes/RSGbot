"""build_strategist and LlmStrategist over a scripted client: no keys -> UNAVAILABLE, nothing fabricated."""

from __future__ import annotations

import json

import pytest

from rsg.calculators.tools import CalculatorToolbox
from rsg.core.availability import Availability
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus, MemorySink, NotConfiguredEncountered
from rsg.core.registry import STRATEGIST_FACTORY, load_factory
from rsg.core.strategist import ContextSection, Strategist, StrategistStatus, StrategistTrigger
from rsg.llm.base import LlmError, StopKind, TokenUsage, ToolCall
from rsg.llm.testing import ScriptedLlmClient, ScriptedReply
from rsg.strategist import LlmStrategist, UnavailableStrategist, build_strategist
from rsg.strategist.context import ContextInputs
from rsg.strategist.events import StrategistOutputRejected
from rsg.strategist.strategist import request_to_llm
from rsg.strategist.tools import StrategistToolbox


@pytest.fixture
def bus_sink():
    bus = EventBus(run_id="r1")
    sink = MemorySink()
    bus.add_sink(sink)
    return bus, sink


@pytest.fixture
def assembled(assembler, digest, options):
    return assembler.assemble(
        ContextInputs(trigger=StrategistTrigger.PERIODIC, stage_epoch=2, view_seq=7, phase="pearls", next_milestone="pearls.pearls_14", digest=digest, options=options)
    )


def test_registry_factory_resolves_to_build_strategist():
    assert load_factory(STRATEGIST_FACTORY) is build_strategist


async def test_no_keys_gives_unavailable_and_publishes_not_configured(ruleset, bus_sink, assembled):
    bus, sink = bus_sink
    strat = build_strategist(Settings.model_validate({"models": {"strategist_provider": "anthropic"}}), ruleset, bus, env={})
    assert isinstance(strat, UnavailableStrategist) and isinstance(strat, Strategist)
    assert strat.availability().availability is Availability.NOT_CONFIGURED
    nc = sink.of(NotConfiguredEncountered)
    assert len(nc) == 1 and nc[0].component == "strategist.anthropic" and "ANTHROPIC_API_KEY" in nc[0].what_to_set
    for _ in range(3):
        res = await strat.consult(assembled.request)
        assert res.status is StrategistStatus.UNAVAILABLE and res.directive is None
    assert len(sink.of(NotConfiguredEncountered)) == 1  # announced once
    assert strat.stats.by_status["unavailable"] == 3


@pytest.mark.parametrize(
    "models,component",
    [
        ({"strategist_provider": "openai"}, "strategist.openai"),  # no Astra id
        ({"strategist_provider": "openai", "openai_model": "gpt-6-astra"}, "strategist.openai"),  # no key
        ({"strategist_provider": "none"}, "strategist"),
    ],
)
def test_other_unconfigured_providers(ruleset, bus_sink, models, component):
    bus, sink = bus_sink
    strat = build_strategist(Settings.model_validate({"models": models}), ruleset, bus, env={})
    assert isinstance(strat, UnavailableStrategist)
    assert sink.of(NotConfiguredEncountered)[0].component == component


def test_strict_mode_raises_after_publishing(ruleset, bus_sink):
    bus, sink = bus_sink
    with pytest.raises(NotConfigured):
        build_strategist(Settings(), ruleset, bus, env={}, strict=True)
    assert len(sink.of(NotConfiguredEncountered)) == 1


def test_default_claude_code_provider_without_login_is_unavailable(ruleset, bus_sink):
    """The default (claude_code through the user's login) fails closed when the login is missing
    (the test conftest makes the login probe report "not logged in")."""
    bus, sink = bus_sink
    strat = build_strategist(Settings(), ruleset, bus, env={})
    assert isinstance(strat, UnavailableStrategist)
    nc = sink.of(NotConfiguredEncountered)
    assert len(nc) == 1 and nc[0].component == "strategist.claude_code" and "claude auth login" in nc[0].what_to_set


API = {"models": {"strategist_provider": "anthropic"}}


def test_configured_provider_builds_an_llm_strategist_with_tools(ruleset, kb):
    strat = build_strategist(Settings.model_validate(API), ruleset, env={"ANTHROPIC_API_KEY": "k"}, knowledge=kb)
    assert isinstance(strat, LlmStrategist)
    assert strat.model_id == "claude-opus-5-5"
    assert strat.availability().availability is Availability.UNTESTED
    assert "eyes_budget" in strat.toolbox.names and "knowledge_plan" in strat.toolbox.names
    subset = build_strategist(Settings.model_validate(API), ruleset, env={"ANTHROPIC_API_KEY": "k"}, facts=kb.facts, tool_names=["eyes_budget"])
    assert subset.toolbox.names == ("eyes_budget",)


def _valid(**over):
    d = {
        "stage": "pearls",
        "objectives": [],
        "risk_policy": None,
        "deadline_adjustments": [],
        "preferred_skills": ["nether.booth_barter"],
        "option_bias": [],
        "lesson_notes": [],
        "rationale": "ok",
    }
    d.update(over)
    return json.dumps(d)


async def test_ok_invalid_refusal_and_transport(kb, bus_sink, assembled):
    bus, sink = bus_sink
    client = ScriptedLlmClient(
        [
            ScriptedReply(text=_valid()),
            ScriptedReply(text=_valid(preferred_skills=["nether.loot_bastion"])),
            ScriptedReply(text=None, stop=StopKind.REFUSAL, stop_detail="refusal category=bio"),
            ScriptedReply(raise_exc=LlmError("down", provider="scripted")),
        ]
    )
    strat = LlmStrategist(client, toolbox=StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph), bus=bus, phase_table=kb.phases, known_routes=kb.retriever.cards.all_routes().keys())
    ok = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert ok.result.status is StrategistStatus.OK and ok.result.directive.based_on_stage_epoch == 2
    bad = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert bad.result.status is StrategistStatus.INVALID and bad.result.directive is None
    assert bad.parse.rejection.reason.value == "unknown_skill"
    rej = sink.of(StrategistOutputRejected)
    assert len(rej) == 1 and rej[0].reason == "unknown_skill" and rej[0].stage_epoch == 2
    refused = await strat.consult(assembled.request)
    assert refused.status is StrategistStatus.UNAVAILABLE and refused.directive is None
    down = await strat.consult(assembled.request)
    assert down.status is StrategistStatus.UNAVAILABLE
    assert strat.stats.as_dict()["by_status"] == {"ok": 1, "invalid": 1, "unavailable": 2}
    assert strat.stats.invalid_by_reason == {"unknown_skill": 1} and strat.stats.refusals == 1
    usage = strat.usage.snapshot()
    assert usage[0].calls == 3  # the transport failure produced no usage
    assert usage[0].cost_usd == 0.0 and strat.usage.unpriced_calls == 3  # scripted model has no price


async def test_bare_consult_recovers_offered_skills_from_options_text(kb, assembled):
    strat = LlmStrategist(ScriptedLlmClient([ScriptedReply(text=_valid(preferred_skills=["survival.eat"]))]), phase_table=kb.phases, known_routes=kb.retriever.cards.all_routes().keys())
    res = await strat.consult(assembled.request)  # the core protocol: no parse context
    assert res.status is StrategistStatus.OK and res.directive.preferred_skills == ("survival.eat",)
    strat = LlmStrategist(ScriptedLlmClient([ScriptedReply(text=_valid(preferred_skills=["nether.loot_bastion"]))]), phase_table=kb.phases, known_routes=kb.retriever.cards.all_routes().keys())
    assert (await strat.consult(assembled.request)).status is StrategistStatus.INVALID


async def test_scripted_tool_calls_run_through_the_toolbox(kb, assembled, digest):
    client = ScriptedLlmClient([ScriptedReply(text=_valid(), tool_calls=(ToolCall(id="k", name="knowledge_plan", arguments={"targets": {"minecraft:ender_eye": 1}}),))])
    strat = LlmStrategist(client, toolbox=StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph))
    out = await strat.consult_detailed(assembled.request, assembled.parse_context, digest=digest)
    assert out.result.status is StrategistStatus.OK
    assert json.loads(client.tool_results[0].content)["inventory_source"] == "ledger"


def test_request_split_marks_the_stable_prefix(assembled):
    llm = request_to_llm(assembled.request)
    assert llm.system == assembled.request.sections[ContextSection.PROTOCOL]
    names = [b.name for b in llm.blocks]
    assert names[0] == "GOAL" and names[-1] == "TRIGGER"
    flagged = [b.name for b in llm.blocks if b.cache_breakpoint]
    assert flagged == ["PHASE_CARD"]  # no lessons here: the card closes the stable prefix
    assert [b.name for b in llm.stable_blocks()] == ["GOAL", "PHASE_CARD"]
    assert llm.volatile_blocks()[0].name == "STATE_DIGEST"


async def test_token_usage_addition():
    a = TokenUsage(input_tokens=1, output_tokens=2, cache_read_tokens=3, cache_write_tokens=4)
    assert (a + a).total_input == 16 and (a + a).output_tokens == 4
