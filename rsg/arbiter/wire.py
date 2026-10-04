"""Wire formats for Jev-style decision servers (TypeSafe hosted Jev, OpenRouter, OpenJev).

One request is ``state + questions``; each question is answered in parallel with a
typed answer and a probability distribution. The arbiter asks exactly one ``choice``
question whose criteria are the offered options keyed ``a0..aN``:

.. code-block:: json

    {"model": "typesafe/jev-1.13",
     "state": "<stable-first text state>",
     "questions": {"action": {"type": "choice",
                              "instructions": "<fixed instructions>",
                              "criteria": {"a0": "<option 0>", "a1": "<option 1>"}}}}

Dialects (``models.jev_endpoint`` / ``models.openjev_base_url`` select them):

* ``OPENROUTER``: ``POST https://openrouter.ai/api/alpha/decisions`` with model
  ``typesafe/jev-1.13`` and a bearer key, exactly as rmalde/minecraft-agent's
  ``models.mjs`` calls it; the answer is read at ``answers.action.choice``.
* ``TYPESAFE``: TypeSafe's own API (same request shape: ``state`` + typed questions;
  model aliases ``jev-latest`` / ``jev-preview`` point at Jev 1.13). The research did
  not record the path, so ``models.jev_endpoint`` must be the full decisions URL.
* ``OPENJEV``: a self-hosted server speaking the same wire API (razorback16/openjev on
  DiffusionGemma-26B-A4B). A bare base URL gets the NanoJev contract path
  ``/api/evaluate`` (what DJev-serve implements); a URL with a path is used verbatim.

Response parsing is tolerant of the observed wrappers (top-level ``answers`` or a
``data`` envelope; probabilities as a key map, an aligned list or a list of records),
but strict about the choice: anything that is not one of the request's criteria keys (or
an in-range index) is :class:`InvalidChoice`, never repaired by guessing.

Never log or echo the API key: errors carry only the status code and a short reason.
"""

import json
import math
import time
from enum import StrEnum
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse, urlunparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.availability import untested
from rsg.core.errors import RsgError

OPENROUTER_HOST_SUFFIX = "openrouter.ai"
OPENROUTER_DECISIONS_PATH = "/api/alpha/decisions"
OPENROUTER_JEV_MODEL = "typesafe/jev-1.13"
TYPESAFE_DEFAULT_MODEL = "jev-latest"
OPENJEV_DEFAULT_PATH = "/api/evaluate"
MAX_CHOICE_OPTIONS = 255  # Jev's documented maximum cardinality of one choice question
QUESTION_ID = "action"
CLIENT_TITLE = "rsg-agent"


class WireDialect(StrEnum):
    OPENROUTER = "openrouter"
    TYPESAFE = "typesafe"
    OPENJEV = "openjev"


# --- errors ------------------------------------------------------------------------------------------------------


class DecisionTransportError(RsgError):
    """The request did not produce a usable response (maps to ArbiterStatus.UNAVAILABLE)."""

    def __init__(self, reason: str, detail: str = "", status_code: int | None = None) -> None:
        self.reason = reason
        self.detail = detail
        self.status_code = status_code
        super().__init__(f"{reason}: {detail}" if detail else reason)


class MalformedResponse(DecisionTransportError):
    """The server answered, but not in the decision wire format (UNAVAILABLE, reason bad_response)."""

    def __init__(self, detail: str) -> None:
        super().__init__("bad_response", detail)


class InvalidChoice(RsgError):
    """The answer names something that is not one of the offered criteria (INVALID, counted)."""

    def __init__(self, answer: str, detail: str = "") -> None:
        self.answer = answer
        super().__init__(f"invalid choice {answer!r}" + (f": {detail}" if detail else ""))


# --- request ------------------------------------------------------------------------------------------------------


class ChoiceQuestion(BaseModel):
    """A ``choice`` question: pick one key of ``criteria``."""

    model_config = ConfigDict(frozen=True)

    instructions: str = Field(min_length=1)
    criteria: dict[str, str]

    @field_validator("criteria")
    @classmethod
    def _bounds(cls, v: dict[str, str]) -> dict[str, str]:
        if not 1 <= len(v) <= MAX_CHOICE_OPTIONS:
            raise ValueError(f"a choice question needs 1..{MAX_CHOICE_OPTIONS} criteria, got {len(v)}")
        return v

    def to_wire(self) -> dict[str, Any]:
        return {"type": "choice", "instructions": self.instructions, "criteria": dict(self.criteria)}


