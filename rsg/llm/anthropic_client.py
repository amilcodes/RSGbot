"""Anthropic strategist client (Messages API, ``anthropic`` Python SDK 1.x, async).

Request shape (one strategist call, possibly several tool-use round trips):

* ``model``: ``models.anthropic_model`` (default ``claude-opus-5-5``; ``claude-fable-5-1`` is
  the supported alternative). Thinking is adaptive (``thinking: {type: "adaptive"}``; it
  cannot be disabled on these models) and depth is set with ``output_config.effort`` from
  ``models.anthropic_effort`` (set explicitly: Opus 5.5 defaults to ``medium``).
* Prompt caching: ``cache_control`` on the PROTOCOL system block and on the last block of
  the stable prefix (GOAL, PHASE_CARD, LESSONS). Render order is tools -> system ->
  messages, the tool list is deterministic, so the whole stable prefix is cacheable and
  the per-call digest, options and trigger come after the last breakpoint.
* Structured outputs: the final answer follows the Directive wire schema through
  ``output_config.format`` (``json_schema``). Tool choice is never forced (``any``/``tool``
  return 400 on these models); only the last allowed round sends ``tool_choice: none`` so
  the model must answer.
* Refusals: ``stop_reason == "refusal"`` is checked before content is read and reported
  as :attr:`StopKind.REFUSAL` with the ``stop_details`` category; nothing is parsed from it.
  Server-side fallbacks are opted into by default (``fallbacks: "default"`` with the
  ``server-side-fallback-2026-07-01`` beta), so a declined request is re-run on Anthropic's
  recommended model for that refusal category; the served model is reported.
* Each tool-use turn appends the assistant content unchanged (thinking blocks included),
  then all tool results in one user message. The conversation is append-only within a call
  and is never carried across calls (no transcript).

Fails closed: without the API key named by ``models.anthropic_api_key_env`` (default
``ANTHROPIC_API_KEY``) construction raises ``NotConfigured``. Never exercised against the live
API here; the wire format is tested with a mocked HTTP transport.
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal, Mapping

import anthropic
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

COMPONENT = "strategist.anthropic"
ENABLE_HINT = "export ANTHROPIC_API_KEY (or the variable named by models.anthropic_api_key_env); models.strategist_provider: anthropic"
DEFAULT_MODEL = "claude-opus-5-5"
ALTERNATIVE_MODEL = "claude-fable-5-1"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class AnthropicClientConfig(BaseModel):
    """Per-deployment knobs. ``from_settings`` fills model and effort from ``Settings.models``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = DEFAULT_MODEL
    effort: Effort = "high"
    max_tokens: int = Field(8000, ge=256, le=128000)
    fallbacks: Literal["default"] | None = "default"  # server-side refusal fallback (beta)
    cache_ttl: Literal["5m", "1h"] = "5m"
    thinking_display: Literal["omitted", "summarized"] = "omitted"
    request_timeout_s: float = Field(10.0, gt=0)  # per HTTP request; the scheduler's call budget wraps the whole call
    max_retries: int = Field(0, ge=0, le=5)  # the call budget is seconds: the scheduler re-triggers instead


def anthropic_availability(settings: Settings, env: Mapping[str, str] | None = None) -> HealthReport:
    """Configuration-level health without constructing a client (``rsg doctor``)."""
    try:
        settings.secret(settings.models.anthropic_api_key_env, component=COMPONENT, env=env)
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    return HealthReport(
        component=COMPONENT,
        availability=Availability.UNTESTED,
        detail=f"key present; model {settings.models.anthropic_model}; live API never exercised here",
        enable_hint=ENABLE_HINT,
    )


def _map_error(exc: Exception) -> LlmError:
    """SDK exception -> LlmError (most specific first; timeouts are connection errors)."""
    if isinstance(exc, anthropic.APITimeoutError):
        return LlmTimeout("request timed out", provider="anthropic")
    if isinstance(exc, anthropic.RateLimitError):
        return LlmError("rate limited (429)", provider="anthropic", status_code=429)
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return LlmError(f"not authorised ({exc.status_code})", provider="anthropic", retryable=False, status_code=exc.status_code)
    if isinstance(exc, (anthropic.BadRequestError, anthropic.NotFoundError)):
        return LlmError(f"request rejected ({exc.status_code}): {exc.message}", provider="anthropic", retryable=False, status_code=exc.status_code)
    if isinstance(exc, anthropic.APIStatusError):
        return LlmError(f"API error {exc.status_code}", provider="anthropic", retryable=exc.status_code >= 500, status_code=exc.status_code)
    if isinstance(exc, anthropic.APIConnectionError):
        return LlmError("connection error", provider="anthropic")
    return LlmError(f"unexpected client error: {type(exc).__name__}: {exc}", provider="anthropic", retryable=False)


