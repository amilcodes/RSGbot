"""OpenAI strategist client for GPT-6 Astra (Responses API, ``openai`` Python SDK, async).

Request shape:

* ``model``: ``models.openai_model`` (the Astra model id; there is no default because the id
  is set by the user once access exists), optional ``models.openai_base_url``.
* ``instructions`` carries the PROTOCOL block; ``input`` is one user message whose first
  part is the stable prefix (GOAL, PHASE_CARD, LESSONS) and whose second part is the
  per-call digest, options and trigger. ``prompt_cache_key`` is a fixed key so the
  provider's prefix cache routes repeated calls together.
* Calculators are ``function`` tools (non-strict: their schemas carry defaults and numeric
  bounds; arguments are validated by the calculator toolbox). The final answer uses
  ``text.format`` = ``json_schema`` with ``strict: true`` (the Directive wire schema lists
  every property as required and nullable, which strict mode needs). Tool choice is
  ``auto`` except ``none`` on the last allowed round.
* ``store: false``; reasoning items are requested with encrypted content and echoed back
  unchanged within the call's tool loop. Nothing is carried across calls.
* Refusal content parts and ``incomplete`` responses are reported as such, never parsed.

Fails closed: without ``models.openai_model`` and the key named by
``models.openai_api_key_env`` (default ``OPENAI_API_KEY``) construction raises
``NotConfigured``. Never exercised against the live API; the wire format is tested with a
mocked HTTP transport.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal, Mapping

import openai
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import Availability, HealthReport, placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.ruleset import Channel, Ruleset

from .base import (
    LlmError,
    LlmRequest,
    LlmResponse,
    LlmTimeout,
    RoundCallback,
    RoundUsage,
    StopKind,
    TokenUsage,
    ToolCall,
    ToolExecutor,
    ToolResult,
    report_round,
)

COMPONENT = "strategist.openai"
ENABLE_HINT = "set models.openai_model (the GPT-6 Astra id), export OPENAI_API_KEY (models.openai_api_key_env); models.strategist_provider: openai"
DEFAULT_PROMPT_CACHE_KEY = "rsg-strategist-v1"


class OpenAIClientConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str | None = None  # filled from models.openai_model
    reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh"] | None = "high"
    max_output_tokens: int = Field(8000, ge=256)
    prompt_cache_key: str | None = DEFAULT_PROMPT_CACHE_KEY
    request_timeout_s: float = Field(10.0, gt=0)
    max_retries: int = Field(0, ge=0, le=5)


def openai_availability(settings: Settings, env: Mapping[str, str] | None = None) -> HealthReport:
    """Configuration-level health without constructing a client (``rsg doctor``)."""
    try:
        settings.require("models.openai_model", component=COMPONENT, what="set models.openai_model to the GPT-6 Astra model id")
        settings.secret(settings.models.openai_api_key_env, component=COMPONENT, env=env)
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    return HealthReport(
        component=COMPONENT,
        availability=Availability.UNTESTED,
        detail=f"model {settings.models.openai_model}; live API never exercised here",
        enable_hint=ENABLE_HINT,
    )


def _map_error(exc: Exception) -> LlmError:
    if isinstance(exc, openai.APITimeoutError):
        return LlmTimeout("request timed out", provider="openai")
    if isinstance(exc, openai.RateLimitError):
        return LlmError("rate limited (429)", provider="openai", status_code=429)
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return LlmError(f"not authorised ({exc.status_code})", provider="openai", retryable=False, status_code=exc.status_code)
    if isinstance(exc, (openai.BadRequestError, openai.NotFoundError)):
        return LlmError(f"request rejected ({exc.status_code})", provider="openai", retryable=False, status_code=exc.status_code)
    if isinstance(exc, openai.APIStatusError):
        return LlmError(f"API error {exc.status_code}", provider="openai", retryable=exc.status_code >= 500, status_code=exc.status_code)
    if isinstance(exc, openai.APIConnectionError):
        return LlmError("connection error", provider="openai")
    return LlmError(f"unexpected client error: {type(exc).__name__}: {exc}", provider="openai", retryable=False)


def _usage(u: Any) -> TokenUsage:
    """Responses usage: ``input_tokens`` includes cached tokens; split them out."""
    if u is None:
        return TokenUsage()
    total_in = int(getattr(u, "input_tokens", 0) or 0)
    details = getattr(u, "input_tokens_details", None)
    cached = int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
    return TokenUsage(
        input_tokens=max(0, total_in - cached),
        output_tokens=int(getattr(u, "output_tokens", 0) or 0),
        cache_read_tokens=cached,
    )


def _item_param(item: Any) -> Any:
    dump = getattr(item, "model_dump", None)
    return dump(exclude_none=True, mode="json") if callable(dump) else item


@placeholder(COMPONENT, ENABLE_HINT)
@untested("GPT-6 Astra is not available here (no models.openai_model / OPENAI_API_KEY); wire format tested with a mocked HTTP transport only")
class OpenAIClient:
    """GPT-6 Astra as the strategist model. Raises NotConfigured until enabled; transport
    failures raise :class:`LlmError` (UNAVAILABLE, never a fabricated directive)."""

    provider = "openai"

    def __init__(self, sdk: Any, config: OpenAIClientConfig) -> None:
        if not config.model:
            raise NotConfigured(COMPONENT, "set models.openai_model to the GPT-6 Astra model id", config_key="models.openai_model")
        self._sdk = sdk
        self.config = config
        self.model = config.model

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        ruleset: Ruleset,
        *,
        env: Mapping[str, str] | None = None,
        http_client: Any = None,
        config: OpenAIClientConfig | None = None,
    ) -> "OpenAIClient":
        model = settings.require("models.openai_model", component=COMPONENT, what="set models.openai_model to the GPT-6 Astra model id")
        key = settings.secret(settings.models.openai_api_key_env, component=COMPONENT, env=env)
        ruleset.require(Channel.LLM_API)
        cfg = (config or OpenAIClientConfig()).model_copy(update={"model": model})
        kwargs: dict[str, Any] = {"api_key": key, "timeout": cfg.request_timeout_s, "max_retries": cfg.max_retries, "http_client": http_client}
        if settings.models.openai_base_url:
            kwargs["base_url"] = settings.models.openai_base_url
        return cls(openai.AsyncOpenAI(**kwargs), cfg)

    # -- request building ------------------------------------------------------------------------
    def first_input(self, request: LlmRequest) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        stable = request.stable_blocks()
        if stable:
            parts.append({"type": "input_text", "text": "\n\n".join(b.render() for b in stable)})
        volatile = request.volatile_blocks()
        if volatile:
            parts.append({"type": "input_text", "text": "\n\n".join(b.render() for b in volatile)})
        if not parts:
            raise ValueError("a strategist request needs at least one context block")
        return [{"role": "user", "content": parts}]

    def tools_param(self, request: LlmRequest) -> list[dict[str, Any]]:
        return [
            {"type": "function", "name": t.name, "description": t.description, "parameters": t.input_schema, "strict": False}
            for t in request.tools
        ]

    def build_params(self, request: LlmRequest, input_items: list[Any], *, final_round: bool) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.config.model,
            "instructions": request.system,
            "input": input_items,
            "text": {"format": {"type": "json_schema", "name": request.output_schema_name, "schema": request.output_schema, "strict": True}},
            "max_output_tokens": self.config.max_output_tokens,
            "store": False,
        }
        if self.config.reasoning_effort is not None:
            params["reasoning"] = {"effort": self.config.reasoning_effort}
            params["include"] = ["reasoning.encrypted_content"]
        if self.config.prompt_cache_key:
            params["prompt_cache_key"] = self.config.prompt_cache_key
        if request.tools:
            params["tools"] = self.tools_param(request)
            params["tool_choice"] = "none" if final_round else "auto"
        return params

    async def _create(self, params: dict[str, Any]) -> Any:
        try:
            return await self._sdk.responses.create(**params)
        except openai.OpenAIError as exc:
            raise _map_error(exc) from exc

    # -- the call --------------------------------------------------------------------------------
    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse:
        """Run the tool loop; each round's usage goes to ``on_round`` as soon as it arrives."""
        if request.images:
            # image input is not wired for this provider: refuse rather than drop the frame silently
            raise LlmError("image input is not supported by the OpenAI client", provider=self.provider, retryable=False)
        input_items: list[Any] = self.first_input(request)
        usage = TokenUsage()
        calls_made: list[ToolCall] = []
        request_ids: list[str] = []
        served = str(self.config.model)
        rounds = 0
        while True:
            final_round = rounds >= request.max_tool_rounds or len(calls_made) >= request.max_tool_calls
            resp = await self._create(self.build_params(request, input_items, final_round=final_round))
            rounds += 1
            round_usage = _usage(getattr(resp, "usage", None))
            usage = usage + round_usage
            served = str(getattr(resp, "model", None) or served)
            report_round(on_round, RoundUsage(provider=self.provider, model_served=served, round=rounds, usage=round_usage))
            rid = getattr(resp, "_request_id", None) or getattr(resp, "id", None)
            if rid:
                request_ids.append(str(rid))
            output = list(getattr(resp, "output", None) or [])

            def done(kind: StopKind, text: str | None = None, detail: str | None = None) -> LlmResponse:
                return LlmResponse(
                    provider=self.provider,
                    model_requested=str(self.config.model),
                    model_served=served,
                    text=text,
                    stop=kind,
                    stop_detail=detail,
                    usage=usage,
                    rounds=rounds,
                    tool_calls=tuple(calls_made),
                    request_ids=tuple(request_ids),
                )

            texts: list[str] = []
            refusals: list[str] = []
            for item in output:
                if getattr(item, "type", None) != "message":
                    continue
                for part in getattr(item, "content", None) or []:
                    ptype = getattr(part, "type", None)
                    if ptype == "refusal":
                        refusals.append(str(getattr(part, "refusal", "") or ""))
                    elif ptype == "output_text":
                        texts.append(str(getattr(part, "text", "") or ""))
            if refusals:
                return done(StopKind.REFUSAL, detail="refusal: " + " ".join(refusals)[:200])
            status = getattr(resp, "status", None)
            if status == "incomplete":
                reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
                kind = StopKind.MAX_TOKENS if reason == "max_output_tokens" else StopKind.OTHER
                return done(kind, detail=f"incomplete response ({reason})")
            fcalls = [i for i in output if getattr(i, "type", None) == "function_call"]
            if not fcalls:
                if status not in (None, "completed"):
                    return done(StopKind.OTHER, detail=f"unexpected status {status!r}")
                return done(StopKind.END, text="".join(texts))
            if final_round:
                return done(StopKind.TOOL_LIMIT, detail="tool use requested after the tool budget was spent")
            input_items.extend(_item_param(i) for i in output)
            input_items.extend(await self._run_tools(fcalls, calls_made, request.max_tool_calls, execute_tool))

    async def _run_tools(
        self, fcalls: list[Any], calls_made: list[ToolCall], max_calls: int, execute_tool: ToolExecutor
    ) -> list[dict[str, Any]]:
        pending: list[tuple[ToolCall, bool]] = []
        for f in fcalls:
            raw = getattr(f, "arguments", "") or "{}"
            try:
                parsed = json.loads(raw)
                args, err = (parsed, None) if isinstance(parsed, dict) else ({}, "tool arguments were not a JSON object")
            except json.JSONDecodeError:
                args, err = {}, "tool arguments were not valid JSON"
            call = ToolCall(id=str(getattr(f, "call_id", None) or getattr(f, "id", "")), name=str(f.name), arguments=args, argument_error=err)
            within = len(calls_made) < max_calls
            if within:
                calls_made.append(call)
            pending.append((call, within))

        async def run(call: ToolCall, within: bool) -> ToolResult:
            if not within:
                return ToolResult(call_id=call.id, content="tool-call budget for this strategist call is spent; answer now", is_error=True)
            if call.argument_error:
                return ToolResult(call_id=call.id, content=call.argument_error, is_error=True)
            return await execute_tool(call)

        results = await asyncio.gather(*(run(c, w) for c, w in pending))
        return [
            {"type": "function_call_output", "call_id": r.call_id, "output": (("ERROR: " + r.content) if r.is_error else r.content)}
            for r in results
        ]

    def availability(self) -> HealthReport:
        return HealthReport(
            component=COMPONENT,
            availability=Availability.UNTESTED,
            detail=f"configured for {self.config.model}; live API never exercised here",
            enable_hint=ENABLE_HINT,
        )


__all__ = ["COMPONENT", "OpenAIClient", "OpenAIClientConfig", "openai_availability"]