def build_request_body(model: str | None, state: str | Mapping[str, Any], questions: Mapping[str, ChoiceQuestion]) -> dict[str, Any]:
    """The decision request body (``model`` omitted when ``None``)."""
    body: dict[str, Any] = {}
    if model:
        body["model"] = model
    body["state"] = state if isinstance(state, str) else dict(state)
    body["questions"] = {qid: q.to_wire() for qid, q in questions.items()}
    return body


def detect_dialect(url: str) -> WireDialect:
    """OpenRouter for an openrouter.ai host, otherwise TypeSafe's own API."""
    host = (urlparse(url).hostname or "").lower()
    return WireDialect.OPENROUTER if host == OPENROUTER_HOST_SUFFIX or host.endswith("." + OPENROUTER_HOST_SUFFIX) else WireDialect.TYPESAFE


def resolve_endpoint(dialect: WireDialect, url: str) -> str:
    """The URL to POST to. A bare host gets the dialect's documented path; a path is kept."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"decision endpoint must be an http(s) URL, got {url!r}")
    path = parsed.path.rstrip("/")
    if path:
        return urlunparse(parsed._replace(path=path))
    if dialect is WireDialect.OPENROUTER:
        return urlunparse(parsed._replace(path=OPENROUTER_DECISIONS_PATH))
    if dialect is WireDialect.OPENJEV:
        return urlunparse(parsed._replace(path=OPENJEV_DEFAULT_PATH))
    raise ValueError("the TypeSafe decisions path is not documented here: set models.jev_endpoint to the full decisions URL")


def default_model(dialect: WireDialect) -> str | None:
    return {WireDialect.OPENROUTER: OPENROUTER_JEV_MODEL, WireDialect.TYPESAFE: TYPESAFE_DEFAULT_MODEL, WireDialect.OPENJEV: None}[dialect]


# --- response ----------------------------------------------------------------------------------------------------------


class ChoiceAnswer(BaseModel):
    """A parsed ``choice`` answer, keyed by the request's criteria keys."""

    model_config = ConfigDict(frozen=True)

    question_id: str
    choice: str
    probabilities: dict[str, float] | None = None
    confidence: float | None = None


class DecisionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    answer: ChoiceAnswer
    latency_ms: float
    model_id: str | None = None
    status_code: int = 200
    usage: dict[str, Any] | None = None


def _as_float(v: Any) -> float | None:
    """A finite float from a number or numeric string; ``None`` for anything else (NaN and inf included)."""
    if isinstance(v, bool):
        return None
    out: float | None = None
    if isinstance(v, (int, float)):
        out = float(v)
    elif isinstance(v, str):
        try:
            out = float(v)
        except ValueError:
            return None
    if out is None or not math.isfinite(out):
        return None
    return out


def _as_prob(v: Any) -> float | None:
    """A probability in [0, 1], else ``None``."""
    p = _as_float(v)
    return p if p is not None and 0.0 <= p <= 1.0 else None


