"""Jev wire formats with mocked HTTP: request bodies, endpoints, headers, answer parsing, error mapping."""

import json

import httpx
import pytest

from rsg.arbiter.testing import MockDecisionServer
from rsg.arbiter.wire import (
    MAX_CHOICE_OPTIONS,
    OPENROUTER_JEV_MODEL,
    ChoiceQuestion,
    DecisionClient,
    DecisionTransportError,
    InvalidChoice,
    MalformedResponse,
    WireDialect,
    build_request_body,
    default_model,
    detect_dialect,
    parse_choice_answer,
    resolve_endpoint,
)

Q = ChoiceQuestion(instructions="Choose one.", criteria={"a0": "mine iron", "a1": "eat", "a2": "chop tree"})
KEY = "sk-test-secret-123"


def test_request_body_matches_the_openrouter_jev_shape():
    body = build_request_body(OPENROUTER_JEV_MODEL, "STATE", {"action": Q})
    assert body == {
        "model": "typesafe/jev-1.13",
        "state": "STATE",
        "questions": {"action": {"type": "choice", "instructions": "Choose one.", "criteria": {"a0": "mine iron", "a1": "eat", "a2": "chop tree"}}},
    }
    assert "model" not in build_request_body(None, {"k": 1}, {"action": Q})


def test_choice_question_cardinality():
    with pytest.raises(ValueError):
        ChoiceQuestion(instructions="x", criteria={})
    with pytest.raises(ValueError):
        ChoiceQuestion(instructions="x", criteria={f"a{i}": "o" for i in range(MAX_CHOICE_OPTIONS + 1)})


def test_dialects_and_endpoints():
    assert detect_dialect("https://openrouter.ai") is WireDialect.OPENROUTER
    assert detect_dialect("https://api.openrouter.ai/x") is WireDialect.OPENROUTER
    assert detect_dialect("https://api.typesafe.ai/v1/decide") is WireDialect.TYPESAFE
    assert detect_dialect("https://notopenrouter.ai") is WireDialect.TYPESAFE
    assert resolve_endpoint(WireDialect.OPENROUTER, "https://openrouter.ai/") == "https://openrouter.ai/api/alpha/decisions"
    assert resolve_endpoint(WireDialect.OPENROUTER, "https://openrouter.ai/api/alpha/decisions") == "https://openrouter.ai/api/alpha/decisions"
    assert resolve_endpoint(WireDialect.OPENJEV, "http://127.0.0.1:8000") == "http://127.0.0.1:8000/api/evaluate"
    assert resolve_endpoint(WireDialect.OPENJEV, "http://gpu:9/v1/decide/") == "http://gpu:9/v1/decide"
    assert resolve_endpoint(WireDialect.TYPESAFE, "https://api.typesafe.ai/v1/decide") == "https://api.typesafe.ai/v1/decide"
    with pytest.raises(ValueError):
        resolve_endpoint(WireDialect.TYPESAFE, "https://api.typesafe.ai")  # path not documented: must be explicit
    with pytest.raises(ValueError):
        resolve_endpoint(WireDialect.OPENJEV, "ftp://x")
    assert default_model(WireDialect.OPENROUTER) == "typesafe/jev-1.13"
    assert default_model(WireDialect.TYPESAFE) == "jev-latest"
    assert default_model(WireDialect.OPENJEV) is None


@pytest.mark.parametrize(
    ("body", "choice", "probs"),
    [
        ({"answers": {"action": {"choice": "a2"}}}, "a2", None),
        ({"data": {"answers": {"action": {"choice": "a1", "probabilities": {"a0": 0.1, "a1": 0.8, "a2": 0.1}}}}}, "a1", {"a0": 0.1, "a1": 0.8, "a2": 0.1}),
        ({"answers": {"action": {"choice": 0, "probabilities": [0.7, 0.2, 0.1]}}}, "a0", {"a0": 0.7, "a1": 0.2, "a2": 0.1}),
        ({"answers": {"action": {"choice": "2", "probabilities": [{"choice": "a2", "probability": 0.6}, {"key": "a0", "p": 0.4}]}}}, "a2", {"a2": 0.6, "a0": 0.4}),
        ({"answers": {"action": "a1"}}, "a1", None),
    ],
)
def test_parse_tolerates_observed_wrappers(body, choice, probs):
    ans = parse_choice_answer(body, ["a0", "a1", "a2"])
    assert ans.choice == choice and ans.probabilities == probs


@pytest.mark.parametrize("bad", ["a3", "eat", 7, -1, True, "", None])
def test_out_of_set_choice_is_invalid_never_guessed(bad):
    with pytest.raises(InvalidChoice):
        parse_choice_answer({"answers": {"action": {"choice": bad}}}, ["a0", "a1", "a2"])


