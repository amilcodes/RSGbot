"""Pricing / LlmUsage accounting, and build_strategist_loop wiring end to end on a bus."""

from __future__ import annotations

import json

import pytest

from rsg.core.config import Settings
from rsg.core.directive import Directive
from rsg.core.events import Death, DirectiveDropped, EventBus, LessonCandidateWritten, MemorySink, NotConfiguredEncountered, StrategistCalled
from rsg.core.records import LlmUsage
from rsg.core.strategist import StrategistTrigger
from rsg.llm.base import TokenUsage
from rsg.llm.pricing import ASTRA_LIST_PRICE, CACHE_WRITE_MULTIPLIER_1H, PRICES, ModelPrice, cost_usd, price_for
from rsg.llm.testing import ScriptedLlmClient, ScriptedReply
from rsg.llm.usage import UsageMeter
from rsg.strategist import LlmStrategist, SchedulerConfig, StrategistState, build_strategist, build_strategist_loop


def test_opus_price_and_cache_rates():
    u = TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000, cache_write_tokens=1_000_000)
    assert cost_usd("claude-opus-5-5", u) == pytest.approx(4 + 20 + 0.20 + 5.0)
    assert cost_usd("claude-fable-5-1", u) == pytest.approx(10 + 50 + 0.25 + 12.5)
    assert cost_usd("unknown-model", u) is None
    assert price_for("gpt-6-astra", provider="openai") is ASTRA_LIST_PRICE and ASTRA_LIST_PRICE.estimate_only
    assert price_for("gpt-6-astra") is None  # provider matters
    assert set(PRICES) >= {"claude-opus-5-5", "claude-fable-5-1"}


def test_usage_meter_rows_for_the_attempt_record():
    m = UsageMeter()
    c = m.add("anthropic", "claude-opus-5-5", TokenUsage(input_tokens=1000, output_tokens=200, cache_read_tokens=3000, cache_write_tokens=0))
    m.add("anthropic", "claude-opus-5-5", TokenUsage(input_tokens=500, output_tokens=100))
    m.add("scripted", "x", TokenUsage(input_tokens=5))
    rows = m.snapshot()
    assert all(isinstance(r, LlmUsage) for r in rows)
    opus = next(r for r in rows if r.model == "claude-opus-5-5")
    assert opus.calls == 2 and opus.tokens_in == 4500 and opus.tokens_out == 300 and opus.cached_tokens == 3000
    assert c == pytest.approx((1000 * 4 + 200 * 20 + 3000 * 0.2) / 1e6)
    assert m.unpriced_calls == 1 and m.total_cost_usd == pytest.approx(opus.cost_usd)
    custom = UsageMeter({"m": ModelPrice(input=1, output=1)})
    assert custom.add("p", "m", TokenUsage(input_tokens=1_000_000)) == pytest.approx(1.0)


def test_one_hour_cache_writes_are_priced_at_twice_input():
    assert CACHE_WRITE_MULTIPLIER_1H == 2.0
    five = TokenUsage(cache_write_tokens=1_000_000)
    hour = TokenUsage(cache_write_tokens=1_000_000, cache_write_1h_tokens=1_000_000)
    mixed = TokenUsage(cache_write_tokens=1_000_000, cache_write_1h_tokens=250_000)
    assert cost_usd("claude-opus-5-5", five) == pytest.approx(5.0)
    assert cost_usd("claude-opus-5-5", hour) == pytest.approx(8.0)
    assert cost_usd("claude-opus-5-5", mixed) == pytest.approx(0.75 * 5.0 + 0.25 * 8.0)
    assert (five + hour).cache_write_1h_tokens == 1_000_000