def _usage(u: Any, *, cache_ttl: str = "5m") -> TokenUsage:
    """Messages usage -> TokenUsage. Cache writes are split by TTL from ``usage.cache_creation``
    (``ephemeral_5m_input_tokens`` / ``ephemeral_1h_input_tokens``) because 1-hour writes bill
    at a higher rate; without that breakdown every write is attributed to ``cache_ttl``."""
    if u is None:
        return TokenUsage()
    writes = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
    breakdown = getattr(u, "cache_creation", None)
    w1h: int | None = None
    if breakdown is not None:
        raw = breakdown.get("ephemeral_1h_input_tokens") if isinstance(breakdown, Mapping) else getattr(breakdown, "ephemeral_1h_input_tokens", None)
        if raw is not None:
            w1h = int(raw or 0)
    if w1h is None:
        w1h = writes if cache_ttl == "1h" else 0
    return TokenUsage(
        input_tokens=int(getattr(u, "input_tokens", 0) or 0),
        output_tokens=int(getattr(u, "output_tokens", 0) or 0),
        cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
        cache_write_tokens=writes,
        cache_write_1h_tokens=min(writes, max(0, w1h)),
    )


def _block_param(block: Any) -> Any:
    """Echo a response content block back unchanged (thinking blocks included)."""
    to_dict = getattr(block, "to_dict", None)
    return to_dict() if callable(to_dict) else block