def _norm_key(raw: Any, keys: Sequence[str]) -> str | None:
    """Map a raw choice (``"a2"``, ``2``, ``"2"``) to a criteria key, else ``None``."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if s in keys:
            return s
        if s.isdigit():
            raw = int(s)
        else:
            return None
    if isinstance(raw, int) and 0 <= raw < len(keys):
        return keys[raw]
    return None


def _probabilities(raw: Any, keys: Sequence[str]) -> dict[str, float] | None:
    """Per-key probabilities, or ``None``.

    The whole map is dropped when any value for a known key is not a finite number in
    [0, 1] (NaN, inf, negative, above 1): such a map is not a distribution, would be logged
    for the ablations as if it were one, and would silently disable flip damping (NaN
    comparisons are always false). The choice itself is still used.
    """
    if raw is None:
        return None
    pairs: list[tuple[str, Any]] = []
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            key = _norm_key(k, keys)
            if key is not None:
                pairs.append((key, v))
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        if len(raw) == len(keys) and all(not isinstance(x, Mapping) for x in raw):
            pairs = list(zip(keys, raw))
        else:
            for rec in raw:
                if not isinstance(rec, Mapping):
                    continue
                key = _norm_key(rec.get("choice", rec.get("key", rec.get("option"))), keys)
                if key is not None:
                    pairs.append((key, rec.get("probability", rec.get("p", rec.get("prob")))))
    out: dict[str, float] = {}
    for key, v in pairs:
        p = _as_prob(v)
        if p is None:
            return None
        out[key] = p
    return out or None


def parse_choice_answer(body: Any, keys: Sequence[str], question_id: str = QUESTION_ID) -> ChoiceAnswer:
    """Extract the ``question_id`` choice from a decision response body."""
    if not isinstance(body, Mapping):
        raise MalformedResponse("response body is not a JSON object")
    root: Any = body
    if "answers" not in root and isinstance(root.get("data"), Mapping):
        root = root["data"]
    answers = root.get("answers") if isinstance(root, Mapping) else None
    if not isinstance(answers, Mapping):
        err = body.get("error")
        raise MalformedResponse(f"no 'answers' object{': ' + str(err)[:120] if err else ''}")
    ans = answers.get(question_id)
    if ans is None:
        raise MalformedResponse(f"no answer for question {question_id!r}")
    if isinstance(ans, Mapping):
        if "choice" not in ans:
            raise MalformedResponse(f"answer {question_id!r} has no 'choice'")
        raw_choice = ans["choice"]
        probs = _probabilities(ans.get("probabilities"), keys)
        conf = _as_prob(ans.get("confidence"))
    else:
        raw_choice, probs, conf = ans, None, None
    key = _norm_key(raw_choice, keys)
    if key is None:
        raise InvalidChoice(str(raw_choice)[:200], f"expected one of {list(keys)[:8]}{'...' if len(keys) > 8 else ''}")
    return ChoiceAnswer(question_id=question_id, choice=key, probabilities=probs, confidence=conf)


# --- client ------------------------------------------------------------------------------------------------------------


@untested("exercised offline only through httpx.MockTransport; never run against the live TypeSafe / OpenRouter / OpenJev endpoints")
class DecisionClient:
    """Async HTTP client for one decision endpoint (one attempt per decision: latency matters more than retries)."""

    def __init__(
        self,
        url: str,
        *,
        dialect: WireDialect,
        model: str | None,
        api_key: str | None = None,
        timeout_s: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.url = resolve_endpoint(dialect, url)
        self.dialect = dialect
        self.model = model
        self._api_key = api_key
        self.timeout_s = timeout_s
        self._transport = transport
        self._extra = dict(extra_headers or {})
        self._client: httpx.AsyncClient | None = None

    def headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            h["Authorization"] = f"Bearer {self._api_key}"
        if self.dialect is WireDialect.OPENROUTER:
            h["X-Title"] = CLIENT_TITLE
        h.update(self._extra)
        return h

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport, timeout=httpx.Timeout(self.timeout_s))
        return self._client

    async def decide(self, state: str, question: ChoiceQuestion, question_id: str = QUESTION_ID) -> DecisionResult:
        """POST one request with one choice question; parse and return the answer."""
        body = build_request_body(self.model, state, {question_id: question})
        t0 = time.perf_counter()
        try:
            resp = await self._http().post(self.url, content=json.dumps(body), headers=self.headers())
        except httpx.TimeoutException as exc:
            raise DecisionTransportError("timeout", f"no answer within {self.timeout_s:.2f} s") from exc
        except httpx.HTTPError as exc:
            raise DecisionTransportError("transport", type(exc).__name__) from exc
        latency_ms = (time.perf_counter() - t0) * 1000.0
        code = resp.status_code
        if code in (401, 403):
            raise DecisionTransportError("auth", f"HTTP {code}: credentials rejected", code)
        if code == 429:
            raise DecisionTransportError("rate_limited", "HTTP 429", code)
        if code >= 500:
            raise DecisionTransportError("server_error", f"HTTP {code}", code)
        if code >= 400:
            raise DecisionTransportError(f"http_{code}", _error_text(resp), code)
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise MalformedResponse("response is not JSON") from exc
        answer = parse_choice_answer(data, list(question.criteria), question_id)
        model_id = data.get("model") if isinstance(data, Mapping) and isinstance(data.get("model"), str) else self.model
        usage = data.get("usage") if isinstance(data, Mapping) and isinstance(data.get("usage"), Mapping) else None
        return DecisionResult(answer=answer, latency_ms=latency_ms, model_id=model_id, status_code=code, usage=usage)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except (json.JSONDecodeError, ValueError):
        return f"HTTP {resp.status_code}"
    err = data.get("error") if isinstance(data, Mapping) else None
    if isinstance(err, Mapping):
        err = err.get("message")
    return f"HTTP {resp.status_code}" + (f": {str(err)[:120]}" if err else "")