def test_usage_meter_meters_rounds_and_counts_incomplete_calls():
    m = UsageMeter()
    r1 = m.add_round("anthropic", "claude-opus-5-5", TokenUsage(input_tokens=1_000_000))
    assert r1 == pytest.approx(4.0)
    m.count_call("anthropic", "claude-opus-5-5", complete=False)  # cancelled after one billed round
    m.add_round("anthropic", "claude-opus-5-5", TokenUsage(output_tokens=1_000_000))
    m.count_call("anthropic", "claude-opus-5-5")
    row = m.snapshot()[0]
    assert row.calls == 2 and row.cost_usd == pytest.approx(24.0) and m.incomplete_calls == 1
    assert m.total_usage.output_tokens == 1_000_000


async def test_the_strategist_meters_each_round_once():
    client = ScriptedLlmClient(
        [ScriptedReply(text=_answer(), tool_calls=(), usage=TokenUsage(input_tokens=10, output_tokens=5))]
    )
    strat = LlmStrategist(client)
    from rsg.core.strategist import ContextSection, StrategistRequest, TOP_LEVEL_GOAL

    req = StrategistRequest(
        trigger=StrategistTrigger.OPERATOR,
        stage_epoch=0,
        view_seq=0,
        next_milestone="m",
        sections={s: "x" for s in ContextSection} | {ContextSection.GOAL: f"{TOP_LEVEL_GOAL}\nNext milestone: m"},
    )
    await strat.consult(req)
    row = strat.usage.snapshot()[0]
    assert row.calls == 1 and row.tokens_in == 10 and row.tokens_out == 5


def _answer() -> str:
    return json.dumps(
        {
            "stage": "pearls",
            "objectives": [],
            "risk_policy": None,
            "deadline_adjustments": [],
            "preferred_skills": [],
            "option_bias": [],
            "lesson_notes": [],
            "rationale": "go",
        }
    )


async def test_build_strategist_loop_end_to_end(kb, ruleset, tmp_path, digest, options):
    settings = Settings.model_validate({"paths": {"lessons_dir": str(tmp_path)}})
    bus = EventBus(run_id=ruleset.run_id)
    sink = MemorySink()
    bus.add_sink(sink)
    got: list[Directive] = []
    strat = LlmStrategist(ScriptedLlmClient([ScriptedReply(text=_answer())]), bus=bus)
    sched = build_strategist_loop(
        strat,
        settings,
        ruleset,
        bus,
        knowledge=kb,
        state=lambda: StrategistState(phase="pearls", stage_epoch=2, next_milestone="pearls.pearls_14"),
        digest=lambda: digest,
        options=lambda: options,
        on_directive=got.append,
        config=SchedulerConfig(debounce_s=0.0),
    )
    bus.publish(Death(cause="lava", dimension="nether", position=None, phase="pearls", recoverable=False))
    rec = await sched.process_pending()
    assert rec.trigger is StrategistTrigger.DEATH and rec.delivered and len(got) == 1
    assert sink.of(LessonCandidateWritten)  # the death became a reviewable candidate
    assert list(tmp_path.glob("L-*.json"))
    assert sink.of(StrategistCalled)[0].status == "ok"


async def test_unconfigured_stack_fabricates_nothing(kb, ruleset, tmp_path, digest):
    settings = Settings.model_validate({"paths": {"lessons_dir": str(tmp_path)}})
    bus = EventBus(run_id="r")
    sink = MemorySink()
    bus.add_sink(sink)
    got: list[Directive] = []
    strat = build_strategist(settings, ruleset, bus, env={}, knowledge=kb)
    sched = build_strategist_loop(
        strat,
        settings,
        ruleset,
        bus,
        knowledge=kb,
        state=lambda: StrategistState(phase=None, stage_epoch=0, next_milestone="ow.logs"),
        digest=lambda: digest,
        on_directive=got.append,
    )
    for trig in (StrategistTrigger.STARTUP, StrategistTrigger.OPERATOR):
        rec = await sched.call_now(trig)
        assert rec.status.value == "unavailable" and rec.directive is None
    assert got == [] and not sink.of(DirectiveDropped)
    assert len(sink.of(NotConfiguredEncountered)) == 1