@placeholder(COMPONENT, ENABLE_HINT)
@untested("Anthropic Messages API not reachable here (no ANTHROPIC_API_KEY); wire format tested with a mocked HTTP transport only")
class AnthropicClient:
    """Claude as the strategist model. Raises NotConfigured until a key is exported; transport
    failures raise :class:`LlmError` (the strategist reports UNAVAILABLE, never a fabricated directive)."""

    provider = "anthropic"

    def __init__(self, sdk: Any, config: AnthropicClientConfig | None = None) -> None:
        self._sdk = sdk
        self.config = config or AnthropicClientConfig()
        self.model = self.config.model

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        ruleset: Ruleset,
        *,
        env: Mapping[str, str] | None = None,
        http_client: Any = None,
        config: AnthropicClientConfig | None = None,
    ) -> "AnthropicClient":
        """Build from ``Settings.models``; NotConfigured without the key, PrivilegedChannelForbidden
        when the process role holds no ``LLM_API`` grant."""
        key = settings.secret(settings.models.anthropic_api_key_env, component=COMPONENT, env=env)
        settings.require("models.anthropic_model", component=COMPONENT, what="set models.anthropic_model (default claude-opus-5-5)")
        ruleset.require(Channel.LLM_API)
        cfg = (config or AnthropicClientConfig()).model_copy(
            update={"model": settings.models.anthropic_model, "effort": settings.models.anthropic_effort}
        )
        sdk = anthropic.AsyncAnthropic(
            api_key=key,
            timeout=cfg.request_timeout_s,
            max_retries=cfg.max_retries,
            http_client=http_client,
        )
        return cls(sdk, cfg)

    # -- request building ------------------------------------------------------------------------
    def _cache_control(self) -> dict[str, str]:
        cc: dict[str, str] = {"type": "ephemeral"}
        if self.config.cache_ttl != "5m":
            cc["ttl"] = self.config.cache_ttl
        return cc

    def system_param(self, request: LlmRequest) -> list[dict[str, Any]]:
        return [{"type": "text", "text": request.system, "cache_control": self._cache_control()}]

    def first_user_message(self, request: LlmRequest) -> dict[str, Any]:
        content: list[dict[str, Any]] = []
        stable = request.stable_blocks()
        if stable:
            content.append({"type": "text", "text": "\n\n".join(b.render() for b in stable), "cache_control": self._cache_control()})
        for img in request.images:  # after the cached prefix: frames change every call
            if img.label:
                content.append({"type": "text", "text": img.label})
            content.append(img.content_block())
        volatile = request.volatile_blocks()
        if volatile:
            content.append({"type": "text", "text": "\n\n".join(b.render() for b in volatile)})
        if not content:
            raise ValueError("a strategist request needs at least one context block")
        return {"role": "user", "content": content}

    def tools_param(self, request: LlmRequest) -> list[dict[str, Any]]:
        return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in request.tools]

    def build_params(self, request: LlmRequest, messages: list[dict[str, Any]], *, final_round: bool) -> dict[str, Any]:
        """Keyword arguments for one ``messages.create`` round trip."""
        thinking: dict[str, Any] = {"type": "adaptive"}
        if self.config.thinking_display != "omitted":
            thinking["display"] = self.config.thinking_display
        params: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "system": self.system_param(request),
            "messages": messages,
            "thinking": thinking,
            "output_config": {
                "effort": self.config.effort,
                "format": {"type": "json_schema", "schema": request.output_schema},
            },
        }
        if request.tools:
            params["tools"] = self.tools_param(request)
            if final_round:
                params["tool_choice"] = {"type": "none"}
        if self.config.fallbacks is not None:
            params["fallbacks"] = self.config.fallbacks
            params["betas"] = [FALLBACK_BETA]
        return params

    async def _create(self, params: dict[str, Any]) -> Any:
        try:
            if "betas" in params:
                return await self._sdk.beta.messages.create(**params)
            return await self._sdk.messages.create(**params)
        except anthropic.AnthropicError as exc:
            raise _map_error(exc) from exc

    # -- the call --------------------------------------------------------------------------------
    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse:
        """Run the tool loop; each round's usage goes to ``on_round`` as soon as it arrives."""
        messages: list[dict[str, Any]] = [self.first_user_message(request)]
        usage = TokenUsage()
        calls_made: list[ToolCall] = []
        request_ids: list[str] = []
        served = self.config.model
        rounds = 0
        while True:
            calls_left = request.max_tool_calls - len(calls_made)
            final_round = rounds >= request.max_tool_rounds or calls_left <= 0
            resp = await self._create(self.build_params(request, messages, final_round=final_round))
            rounds += 1
            round_usage = _usage(getattr(resp, "usage", None), cache_ttl=self.config.cache_ttl)
            usage = usage + round_usage
            served = str(getattr(resp, "model", None) or served)
            report_round(on_round, RoundUsage(provider=self.provider, model_served=served, round=rounds, usage=round_usage))
            rid = getattr(resp, "_request_id", None)
            if rid:
                request_ids.append(str(rid))
            stop = getattr(resp, "stop_reason", None)
            content = list(getattr(resp, "content", None) or [])

            def done(kind: StopKind, text: str | None = None, detail: str | None = None) -> LlmResponse:
                return LlmResponse(
                    provider=self.provider,
                    model_requested=self.config.model,
                    model_served=served,
                    text=text,
                    stop=kind,
                    stop_detail=detail,
                    usage=usage,
                    rounds=rounds,
                    tool_calls=tuple(calls_made),
                    request_ids=tuple(request_ids),
                )

            if stop == "refusal":  # check before reading content
                details = getattr(resp, "stop_details", None)
                category = getattr(details, "category", None) if details is not None else None
                return done(StopKind.REFUSAL, detail=f"refusal category={category}")
            if stop == "max_tokens":
                return done(StopKind.MAX_TOKENS, detail="max_tokens reached; output discarded")
            if stop in ("end_turn", "stop_sequence"):
                text = "".join(getattr(b, "text", "") for b in content if getattr(b, "type", None) == "text")
                return done(StopKind.END, text=text)
            if stop == "pause_turn":
                messages.append({"role": "assistant", "content": [_block_param(b) for b in content]})
                if final_round:
                    return done(StopKind.TOOL_LIMIT, detail="paused turn on the final round")
                continue
            if stop != "tool_use":
                return done(StopKind.OTHER, detail=f"unexpected stop_reason {stop!r}")
            uses = [b for b in content if getattr(b, "type", None) == "tool_use"]
            if final_round or not uses:
                return done(StopKind.TOOL_LIMIT, detail="tool use requested after the tool budget was spent")
            messages.append({"role": "assistant", "content": [_block_param(b) for b in content]})
            results = await self._run_tools(uses, calls_made, request.max_tool_calls, execute_tool)
            messages.append({"role": "user", "content": results})

    async def _run_tools(
        self, uses: list[Any], calls_made: list[ToolCall], max_calls: int, execute_tool: ToolExecutor
    ) -> list[dict[str, Any]]:
        """Run this turn's tool calls concurrently; every tool_use id gets exactly one result."""
        pending: list[tuple[ToolCall, bool]] = []
        for u in uses:
            raw = getattr(u, "input", None)
            args, err = (dict(raw), None) if isinstance(raw, Mapping) else ({}, "tool input was not a JSON object")
            call = ToolCall(id=str(u.id), name=str(u.name), arguments=args, argument_error=err)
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
        return [{"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error} for r in results]

    async def count_tokens(self, request: LlmRequest) -> int:
        """Exact input-token count of the first round trip (``messages.count_tokens``)."""
        params: dict[str, Any] = {
            "model": self.config.model,
            "system": self.system_param(request),
            "messages": [self.first_user_message(request)],
        }
        if request.tools:
            params["tools"] = self.tools_param(request)
        try:
            res = await self._sdk.messages.count_tokens(**params)
        except anthropic.AnthropicError as exc:
            raise _map_error(exc) from exc
        return int(res.input_tokens)

    def availability(self) -> HealthReport:
        return HealthReport(
            component=COMPONENT,
            availability=Availability.UNTESTED,
            detail=f"configured for {self.config.model} (effort {self.config.effort}); live API never exercised here",
            enable_hint=ENABLE_HINT,
        )


__all__ = [
    "ALTERNATIVE_MODEL",
    "COMPONENT",
    "DEFAULT_MODEL",
    "FALLBACK_BETA",
    "AnthropicClient",
    "AnthropicClientConfig",
    "anthropic_availability",
]
