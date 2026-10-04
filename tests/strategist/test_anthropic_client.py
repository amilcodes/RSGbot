"""AnthropicClient through the real ``anthropic`` SDK over a mocked HTTP transport (no network, no key)."""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx2
import pytest

from rsg.calculators.tools import CalculatorToolbox
from rsg.core.availability import Availability
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.strategist import StrategistStatus, StrategistTrigger
from rsg.llm.anthropic_client import FALLBACK_BETA, AnthropicClient, AnthropicClientConfig, anthropic_availability
from rsg.llm.base import LlmError, LlmTimeout, StopKind, ToolCall, ToolResult
from rsg.llm.testing import anthropic_message, anthropic_text, anthropic_tool_use
from rsg.strategist.context import ContextInputs
from rsg.strategist.parse import DIRECTIVE_OUTPUT_SCHEMA
from rsg.strategist.strategist import LlmStrategist
from rsg.strategist.tools import StrategistToolbox

KEY_ENV = {"ANTHROPIC_API_KEY": "sk-test-not-a-real-key"}


class Recorder:
    """A MockTransport handler serving queued responses and recording requests."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            status, body = item
            return httpx2.Response(status, json=body)
        return httpx2.Response(200, json=item)

    def body(self, i: int) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def _client(rec: Recorder, ruleset, **cfg: Any) -> AnthropicClient:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(rec))
    return AnthropicClient.from_settings(Settings(), ruleset, env=KEY_ENV, http_client=http, config=AnthropicClientConfig(**cfg))


@pytest.fixture
def assembled(assembler, digest, options):
    return assembler.assemble(
        ContextInputs(
            trigger=StrategistTrigger.PERIODIC,
            stage_epoch=2,
            view_seq=7,
            phase="pearls",
            next_milestone="pearls.pearls_14",
            digest=digest,
            options=options,
        )
    )


@pytest.fixture
def strategist_factory(kb, ruleset) -> Callable[..., tuple[LlmStrategist, Recorder]]:
    def make(responses: list[Any], **cfg: Any) -> tuple[LlmStrategist, Recorder]:
        rec = Recorder(responses)
        tools = StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph)
        return LlmStrategist(_client(rec, ruleset, **cfg), toolbox=tools, phase_table=kb.phases, known_routes=kb.retriever.cards.all_routes().keys()), rec

    return make


VALID = {
    "stage": "pearls",
    "objectives": [{"kind": "milestone", "target": "pearls.pearls_14", "priority": 9, "params": []}],
    "risk_policy": None,
    "deadline_adjustments": [],
    "preferred_skills": ["nether.booth_barter"],
    "option_bias": [],
    "lesson_notes": [],
    "rationale": "Keep bartering.",
}


def test_not_configured_without_key(ruleset):
    with pytest.raises(NotConfigured) as exc:
        AnthropicClient.from_settings(Settings(), ruleset, env={})
    assert exc.value.env_var == "ANTHROPIC_API_KEY"
    rep = anthropic_availability(Settings(), env={})
    assert rep.availability is Availability.NOT_CONFIGURED
    assert anthropic_availability(Settings(), env=KEY_ENV).availability is Availability.UNTESTED


def test_role_without_llm_grant_is_refused():
    evaluator = Ruleset.for_mode(RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR, tier=TimingTier.PAUSE)
    with pytest.raises(PrivilegedChannelForbidden):
        AnthropicClient.from_settings(Settings(), evaluator, env=KEY_ENV)


def test_key_env_name_is_configurable(ruleset):
    s = Settings.model_validate({"models": {"anthropic_api_key_env": "MY_CLAUDE_KEY", "anthropic_model": "claude-fable-5-1", "anthropic_effort": "xhigh"}})
    c = AnthropicClient.from_settings(s, ruleset, env={"MY_CLAUDE_KEY": "k"})
    assert c.model == "claude-fable-5-1" and c.config.effort == "xhigh"


async def test_round_trip_with_tool_use_caching_and_structured_output(strategist_factory, assembled):
    first = anthropic_message(
        [
            {"type": "thinking", "thinking": "", "signature": "sig-1"},
            anthropic_tool_use("eyes_budget", {"eyes": 14, "throws": 4}, tool_id="toolu_A"),
        ],
        stop_reason="tool_use",
        usage={"input_tokens": 1000, "output_tokens": 50, "cache_creation_input_tokens": 9000, "cache_read_input_tokens": 0},
    )
    second = anthropic_message(
        [{"type": "thinking", "thinking": "", "signature": "sig-2"}, anthropic_text(VALID)],
        usage={"input_tokens": 300, "output_tokens": 120, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 9000},
    )
    strat, rec = strategist_factory([first, second])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    res = out.result
    assert res.status is StrategistStatus.OK, res.error
    d = res.directive
    assert d.model_id == "claude-opus-5-5" and d.based_on_stage_epoch == 2 and d.preferred_skills == ("nether.booth_barter",)
    assert res.tokens_in == 1000 + 9000 + 300 + 9000 and res.tokens_out == 170 and res.cached_tokens == 9000
    assert res.cost_usd == pytest.approx((1300 * 4 + 170 * 20 + 9000 * 0.20 + 9000 * 5.0) / 1e6)
    assert strat.usage.snapshot()[0].calls == 1 and strat.stats.tool_calls == 1

    assert len(rec.requests) == 2
    req0 = rec.requests[0]
    assert req0.url.path == "/v1/messages"
    assert FALLBACK_BETA in req0.headers.get("anthropic-beta", "")
    b0 = rec.body(0)
    assert b0["model"] == "claude-opus-5-5"
    assert b0["thinking"] == {"type": "adaptive"}
    assert b0["output_config"]["effort"] == "high"
    assert b0["output_config"]["format"] == {"type": "json_schema", "schema": DIRECTIVE_OUTPUT_SCHEMA}
    assert b0["fallbacks"] == "default"
    assert "tool_choice" not in b0  # never forced
    assert b0["system"][0]["cache_control"] == {"type": "ephemeral"} and b0["system"][0]["text"].startswith("rsg-agent strategist protocol")
    user = b0["messages"][0]["content"]
    assert len(user) == 2
    assert user[0]["cache_control"] == {"type": "ephemeral"} and "## GOAL" in user[0]["text"] and "## PHASE_CARD" in user[0]["text"]
    assert "cache_control" not in user[1] and user[1]["text"].startswith("## STATE_DIGEST")
    names = [t["name"] for t in b0["tools"]]
    assert names == sorted(names) and "eyes_budget" in names and "knowledge_plan" in names

    b1 = rec.body(1)
    assert b1["tools"] == b0["tools"] and b1["system"] == b0["system"]  # cache prefix unchanged
    assistant = b1["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}  # echoed unchanged
    tool_msg = b1["messages"][2]
    assert tool_msg["role"] == "user" and tool_msg["content"][0]["tool_use_id"] == "toolu_A"
    assert tool_msg["content"][0]["is_error"] is False
    assert "probability" in tool_msg["content"][0]["content"]


async def test_refusal_is_unavailable_with_no_directive(strategist_factory, assembled):
    refusal = anthropic_message([], stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": "declined"})
    strat, _ = strategist_factory([refusal])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.UNAVAILABLE and out.result.directive is None
    assert "cyber" in out.result.error and strat.stats.refusals == 1
    assert out.response.stop is StopKind.REFUSAL


async def test_truncated_output_is_invalid_not_repaired(strategist_factory, assembled):
    cut = anthropic_message([anthropic_text('{"stage": "pearls", "object')], stop_reason="max_tokens")
    strat, _ = strategist_factory([cut])
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.INVALID and res.directive is None
    assert strat.stats.invalid_by_reason["truncated"] == 1


async def test_invalid_json_answer_is_counted(strategist_factory, assembled):
    strat, _ = strategist_factory([anthropic_message([anthropic_text("I think we should barter.")])])
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.INVALID and strat.stats.invalid_by_reason["not_json"] == 1


@pytest.mark.parametrize(
    "status,retryable",
    [(500, True), (529, True), (429, True), (401, False), (400, False), (404, False)],
)
async def test_http_errors_map_to_llm_error(ruleset, assembled, status, retryable):
    body = {"type": "error", "error": {"type": "api_error", "message": "boom"}}
    rec = Recorder([(status, body)])
    client = _client(rec, ruleset)
    from rsg.strategist.strategist import request_to_llm

    async def never(call: ToolCall) -> ToolResult:
        raise AssertionError("no tools expected")

    with pytest.raises(LlmError) as exc:
        await client.complete(request_to_llm(assembled.request), never)
    assert exc.value.retryable is retryable and exc.value.status_code == status
    assert len(rec.requests) == 1  # max_retries=0: the scheduler re-triggers instead


async def test_transport_failure_and_timeout(ruleset, assembled, kb):
    strat = LlmStrategist(_client(Recorder([httpx2.ConnectError("down")]), ruleset))
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.UNAVAILABLE and res.directive is None and strat.stats.transport_errors == 1
    strat = LlmStrategist(_client(Recorder([httpx2.ReadTimeout("slow")]), ruleset))
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.TIMEOUT
    from rsg.strategist.strategist import request_to_llm

    with pytest.raises(LlmTimeout):
        await _client(Recorder([httpx2.ReadTimeout("slow")]), ruleset).complete(request_to_llm(assembled.request), None)  # type: ignore[arg-type]


async def test_last_round_sends_tool_choice_none_and_tool_limit(strategist_factory, assembled):
    use = anthropic_message([anthropic_tool_use("eyes_budget", {})], stop_reason="tool_use")
    strat, rec = strategist_factory([use, use])
    strat.max_tool_rounds = 1
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert rec.body(1)["tool_choice"] == {"type": "none"}
    assert "tool_choice" not in rec.body(0)
    assert out.response.stop is StopKind.TOOL_LIMIT and out.result.status is StrategistStatus.INVALID


async def test_tool_call_budget_gives_error_results(strategist_factory, assembled):
    two = anthropic_message(
        [anthropic_tool_use("eyes_budget", {}, tool_id="t1"), anthropic_tool_use("eyes_budget", {"eyes": 16}, tool_id="t2")],
        stop_reason="tool_use",
    )
    strat, rec = strategist_factory([two, anthropic_message([anthropic_text(VALID)])])
    strat.max_tool_calls = 1
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.OK
    results = rec.body(1)["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]  # every tool_use gets exactly one result
    assert results[0]["is_error"] is False and results[1]["is_error"] is True and "budget" in results[1]["content"]
    assert rec.body(1)["tool_choice"] == {"type": "none"}  # no calls left: answer now


async def test_fallback_served_model_is_reported(strategist_factory, assembled):
    strat, _ = strategist_factory([anthropic_message([anthropic_text(VALID)], model="claude-opus-4-8")])
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.OK and res.model_id == "claude-opus-4-8" and res.directive.model_id == "claude-opus-4-8"


async def test_without_fallbacks_uses_the_plain_endpoint(kb, ruleset, assembled):
    rec = Recorder([anthropic_message([anthropic_text(VALID)])])
    strat = LlmStrategist(_client(rec, ruleset, fallbacks=None, cache_ttl="1h", thinking_display="summarized"), phase_table=kb.phases, known_routes=kb.retriever.cards.all_routes().keys())
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.OK
    b = rec.body(0)
    assert "fallbacks" not in b and "anthropic-beta" not in rec.requests[0].headers
    assert b["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert b["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert "tools" not in b  # no toolbox


async def test_exact_token_count(ruleset, assembled, kb):
    rec = Recorder([{"input_tokens": 4321}])
    strat = LlmStrategist(_client(rec, ruleset), toolbox=StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph))
    n = await strat.count_tokens(assembled.request)
    assert n == 4321
    assert rec.requests[0].url.path == "/v1/messages/count_tokens"
    body = rec.body(0)
    assert "tools" in body and body["system"][0]["cache_control"]


def test_client_availability_is_untested(ruleset):
    c = _client(Recorder([{}]), ruleset)
    assert c.availability().availability is Availability.UNTESTED



async def test_rounds_are_reported_as_they_arrive_and_split_cache_writes_by_ttl(ruleset):
    from rsg.llm.base import LlmRequest, RoundUsage, ContextBlock

    first = anthropic_message(
        [anthropic_tool_use("eyes_budget", {}, "toolu_R")],
        stop_reason="tool_use",
        usage={
            "input_tokens": 100,
            "output_tokens": 10,
            "cache_creation_input_tokens": 1000,
            "cache_read_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 400, "ephemeral_1h_input_tokens": 600},
        },
    )
    second = anthropic_message([anthropic_text(VALID)], usage={"input_tokens": 50, "output_tokens": 20, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 1000})
    rec = Recorder([first, second])
    client = _client(rec, ruleset)
    seen: list[RoundUsage] = []

    async def tool(call: ToolCall) -> ToolResult:
        return ToolResult(call_id=call.id, content="{}")

    req = LlmRequest(system="p", blocks=(ContextBlock(name="GOAL", text="g", cache_breakpoint=True),), output_schema=DIRECTIVE_OUTPUT_SCHEMA)
    resp = await client.complete(req, tool, on_round=seen.append)
    assert [r.round for r in seen] == [1, 2] and seen[0].model_served == "claude-opus-5-5"
    assert seen[0].usage.cache_write_tokens == 1000 and seen[0].usage.cache_write_1h_tokens == 600
    assert resp.usage == seen[0].usage + seen[1].usage


def test_usage_without_a_ttl_breakdown_follows_the_configured_ttl():
    from types import SimpleNamespace

    from rsg.llm.anthropic_client import _usage

    u = SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=500)
    assert _usage(u, cache_ttl="5m").cache_write_1h_tokens == 0
    assert _usage(u, cache_ttl="1h").cache_write_1h_tokens == 500
