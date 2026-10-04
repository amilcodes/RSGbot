"""OpenAIClient (GPT-6 Astra, Responses API) through the real ``openai`` SDK over a mocked transport."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from rsg.calculators.tools import CalculatorToolbox
from rsg.core.availability import Availability
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.strategist import StrategistStatus, StrategistTrigger
from rsg.llm.base import StopKind
from rsg.llm.openai_client import OpenAIClient, OpenAIClientConfig, openai_availability
from rsg.llm.testing import responses_function_call, responses_message, responses_object
from rsg.strategist.context import ContextInputs
from rsg.strategist.parse import DIRECTIVE_OUTPUT_SCHEMA
from rsg.strategist.strategist import LlmStrategist
from rsg.strategist.tools import StrategistToolbox

ENV = {"OPENAI_API_KEY": "sk-test-not-real"}
ASTRA = "gpt-6-astra"
SETTINGS = Settings.model_validate({"models": {"strategist_provider": "openai", "openai_model": ASTRA, "openai_base_url": "https://api.test.invalid/v1"}})

VALID = {
    "stage": "pearls",
    "objectives": [],
    "risk_policy": None,
    "deadline_adjustments": [],
    "preferred_skills": [],
    "option_bias": [],
    "lesson_notes": [],
    "rationale": "Hold.",
}


class Recorder:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, tuple):
            return httpx2.Response(item[0], json=item[1])
        return httpx2.Response(200, json=item)

    def body(self, i: int) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def _strategist(kb, ruleset, responses: list[Any], **cfg: Any) -> tuple[LlmStrategist, Recorder]:
    rec = Recorder(responses)
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(rec))
    client = OpenAIClient.from_settings(SETTINGS, ruleset, env=ENV, http_client=http, config=OpenAIClientConfig(**cfg))
    return LlmStrategist(client, toolbox=StrategistToolbox(CalculatorToolbox(kb.facts), kb.graph), phase_table=kb.phases, known_routes=kb.retriever.cards.all_routes().keys()), rec


@pytest.fixture
def assembled(assembler, digest, options):
    return assembler.assemble(
        ContextInputs(trigger=StrategistTrigger.PERIODIC, stage_epoch=2, view_seq=7, phase="pearls", next_milestone="pearls.pearls_14", digest=digest, options=options)
    )


def test_not_configured_without_model_or_key(ruleset):
    with pytest.raises(NotConfigured) as exc:
        OpenAIClient.from_settings(Settings(), ruleset, env=ENV)  # no Astra model id
    assert exc.value.config_key == "models.openai_model"
    with pytest.raises(NotConfigured) as exc:
        OpenAIClient.from_settings(SETTINGS, ruleset, env={})
    assert exc.value.env_var == "OPENAI_API_KEY"
    assert openai_availability(Settings(), env=ENV).availability is Availability.NOT_CONFIGURED
    assert openai_availability(SETTINGS, env=ENV).availability is Availability.UNTESTED
    with pytest.raises(NotConfigured):
        OpenAIClient(object(), OpenAIClientConfig())


async def test_round_trip_function_call_then_answer(kb, ruleset, assembled):
    first = responses_object(
        [
            {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc"},
            responses_function_call("barter_ingots_for_target", {"targets": {"ender_pearl": 14}}, call_id="call_A"),
        ]
    )
    second = responses_object([responses_message(json.dumps(VALID))])
    strat, rec = _strategist(kb, ruleset, [first, second])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.OK, out.result.error
    assert out.result.directive.model_id == ASTRA
    assert out.result.tokens_in == 8000 and out.result.cached_tokens == 6000 and out.result.tokens_out == 400
    assert out.result.cost_usd is not None  # Astra list price (cache rate unpublished: estimate)
    assert strat.usage.estimated_calls == 1
    row = strat.usage.snapshot()[0]
    assert row.calls == 1 and row.tokens_in == 8000  # both rounds metered as they arrived, the call counted once

    assert str(rec.requests[0].url) == "https://api.test.invalid/v1/responses"
    b0 = rec.body(0)
    assert b0["model"] == ASTRA and b0["store"] is False
    assert b0["instructions"].startswith("rsg-agent strategist protocol")
    assert b0["text"]["format"] == {"type": "json_schema", "name": "rsg_directive", "schema": DIRECTIVE_OUTPUT_SCHEMA, "strict": True}
    assert b0["tool_choice"] == "auto" and b0["prompt_cache_key"] == "rsg-strategist-v1"
    assert b0["reasoning"] == {"effort": "high"} and b0["include"] == ["reasoning.encrypted_content"]
    parts = b0["input"][0]["content"]
    assert "## GOAL" in parts[0]["text"] and parts[1]["text"].startswith("## STATE_DIGEST")
    assert all(t["strict"] is False and t["type"] == "function" for t in b0["tools"])

    b1 = rec.body(1)
    kinds = [i.get("type") for i in b1["input"][1:]]
    assert kinds == ["reasoning", "function_call", "function_call_output"]
    out_item = b1["input"][-1]
    assert out_item["call_id"] == "call_A" and "fact_ids_used" in out_item["output"]


async def test_refusal_and_incomplete(kb, ruleset, assembled):
    strat, _ = _strategist(kb, ruleset, [responses_object([responses_message(refusal="I can't help with that.")])])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.UNAVAILABLE and out.response.stop is StopKind.REFUSAL
    strat, _ = _strategist(kb, ruleset, [responses_object([responses_message('{"stage": ')], status="incomplete", incomplete_reason="max_output_tokens")])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.INVALID and out.response.stop is StopKind.MAX_TOKENS


async def test_bad_function_arguments_are_reported_back(kb, ruleset, assembled):
    first = responses_object([responses_function_call("eyes_budget", "{not json", call_id="c1")])
    strat, rec = _strategist(kb, ruleset, [first, responses_object([responses_message(json.dumps(VALID))])])
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert out.result.status is StrategistStatus.OK
    assert rec.body(1)["input"][-1]["output"].startswith("ERROR: tool arguments were not valid JSON")


async def test_last_round_and_http_errors(kb, ruleset, assembled):
    call = responses_object([responses_function_call("eyes_budget", {})])
    strat, rec = _strategist(kb, ruleset, [call, call])
    strat.max_tool_rounds = 1
    out = await strat.consult_detailed(assembled.request, assembled.parse_context)
    assert rec.body(1)["tool_choice"] == "none" and out.response.stop is StopKind.TOOL_LIMIT
    strat, _ = _strategist(kb, ruleset, [(503, {"error": {"message": "overloaded", "type": "server_error"}})])
    res = await strat.consult(assembled.request)
    assert res.status is StrategistStatus.UNAVAILABLE and res.directive is None