@pytest.mark.parametrize("body", [[], {"answers": []}, {"answers": {}}, {"answers": {"other": {"choice": "a0"}}}, {"answers": {"action": {"probabilities": {}}}}, {"error": "boom"}])
def test_malformed_responses(body):
    with pytest.raises(MalformedResponse):
        parse_choice_answer(body, ["a0", "a1", "a2"])


async def test_client_posts_openrouter_request_with_bearer_key():
    srv = MockDecisionServer(choice="a1", probabilities={"a0": 0.2, "a1": 0.7, "a2": 0.1}, confidence=0.7)
    client = DecisionClient("https://openrouter.ai", dialect=WireDialect.OPENROUTER, model=OPENROUTER_JEV_MODEL, api_key=KEY, transport=srv.transport())
    res = await client.decide("STATE", Q)
    req = srv.requests[0]
    assert req.method == "POST" and str(req.url) == "https://openrouter.ai/api/alpha/decisions"
    assert req.headers["authorization"] == f"Bearer {KEY}" and req.headers["content-type"] == "application/json"
    assert req.headers["x-title"] == "rsg-agent"
    assert srv.bodies[0]["model"] == "typesafe/jev-1.13" and srv.bodies[0]["questions"]["action"]["type"] == "choice"
    assert res.answer.choice == "a1" and res.answer.confidence == 0.7 and res.model_id == "typesafe/jev-1.13" and res.latency_ms >= 0
    await client.aclose()


async def test_openjev_client_sends_no_auth_and_omits_model():
    srv = MockDecisionServer(model=None)
    client = DecisionClient("http://127.0.0.1:8000", dialect=WireDialect.OPENJEV, model=None, transport=srv.transport())
    await client.decide("S", Q)
    assert "authorization" not in srv.requests[0].headers and "model" not in srv.bodies[0]
    assert str(srv.requests[0].url) == "http://127.0.0.1:8000/api/evaluate"


@pytest.mark.parametrize(
    ("status", "reason"),
    [(401, "auth"), (403, "auth"), (429, "rate_limited"), (500, "server_error"), (503, "server_error"), (400, "http_400"), (404, "http_404")],
)
async def test_http_errors_map_to_reasons_without_leaking_the_key(status, reason):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": f"bad things, key {KEY} invalid"}})

    client = DecisionClient("https://openrouter.ai", dialect=WireDialect.OPENROUTER, model="m", api_key=KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(DecisionTransportError) as ei:
        await client.decide("S", Q)
    assert ei.value.reason == reason and ei.value.status_code == status
    if reason in ("auth", "rate_limited", "server_error"):
        assert KEY not in str(ei.value)


async def test_timeout_transport_and_non_json():
    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)

    def down(req):
        raise httpx.ConnectError("refused", request=req)

    def html(req):
        return httpx.Response(200, text="<html>nope</html>")

    for handler, reason in ((slow, "timeout"), (down, "transport"), (html, "bad_response")):
        c = DecisionClient("http://h:1", dialect=WireDialect.OPENJEV, model=None, transport=httpx.MockTransport(handler), timeout_s=0.25)
        with pytest.raises(DecisionTransportError) as ei:
            await c.decide("S", Q)
        assert ei.value.reason == reason


async def test_usage_is_passed_through():
    def handler(req):
        return httpx.Response(200, json={"answers": {"action": {"choice": "a0"}}, "usage": {"prompt_tokens": 812}, "model": "jev-1.13.0"})

    c = DecisionClient("https://x.example/decide", dialect=WireDialect.TYPESAFE, model="jev-latest", api_key=KEY, transport=httpx.MockTransport(handler))
    res = await c.decide("S", Q)
    assert res.usage == {"prompt_tokens": 812} and res.model_id == "jev-1.13.0"
    assert json.loads(json.dumps(res.model_dump()))  # serialisable for the run log


@pytest.mark.parametrize(
    "probs",
    [
        {"a0": "nan", "a1": -5.0},
        {"a0": float("nan"), "a1": 0.5},
        {"a0": "inf", "a1": 0.1},
        {"a0": 1.5, "a1": 0.1},
        {"a0": 0.5, "a1": -0.01},
        [0.2, None, 0.3],
        [{"choice": "a0", "p": "nan"}, {"choice": "a1", "p": 0.4}],
    ],
)
def test_non_distribution_probabilities_are_dropped_choice_kept(probs):
    ans = parse_choice_answer({"answers": {"action": {"choice": "a1", "probabilities": probs, "confidence": "nan"}}}, ["a0", "a1", "a2"])
    assert ans.choice == "a1" and ans.probabilities is None and ans.confidence is None


def test_valid_bounds_are_kept():
    ans = parse_choice_answer({"answers": {"action": {"choice": "a0", "probabilities": {"a0": 1, "a1": "0"}, "confidence": 1.2}}}, ["a0", "a1"])
    assert ans.probabilities == {"a0": 1.0, "a1": 0.0} and ans.confidence is None
