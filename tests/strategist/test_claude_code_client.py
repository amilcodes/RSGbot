"""ClaudeCodeClient with a fake Claude Agent SDK ``query`` (no CLI process, no login, no model call).

The fake yields the real SDK message dataclasses and runs the tools through the handlers the
client registered, so the client's stream handling, tool bridge, accounting and stop mapping
are exercised exactly as they run against the CLI.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import types
from pathlib import Path
from typing import Any, Callable

import pytest

sdk = pytest.importorskip("claude_agent_sdk")

from rsg.calculators.tools import CalculatorToolbox  # noqa: E402
from rsg.core.availability import Availability  # noqa: E402
from rsg.core.config import ENABLEMENT, Settings  # noqa: E402
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden  # noqa: E402
from rsg.core.events import EventBus, MemorySink, NotConfiguredEncountered  # noqa: E402
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier  # noqa: E402
from rsg.core.strategist import ContextSection, StrategistStatus, StrategistTrigger  # noqa: E402
from rsg.llm.base import LlmError, LlmRequest, LlmTimeout, RoundUsage, StopKind, ToolCall, ToolResult, ToolSpec, ContextBlock  # noqa: E402
from rsg.llm.claude_code_client import (  # noqa: E402
    COMPONENT,
    AuthStatus,
    ClaudeCodeClient,
    ClaudeCodeClientConfig,
    claude_code_availability,
    make_auth_probe,
    parse_auth_status,
    repair_answer_text,
    resolve_cli,
    usage_from_dict,
)
from rsg.llm.pricing import SUBSCRIPTION_PRICE, price_for  # noqa: E402
from rsg.llm.usage import UsageMeter  # noqa: E402
from rsg.strategist import UnavailableStrategist, build_strategist  # noqa: E402
from rsg.strategist.context import ContextInputs  # noqa: E402
from rsg.strategist.parse import DIRECTIVE_OUTPUT_SCHEMA  # noqa: E402
from rsg.strategist.strategist import LlmStrategist  # noqa: E402
from rsg.strategist.tools import StrategistToolbox  # noqa: E402

LOGGED_IN = AuthStatus(logged_in=True, auth_method="claude.ai", subscription_type="max", api_provider="firstParty")
CC_SETTINGS = Settings.model_validate({"models": {"strategist_provider": "claude_code"}})


# -- the fake SDK ------------------------------------------------------------------------------------
def usage(inp: int = 10, out: int = 50, read: int = 0, write: int = 0, w1h: int = 0) -> dict[str, Any]:
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
        "cache_creation": {"ephemeral_5m_input_tokens": write - w1h, "ephemeral_1h_input_tokens": w1h},
    }


def assistant(mid: str, blocks: list[Any] | None = None, *, u: dict[str, Any] | None = None, model: str = "claude-opus-5-5", error: str | None = None) -> Any:
    return sdk.AssistantMessage(content=blocks or [], model=model, usage=u or usage(), message_id=mid, error=error)


def tool_use(name: str, args: dict[str, Any], tid: str = "toolu_1") -> Any:
    return sdk.ToolUseBlock(id=tid, name=f"mcp__rsg__{name}", input=args)


def result(*, structured: Any = None, text: str | None = None, subtype: str = "success", is_error: bool = False, stop: str | None = "end_turn", u: dict[str, Any] | None = None, status: int | None = None, turns: int = 3, model_usage: dict[str, Any] | None = None) -> Any:
    return sdk.ResultMessage(
        subtype=subtype,
        duration_ms=4200,
        duration_api_ms=3900,
        is_error=is_error,
        num_turns=turns,
        session_id="sess-test",
        stop_reason=stop,
        total_cost_usd=0.0123,
        usage=u,
        result=text,
        structured_output=structured,
        api_error_status=status,
        model_usage=model_usage,
    )


def init(source: str = "none") -> Any:
    return sdk.SystemMessage(subtype="init", data={"apiKeySource": source, "model": "claude-opus-5-5"})


class Call:
    """Tool call step: run a registered tool handler and yield its result as a UserMessage."""

    def __init__(self, name: str, args: dict[str, Any]) -> None:
        self.name, self.args = name, args


class Sleep:
    def __init__(self, s: float) -> None:
        self.s = s


class FakeSdk:
    """``query_fn`` + ``server_factory`` replaying one script (a list of steps) per call."""

    def __init__(self, scripts: list[list[Any]]) -> None:
        self.scripts = list(scripts)
        self.options: list[Any] = []
        self.prompts: list[str] = []
        self.tool_results: list[dict[str, Any]] = []
        self.closed = 0
        self.calls = 0

    def server_factory(self, name: str, tools: list[Any]) -> dict[str, Any]:
        return {"type": "sdk", "name": name, "tools": {t.name: t for t in tools}}

    def query(self, *, prompt: str, options: Any):
        self.options.append(options)
        self.prompts.append(prompt)
        script = self.scripts[min(self.calls, len(self.scripts) - 1)]
        self.calls += 1
        fake = self

        async def gen():
            try:
                for step in script:
                    if isinstance(step, BaseException):
                        raise step
                    if isinstance(step, Sleep):
                        await asyncio.sleep(step.s)
                        continue
                    if isinstance(step, Call):
                        tool = options.mcp_servers["rsg"]["tools"][step.name]
                        out = await tool.handler(step.args)
                        fake.tool_results.append(out)
                        yield sdk.UserMessage(content=[sdk.ToolResultBlock(tool_use_id="toolu_x", content=out["content"], is_error=out.get("is_error"))])
                        continue
                    yield step
            finally:
                fake.closed += 1

        return gen()


def make_client(fake: FakeSdk, tmp_path: Path, **cfg: Any) -> ClaudeCodeClient:
    return ClaudeCodeClient(
        ClaudeCodeClientConfig(**cfg),
        cli_path="/usr/local/bin/claude",
        auth=LOGGED_IN,
        sdk=sdk,
        query_fn=fake.query,
        server_factory=fake.server_factory,
        workdir=tmp_path,
        sleep=lambda s: asyncio.sleep(0),
    )


def request(tools: tuple[ToolSpec, ...] = (), **kw: Any) -> LlmRequest:
    return LlmRequest(
        system="PROTOCOL text",
        blocks=(ContextBlock(name="GOAL", text="beat the game", cache_breakpoint=True), ContextBlock(name="TRIGGER", text="periodic")),
        tools=tools,
        output_schema={"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]},
        **kw,
    )


ADD = ToolSpec(name="add", description="add", input_schema={"properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a", "b"]})


async def adder(call: ToolCall) -> ToolResult:
    return ToolResult(call_id=call.id, content=json.dumps({"sum": call.arguments["a"] + call.arguments["b"]}))


# -- fixtures ----------------------------------------------------------------------------------------
@pytest.fixture
def assembled(assembler, digest, options):
    return assembler.assemble(
        ContextInputs(trigger=StrategistTrigger.PERIODIC, stage_epoch=2, view_seq=7, phase="pearls", next_milestone="pearls.pearls_14", digest=digest, options=options)
    )


@pytest.fixture
def strategist_with(kb, tmp_path) -> Callable[..., tuple[LlmStrategist, FakeSdk, ClaudeCodeClient]]:
    def make(scripts: list[list[Any]], **cfg: Any) -> tuple[LlmStrategist, FakeSdk, ClaudeCodeClient]:
        fake = FakeSdk(scripts)
        client = make_client(fake, tmp_path, **cfg)
        strat = LlmStrategist(
            client,
            toolbox=StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph),
            phase_table=kb.phases,
            known_routes=kb.retriever.cards.all_routes().keys(),
        )
        return strat, fake, client

    return make


# -- request shape -----------------------------------------------------------------------------------
def test_options_are_stateless_isolated_and_tool_limited(tmp_path):
    fake = FakeSdk([[]])
    client = make_client(fake, tmp_path, model="claude-fable-5-1", effort="xhigh")
    from rsg.llm.claude_code_client import _CallState

    opts = client.build_options(request((ADD,), max_tool_rounds=3), adder, _CallState("claude_code", client.model, None))
    assert opts.tools == []  # no built-in Claude Code tools
    assert opts.allowed_tools == ["mcp__rsg__add"]
    assert set(opts.mcp_servers) == {"rsg"} and opts.strict_mcp_config is True
    assert opts.setting_sources == [] and opts.permission_mode == "dontAsk"
    assert opts.extra_args == {"no-session-persistence": None, "disable-slash-commands": None}
    assert opts.continue_conversation is False and opts.resume is None
    assert opts.verbatim_prompts is True
    assert opts.env["ANTHROPIC_API_KEY"] == "" and opts.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert opts.model == "claude-fable-5-1" and opts.effort == "xhigh" and opts.thinking == {"type": "adaptive"}
    assert opts.output_format["type"] == "json_schema" and opts.output_format["schema"]["required"] == ["x"]
    assert opts.system_prompt == "PROTOCOL text" + ClaudeCodeClient.STRUCTURED_OUTPUT_NOTE and opts.max_turns == 3 + 1 + 2
    assert opts.cwd == str(tmp_path) and opts.cli_path == "/usr/local/bin/claude"
    assert ClaudeCodeClient.tool_schema(ADD)["type"] == "object"
    no_tools = client.build_options(request(), adder, _CallState("claude_code", client.model, None))
    assert no_tools.mcp_servers == {} and no_tools.allowed_tools == []


def test_real_sdk_builds_an_mcp_server_from_the_strategist_tools(kb, tmp_path):
    client = ClaudeCodeClient(cli_path="/usr/local/bin/claude", auth=LOGGED_IN, sdk=sdk, query_fn=FakeSdk([[]]).query, workdir=tmp_path)
    from rsg.llm.claude_code_client import _CallState

    specs = StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph).specs()
    opts = client.build_options(request(specs), adder, _CallState("claude_code", client.model, None))
    assert opts.mcp_servers["rsg"]["type"] == "sdk"
    assert "mcp__rsg__eyes_budget" in opts.allowed_tools and "mcp__rsg__knowledge_plan" in opts.allowed_tools


# -- full calls through the strategist ---------------------------------------------------------------
async def test_tool_round_then_structured_directive(strategist_with, assembled, wire):
    final = wire()
    strat, fake, client = strategist_with(
        [
            [
                init(),
                assistant("m1", [tool_use("eyes_budget", {"eyes": 12})], u=usage(inp=5, out=20, write=4000, w1h=4000)),
                Call("eyes_budget", {"eyes": 12}),
                assistant("m2", [sdk.ToolUseBlock(id="t2", name="StructuredOutput", input=final)], u=usage(inp=6, out=30, read=4000, write=200, w1h=200)),
                assistant("m2", [], u=usage(inp=6, out=90, read=4000, write=200, w1h=200)),  # same response, later snapshot
                sdk.UserMessage(content=[sdk.ToolResultBlock(tool_use_id="t2", content="Structured output provided successfully")]),
                result(structured=final, u=usage(inp=11, out=310, read=4000, write=4200, w1h=4200), model_usage={"claude-opus-5-5": {}}),
            ]
        ]
    )
    rounds: list[RoundUsage] = []
    orig = strat.usage.add_round

    def spy(provider: str, model: str, u: Any) -> float | None:
        rounds.append(RoundUsage(provider=provider, model_served=model, round=1, usage=u))
        return orig(provider, model, u)

    strat.usage.add_round = spy  # type: ignore[method-assign]
    out = await strat.consult_detailed(assembled.request, assembled.parse_context, digest={"inventory": {"known": True, "items": {"ender_eye": 12}}})
    assert out.result.status is StrategistStatus.OK, out.result.error
    assert out.result.directive.preferred_skills == ("nether.booth_barter",)
    assert out.result.cost_usd == 0.0 and out.result.model_id == "claude-opus-5-5"
    assert out.result.tokens_out == 310 and out.result.tokens_in == 11 + 4000 + 4200
    # rounds were reported as they arrived, then reconciled to the CLI's totals
    assert sum(r.usage.output_tokens for r in rounds) == 310 and len(rounds) == 3
    assert rounds[0].usage.output_tokens == 20 and rounds[1].usage.output_tokens == 90
    resp = out.response
    assert resp.stop is StopKind.END and resp.rounds == 2 and [c.name for c in resp.tool_calls] == ["eyes_budget"]
    assert json.loads(fake.tool_results[0]["content"][0]["text"])  # the real calculator answered
    assert fake.tool_results[0]["is_error"] is False
    assert fake.closed == 1
    snap = strat.usage.snapshot()
    assert snap[0].provider == "claude_code" and snap[0].cost_usd == 0.0 and strat.usage.unpriced_calls == 0
    log = client.call_log[-1]
    assert log.outcome == "end" and log.duration_ms == 4200 and log.num_turns == 3 and log.api_key_source == "none"
    assert log.api_equivalent_usd == pytest.approx(0.0123) and log.cost_usd == 0.0 and log.tool_calls == 1
    assert "## GOAL" in fake.prompts[0] and fake.options[0].system_prompt == assembled.request.sections[ContextSection.PROTOCOL] + ClaudeCodeClient.STRUCTURED_OUTPUT_NOTE


async def test_text_answers_are_repaired_losslessly_or_rejected(strategist_with, assembled, wire):
    good = json.dumps(wire())
    strat, _fake, _client = strategist_with(
        [
            [result(text=f"```json\n{good}\n```", u=usage())],
        ]
    )
    ok = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert ok.result.status is StrategistStatus.OK and "code fence" in (ok.response.stop_detail or "")

    strat2, _f, _c = strategist_with([[result(text="I would barter. Not JSON.", u=usage())]])
    bad = await strat2.consult_detailed(assembled.request, assembled.parse_context)
    assert bad.result.status is StrategistStatus.INVALID and bad.result.directive is None
    assert bad.parse.rejection.reason.value == "not_json"


def test_repair_rules():
    assert repair_answer_text('{"a": 1}') == ('{"a": 1}', None)
    assert repair_answer_text('```json\n{"a": 1}\n```') == ('{"a": 1}', "repaired: removed a surrounding code fence")
    assert repair_answer_text('Here it is: {"a": {"b": 2}} done')[0] == '{"a": {"b": 2}}'
    two = 'first {"a": 1} then {"a": 2}'
    assert repair_answer_text(two) == (two, "unrepairable: answer is not a single JSON object")
    assert repair_answer_text("   ") == (None, "no answer text")
    assert repair_answer_text('{"a": ')[1] == "unrepairable: answer is not a single JSON object"


@pytest.mark.parametrize(
    "res,stop,status",
    [
        (dict(stop="refusal", text=None), StopKind.REFUSAL, StrategistStatus.UNAVAILABLE),
        (dict(subtype="error_max_turns", is_error=True, stop=None), StopKind.TOOL_LIMIT, StrategistStatus.INVALID),
        (dict(subtype="error_max_structured_output_retries", is_error=True, stop=None), StopKind.OTHER, StrategistStatus.INVALID),
        (dict(stop="max_tokens", text='{"stage": "pe'), StopKind.MAX_TOKENS, StrategistStatus.INVALID),
    ],
)
async def test_stop_kinds(strategist_with, assembled, res, stop, status):
    strat, _fake, _client = strategist_with([[assistant("m1"), result(u=usage(), **res)]])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.response.stop is stop and out.result.status is status and out.result.directive is None


@pytest.mark.parametrize("max_calls,max_rounds,expect_errors,word", [(1, 4, [False, True, True], "budget"), (8, 1, [False, False, True], "rounds")])
async def test_tool_budgets_are_enforced(tmp_path, max_calls, max_rounds, expect_errors, word):
    fake = FakeSdk(
        [
            [
                assistant("m1", [tool_use("add", {"a": 1, "b": 2})]),
                Call("add", {"a": 1, "b": 2}),
                Call("add", {"a": 3, "b": 4}),
                assistant("m2", [tool_use("add", {"a": 5, "b": 6})]),
                Call("add", {"a": 5, "b": 6}),
                result(structured={"x": 3}, u=usage()),
            ]
        ]
    )
    client = make_client(fake, tmp_path)
    resp = await client.complete(request((ADD,), max_tool_rounds=max_rounds, max_tool_calls=max_calls), adder)
    assert [r["is_error"] for r in fake.tool_results] == expect_errors
    assert word in fake.tool_results[-1]["content"][0]["text"]
    assert len(resp.tool_calls) == expect_errors.count(False) and resp.text == '{"x": 3}'


# -- failures, retries, timeouts, cancellation -------------------------------------------------------
async def test_rate_limit_is_retried_once_before_billing(tmp_path):
    limited = [
        sdk.RateLimitEvent(rate_limit_info=sdk.RateLimitInfo(status="rejected", resets_at=1791273000, rate_limit_type="five_hour"), uuid="u", session_id="s"),
        result(subtype="success", is_error=True, stop=None, status=429, text="API Error: 429"),
    ]
    fake = FakeSdk([limited, [result(structured={"x": 1}, u=usage())]])
    client = make_client(fake, tmp_path, max_retries=1)
    resp = await client.complete(request(), adder)
    assert resp.text == '{"x": 1}' and fake.calls == 2
    assert [e.outcome for e in client.call_log] == ["error", "end"] and client.call_log[-1].attempts == 2
    assert client.call_log[0].rate_limit["status"] == "rejected"

    fake2 = FakeSdk([limited])
    with pytest.raises(LlmError) as exc:
        await make_client(fake2, tmp_path, max_retries=0).complete(request(), adder)
    assert exc.value.status_code == 429 and exc.value.retryable and "resets at" in str(exc.value)


async def test_synthetic_error_message_does_not_block_the_retry(tmp_path):
    # The real CLI precedes an API-error result with a zero-usage "<synthetic>" assistant message.
    limited = [
        assistant("m0", error="rate_limit", u=usage(0, 0), model="<synthetic>"),
        result(subtype="success", is_error=True, stop=None, text="API Error: 429 rate limited"),
    ]
    fake = FakeSdk([limited, [result(structured={"x": 5}, u=usage())]])
    seen: list[RoundUsage] = []
    client = make_client(fake, tmp_path, max_retries=1)
    resp = await client.complete(request(), adder, on_round=seen.append)
    assert resp.text == '{"x": 5}' and fake.calls == 2
    assert client.call_log[0].detail and "429" in client.call_log[0].detail and client.call_log[0].rounds == 0
    assert all(r.model_served != "<synthetic>" for r in seen) and resp.model_served != "<synthetic>"


async def test_auth_failure_is_not_retried(tmp_path):
    fake = FakeSdk([[assistant("m1", error="authentication_failed", u=usage(0, 0)), result(is_error=True, stop=None, text="Invalid API key")]])
    with pytest.raises(LlmError) as exc:
        await make_client(fake, tmp_path, max_retries=3).complete(request(), adder)
    assert exc.value.status_code == 401 and not exc.value.retryable and fake.calls == 1


async def test_process_and_cli_errors_map_to_llm_errors(tmp_path):
    fake = FakeSdk([[sdk.ProcessError("boom", exit_code=1)], [result(structured={"x": 2}, u=usage())]])
    resp = await make_client(fake, tmp_path, max_retries=1).complete(request(), adder)
    assert resp.text == '{"x": 2}'
    missing = FakeSdk([[sdk.CLINotFoundError("Claude Code not found")]])
    with pytest.raises(LlmError) as exc:
        await make_client(missing, tmp_path, max_retries=2).complete(request(), adder)
    assert not exc.value.retryable and missing.calls == 1
    ended = FakeSdk([[assistant("m1")]])  # stream ends without a result
    with pytest.raises(LlmError):
        await make_client(ended, tmp_path, max_retries=0).complete(request(), adder)


async def test_no_retry_after_a_billed_round(tmp_path):
    fake = FakeSdk([[assistant("m1"), sdk.ProcessError("died", exit_code=1)]])
    seen: list[RoundUsage] = []
    with pytest.raises(LlmError):
        await make_client(fake, tmp_path, max_retries=3).complete(request(), adder, on_round=seen.append)
    assert fake.calls == 1 and len(seen) == 1


async def test_timeout_meters_the_round_in_flight(tmp_path):
    fake = FakeSdk([[assistant("m1", u=usage(inp=7, out=9)), Sleep(5)]])
    seen: list[RoundUsage] = []
    with pytest.raises(LlmTimeout):
        await make_client(fake, tmp_path, request_timeout_s=0.05, max_retries=2).complete(request(), adder, on_round=seen.append)
    assert [r.usage.output_tokens for r in seen] == [9] and fake.closed == 1 and fake.calls == 1


async def test_cancelled_call_is_metered_and_closed(strategist_with, assembled):
    strat, fake, client = strategist_with([[assistant("m1", u=usage(inp=3, out=4)), Sleep(5)]])
    task = asyncio.create_task(strat.consult_detailed(assembled.request, assembled.parse_context))
    await asyncio.sleep(0.05)
    task.cancel("timeout")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.closed == 1 and strat.usage.incomplete_calls == 1
    assert strat.usage.total_usage.output_tokens == 4 and client.call_log[-1].outcome == "cancelled"


async def test_transport_error_through_strategist_is_unavailable(strategist_with, assembled):
    strat, _fake, _client = strategist_with([[result(is_error=True, stop=None, status=500, text="overloaded")]], max_retries=0)
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.UNAVAILABLE and out.result.directive is None


# -- configuration and NotConfigured -----------------------------------------------------------------
def test_parse_auth_status():
    s = parse_auth_status(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max", "email": "x@y"}))
    assert s.logged_in and s.is_subscription and s.subscription_type == "max" and "email" not in s.model_dump()
    assert not parse_auth_status(json.dumps({"loggedIn": False})).logged_in
    assert not parse_auth_status("Not logged in", 1).logged_in
    assert not parse_auth_status("[]").logged_in


def test_auth_probe_runs_status_without_api_key():
    seen: dict[str, Any] = {}

    def runner(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return types.SimpleNamespace(stdout='{"loggedIn": true, "authMethod": "claude.ai"}', returncode=0)

    status = make_auth_probe(runner=runner)("/x/claude", 5.0)
    assert status.logged_in and seen["cmd"] == ["/x/claude", "auth", "status"] and seen["env"]["ANTHROPIC_API_KEY"] == ""

    def broken(cmd, **kw):
        raise FileNotFoundError(cmd[0])

    slept: list[float] = []
    assert not make_auth_probe(runner=broken, sleep=slept.append)("/x/claude", 5.0).logged_in
    assert len(slept) == 2  # three tries

    # live 2026-10-22: the bridge's ssh tunnel reconnected as an attempt started; one timeout must not cost the attempt
    calls = {"n": 0}

    def flaky(cmd, **kw):
        calls["n"] += 1
        if calls["n"] < 3:
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        return types.SimpleNamespace(stdout='{"loggedIn": true, "authMethod": "claude.ai"}', returncode=0)

    assert make_auth_probe(runner=flaky, sleep=lambda s: None)("/x/claude", 5.0).logged_in and calls["n"] == 3


def test_from_settings_reads_models_config(ruleset, tmp_path):
    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\n")
    os.chmod(cli, 0o755)
    s = Settings.model_validate(
        {"models": {"strategist_provider": "claude_code", "claude_code_model": "claude-sonnet-5-5", "claude_code_effort": "medium", "claude_code_cli_path": str(cli), "claude_code_timeout_s": 30, "claude_code_max_retries": 0}}
    )
    c = ClaudeCodeClient.from_settings(s, ruleset, sdk=sdk, query_fn=FakeSdk([[]]).query, auth_probe=lambda p, t: LOGGED_IN, workdir=tmp_path)
    assert c.model == "claude-sonnet-5-5" and c.config.effort == "medium" and c.cli_path == str(cli)
    assert c.config.request_timeout_s == 30 and c.config.max_retries == 0
    rep = c.availability()
    assert rep.availability is Availability.AVAILABLE and "max" in rep.detail and "no per-token charge" in rep.detail


def test_not_configured_paths(ruleset, tmp_path):
    with pytest.raises(NotConfigured) as exc:  # not logged in
        ClaudeCodeClient.from_settings(CC_SETTINGS, ruleset, sdk=sdk, which=lambda n: "/x/claude", auth_probe=lambda p, t: AuthStatus(logged_in=False, detail="loggedIn=false"))
    assert exc.value.component == COMPONENT and "claude auth login" in exc.value.what_to_set
    with pytest.raises(NotConfigured) as exc:  # no CLI anywhere
        ClaudeCodeClient.from_settings(CC_SETTINGS, ruleset, sdk=types.SimpleNamespace(), which=lambda n: None, auth_probe=lambda p, t: LOGGED_IN)
    assert exc.value.config_key == "models.claude_code_cli_path"
    bad_path = Settings.model_validate({"models": {"claude_code_cli_path": str(tmp_path / "missing")}})
    with pytest.raises(NotConfigured):
        ClaudeCodeClient.from_settings(bad_path, ruleset, sdk=sdk, auth_probe=lambda p, t: LOGGED_IN)
    with pytest.raises(NotConfigured) as exc:  # not a Claude model
        ClaudeCodeClient.from_settings(Settings.model_validate({"models": {"claude_code_model": "gpt-6-astra"}}), ruleset, sdk=sdk, auth_probe=lambda p, t: LOGGED_IN)
    assert exc.value.config_key == "models.claude_code_model"


def test_role_without_llm_grant_is_refused_before_any_probe():
    evaluator = Ruleset.for_mode(RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR, tier=TimingTier.PAUSE)

    def probe(p: str, t: float) -> AuthStatus:
        raise AssertionError("probed")

    with pytest.raises(PrivilegedChannelForbidden):
        ClaudeCodeClient.from_settings(CC_SETTINGS, evaluator, sdk=sdk, which=lambda n: "/x/claude", auth_probe=probe)


def test_resolve_cli_order(tmp_path):
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\n")
    os.chmod(exe, 0o755)
    assert resolve_cli(str(exe), which=lambda n: "/on/path") == str(exe)
    assert resolve_cli(None, which=lambda n: "/on/path") == "/on/path"
    bundled = resolve_cli(None, which=lambda n: None, sdk=sdk)
    assert bundled is None or bundled.endswith("_bundled/claude")
    assert resolve_cli(str(tmp_path / "nope"), which=lambda n: "/on/path") is None


def test_availability_report_for_doctor():
    rep = claude_code_availability(CC_SETTINGS, which=lambda n: "/x/claude", auth_probe=lambda p, t: AuthStatus(logged_in=False, detail="loggedIn=false"))
    assert rep.availability is Availability.NOT_CONFIGURED and "claude auth login" in rep.detail
    rep = claude_code_availability(CC_SETTINGS, which=lambda n: "/x/claude", auth_probe=lambda p, t: LOGGED_IN)
    assert rep.availability is Availability.AVAILABLE


def test_build_strategist_selects_claude_code(ruleset, kb, tmp_path):
    fake = FakeSdk([[]])
    strat = build_strategist(
        CC_SETTINGS,
        ruleset,
        knowledge=kb,
        claude_code_options={"sdk": sdk, "query_fn": fake.query, "auth_probe": lambda p, t: LOGGED_IN, "which": lambda n: "/x/claude", "workdir": tmp_path},
    )
    assert isinstance(strat, LlmStrategist) and isinstance(strat.client, ClaudeCodeClient)
    assert strat.model_id == "claude-opus-5-5" and "eyes_budget" in strat.toolbox.names

    bus = EventBus(run_id="r1")
    sink = MemorySink()
    bus.add_sink(sink)
    off = build_strategist(CC_SETTINGS, ruleset, bus, knowledge=kb, claude_code_options={"sdk": sdk, "which": lambda n: "/x/claude", "auth_probe": lambda p, t: AuthStatus(logged_in=False)})
    assert isinstance(off, UnavailableStrategist)
    assert sink.of(NotConfiguredEncountered)[0].component == COMPONENT


def test_config_defaults_pricing_and_enablement():
    m = Settings().models
    assert m.strategist_provider == "claude_code"  # Claude (the user's Max login) is the default top level
    assert m.claude_code_model == "claude-opus-5-5" and m.claude_code_effort == "high" and m.claude_code_cli_path is None
    assert price_for("claude-opus-5-5", provider="claude_code") is SUBSCRIPTION_PRICE
    assert price_for("claude-opus-5-5", provider="anthropic").input == 4.0  # API pricing untouched
    meter = UsageMeter()
    assert meter.add("claude_code", "claude-opus-5-5", usage_from_dict(usage(100, 200, 300, 400, 400))) == 0.0
    assert meter.unpriced_calls == 0 and meter.snapshot()[0].tokens_in == 800
    assert any(e.component == COMPONENT and e.anchor == "claude-code" for e in ENABLEMENT)


def test_usage_from_dict_splits_cache_ttls():
    u = usage_from_dict(usage(2, 24, 1281, 1395, 1395))
    assert (u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens, u.cache_write_1h_tokens) == (2, 24, 1281, 1395, 1395)
    assert usage_from_dict(None).total_input == 0


def test_directive_schema_passes_as_structured_output(tmp_path):
    from rsg.llm.claude_code_client import _CallState

    client = make_client(FakeSdk([[]]), tmp_path)
    req = LlmRequest(system="P", blocks=(ContextBlock(name="GOAL", text="g"),), output_schema=DIRECTIVE_OUTPUT_SCHEMA)
    opts = client.build_options(req, adder, _CallState("claude_code", client.model, None))
    assert opts.output_format == {"type": "json_schema", "schema": DIRECTIVE_OUTPUT_SCHEMA}
