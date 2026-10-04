"""Strategist implementations of :class:`rsg.core.strategist.Strategist`.

* :class:`LlmStrategist` - one :class:`StrategistRequest` -> one provider call (with the
  calculator tool loop) -> one parsed :class:`Directive` or a counted failure. Statuses:
  OK (valid directive), INVALID (answer failed validation; rejected, never repaired),
  UNAVAILABLE (transport error, a provider refusal or any unexpected client failure; no
  directive), TIMEOUT. STALE is decided by the scheduler, which knows the current stage epoch.
  Usage is metered per provider round trip as it arrives, so a call the scheduler cancels
  (call budget, stage change) still records the rounds it was billed for; the cancellation
  itself is counted under the reason the scheduler gave (``task.cancel("timeout" | "stale")``).
* :class:`UnavailableStrategist` - what ``build_strategist`` returns when no provider is
  configured: every consult is UNAVAILABLE, nothing is fabricated, and a
  ``NotConfiguredEncountered`` event is published once.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from rsg.core.availability import Availability, HealthReport
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.knowledge import PhaseTable
from rsg.core.strategist import ContextSection, StrategistRequest, StrategistResult, StrategistStatus
from rsg.llm.base import ContextBlock, LlmClient, LlmError, LlmRequest, LlmResponse, LlmTimeout, RoundUsage, StopKind, ToolExecutor, no_tools
from rsg.llm.usage import UsageMeter

from .context import offered_from_options_text
from .events import StrategistOutputRejected
from .parse import DIRECTIVE_OUTPUT_SCHEMA, LessonNote, ParseContext, ParseResult, RejectReason, parse_directive
from .tools import StrategistToolbox, inventory_from_digest

STABLE_SECTIONS = frozenset({ContextSection.GOAL, ContextSection.PHASE_CARD, ContextSection.LESSONS})
"""Sections that close the cached prefix (with PROTOCOL as the system block)."""


@dataclass
class StrategistStats:
    """Counters for the run report (invalid answers are counted by reason)."""

    calls: int = 0
    by_status: Counter[str] = field(default_factory=Counter)
    invalid_by_reason: Counter[str] = field(default_factory=Counter)
    refusals: int = 0
    tool_calls: int = 0
    transport_errors: int = 0
    unexpected_errors: int = 0  # non-LlmError exceptions from the client (reported UNAVAILABLE)
    cancelled: int = 0  # calls cancelled before an answer (also in by_status under the reason)

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "by_status": dict(self.by_status),
            "invalid_by_reason": dict(self.invalid_by_reason),
            "refusals": self.refusals,
            "tool_calls": self.tool_calls,
            "transport_errors": self.transport_errors,
            "unexpected_errors": self.unexpected_errors,
            "cancelled": self.cancelled,
        }


CANCEL_REASONS = frozenset({StrategistStatus.TIMEOUT.value, StrategistStatus.STALE.value})
"""Cancellation messages the scheduler uses; anything else is counted as ``cancelled``."""


@dataclass
class _CallAccount:
    """Usage reported round by round during one call (flushed even when the call is cancelled)."""

    rounds: int = 0
    cost: float | None = 0.0
    priced: bool = True
    last_model: str | None = None  # the model that served the latest round (server-side fallback may switch it)

    def add(self, cost: float | None, model: str | None = None) -> None:
        self.rounds += 1
        self.last_model = model or self.last_model
        if cost is None:
            self.priced = False
        elif self.cost is not None:
            self.cost += cost

    @property
    def total_cost(self) -> float | None:
        return self.cost if self.priced else None


def _accepts_on_round(client: Any) -> bool:
    try:
        params = inspect.signature(client.complete).parameters
    except (TypeError, ValueError):
        return False
    return "on_round" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


@dataclass(frozen=True)
class ConsultOutcome:
    """The core result plus what only the scheduler needs (lesson notes, rejection detail)."""

    result: StrategistResult
    lesson_notes: tuple[LessonNote, ...] = ()
    parse: ParseResult | None = None
    response: LlmResponse | None = None


def request_to_llm(request: StrategistRequest, *, tools: tuple[Any, ...] = (), max_tool_rounds: int = 4, max_tool_calls: int = 8) -> LlmRequest:
    """Split a strategist request into the cached system block, the stable prefix and the per-call tail."""
    sections = request.ordered_sections()
    system = next(t for s, t in sections if s is ContextSection.PROTOCOL)
    rest = [(s, t) for s, t in sections if s is not ContextSection.PROTOCOL]
    last_stable = max((i for i, (s, _) in enumerate(rest) if s in STABLE_SECTIONS), default=-1)
    blocks = tuple(ContextBlock(name=s.name, text=t, cache_breakpoint=(i == last_stable)) for i, (s, t) in enumerate(rest))
    return LlmRequest(
        system=system,
        blocks=blocks,
        tools=tools,
        output_schema=DIRECTIVE_OUTPUT_SCHEMA,
        max_tool_rounds=max_tool_rounds,
        max_tool_calls=max_tool_calls,
    )


class LlmStrategist:
    """A frontier model behind :class:`LlmClient`, with calculator tools and strict parsing."""

    def __init__(
        self,
        client: LlmClient,
        *,
        toolbox: StrategistToolbox | None = None,
        bus: EventBus | None = None,
        usage: UsageMeter | None = None,
        max_tool_rounds: int = 4,
        max_tool_calls: int = 8,
        phase_table: PhaseTable | None = None,
        known_routes: Iterable[str] | None = None,
    ) -> None:
        self.client = client
        self.toolbox = toolbox
        self.bus = bus
        self.usage = usage or UsageMeter()
        self.max_tool_rounds = max_tool_rounds
        self.max_tool_calls = max_tool_calls
        self.phase_table = phase_table  # validates the bare consult() path (no parse context given)
        self.known_routes = frozenset(known_routes) if known_routes is not None else None
        self.stats = StrategistStats()
        self._reports_rounds = _accepts_on_round(client)

    @property
    def model_id(self) -> str:
        return self.client.model

    def availability(self) -> HealthReport:
        return self.client.availability()

    def llm_request(self, request: StrategistRequest) -> LlmRequest:
        tools = self.toolbox.specs() if self.toolbox is not None else ()
        return request_to_llm(request, tools=tools, max_tool_rounds=self.max_tool_rounds, max_tool_calls=self.max_tool_calls)

    async def count_tokens(self, request: StrategistRequest) -> int | None:
        """Exact input tokens when the client supports it (Anthropic ``count_tokens``), else None."""
        counter = getattr(self.client, "count_tokens", None)
        if counter is None:
            return None
        return int(await counter(self.llm_request(request)))

    async def consult(self, request: StrategistRequest) -> StrategistResult:
        """The core protocol: offered skills are recovered from the OPTIONS section text."""
        return (await self.consult_detailed(request)).result

    async def consult_detailed(
        self,
        request: StrategistRequest,
        parse_context: ParseContext | None = None,
        *,
        digest: Mapping[str, Any] | None = None,
    ) -> ConsultOutcome:
        ctx = parse_context or ParseContext(
            model_id="",
            stage_epoch=request.stage_epoch,
            offered_skills=offered_from_options_text(request.sections.get(ContextSection.OPTIONS, "")),
            phase_table=self.phase_table,
            known_routes=self.known_routes,
        )
        executor: ToolExecutor = self.toolbox.executor(inventory_from_digest(digest)) if self.toolbox is not None else no_tools
        self.stats.calls += 1
        t0 = time.perf_counter()
        account = _CallAccount()

        def on_round(r: RoundUsage) -> None:
            account.add(self.usage.add_round(r.provider, r.model_served, r.usage), r.model_served)

        def unanswered() -> None:
            """Count a call whose last round never returned (its billed rounds are already metered)."""
            self.usage.count_call(self.client.provider, account.last_model or self.model_id, complete=False)

        def failed(status: StrategistStatus, error: str) -> ConsultOutcome:
            base = {"model_id": self.model_id, "latency_s": time.perf_counter() - t0, "error": error}
            if account.rounds:
                base["cost_usd"] = account.total_cost
            return self._finish(StrategistResult(status=status, **base))

        try:
            llm_request = self.llm_request(request)
            if self._reports_rounds:
                resp = await self.client.complete(llm_request, executor, on_round=on_round)
            else:
                resp = await self.client.complete(llm_request, executor)
        except asyncio.CancelledError as exc:
            reason = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
            self.stats.cancelled += 1
            self.stats.by_status[reason if reason in CANCEL_REASONS else "cancelled"] += 1
            unanswered()
            raise
        except LlmTimeout as exc:
            unanswered()
            return failed(StrategistStatus.TIMEOUT, str(exc))
        except LlmError as exc:
            self.stats.transport_errors += 1
            if account.rounds:
                unanswered()
            return failed(StrategistStatus.UNAVAILABLE, str(exc))
        except Exception as exc:  # a client bug must never take the strategist loop down
            self.stats.unexpected_errors += 1
            if account.rounds:
                unanswered()
            return failed(StrategistStatus.UNAVAILABLE, f"unexpected client failure: {type(exc).__name__}: {exc}"[:500])
        latency = time.perf_counter() - t0
        self.stats.tool_calls += len(resp.tool_calls)
        if account.rounds:
            cost = account.total_cost
            self.usage.count_call(resp.provider, resp.model_served)
        else:  # the client did not report rounds: meter the whole response now
            cost = self.usage.add(resp.provider, resp.model_served, resp.usage)
        base: dict[str, Any] = {
            "model_id": resp.model_served,
            "latency_s": latency,
            "tokens_in": resp.usage.total_input,
            "tokens_out": resp.usage.output_tokens,
            "cached_tokens": resp.usage.cache_read_tokens,
            "cost_usd": cost,
        }
        if resp.stop is StopKind.REFUSAL:
            self.stats.refusals += 1
            return self._finish(StrategistResult(status=StrategistStatus.UNAVAILABLE, error=f"provider declined: {resp.stop_detail}", **base), response=resp)
        if resp.stop is not StopKind.END:
            reason = {StopKind.MAX_TOKENS: "truncated", StopKind.TOOL_LIMIT: "tool_limit"}.get(resp.stop, "stop_" + resp.stop.value)
            self._rejected(reason, resp.stop_detail or resp.stop.value, resp.model_served, request.stage_epoch)
            return self._finish(StrategistResult(status=StrategistStatus.INVALID, error=f"{reason}: {resp.stop_detail}", **base), response=resp)
        parsed = parse_directive(resp.text, ctx.with_model(resp.model_served))
        if parsed.directive is None:
            assert parsed.rejection is not None
            self._rejected(parsed.rejection.reason.value, parsed.rejection.detail, resp.model_served, request.stage_epoch)
            return self._finish(
                StrategistResult(status=StrategistStatus.INVALID, error=f"{parsed.rejection.reason.value}: {parsed.rejection.detail}", **base),
                parsed=parsed,
                response=resp,
            )
        return self._finish(
            StrategistResult(status=StrategistStatus.OK, directive=parsed.directive, **base),
            parsed=parsed,
            response=resp,
        )

    def _rejected(self, reason: str, detail: str, model_id: str, stage_epoch: int) -> None:
        self.stats.invalid_by_reason[reason] += 1
        if self.bus is not None:
            self.bus.publish(StrategistOutputRejected(reason=reason, detail=detail[:500], model_id=model_id, stage_epoch=stage_epoch))

    def _finish(self, result: StrategistResult, *, parsed: ParseResult | None = None, response: LlmResponse | None = None) -> ConsultOutcome:
        self.stats.by_status[result.status.value] += 1
        notes = parsed.lesson_notes if parsed is not None and parsed.ok else ()
        return ConsultOutcome(result=result, lesson_notes=notes, parse=parsed, response=response)


class UnavailableStrategist:
    """Fail-closed stand-in when no strategist provider is configured: always UNAVAILABLE."""

    def __init__(self, component: str, what_to_set: str, *, bus: EventBus | None = None, detail: str = "") -> None:
        self.component = component
        self.what_to_set = what_to_set
        self.detail = detail or f"{component} is not configured: {what_to_set}"
        self.bus = bus
        self.stats = StrategistStats()
        self.usage = UsageMeter()
        self._announced = False
        self.announce()

    model_id = "none"

    def announce(self) -> None:
        if self._announced or self.bus is None:
            return
        self._announced = True
        self.bus.publish(NotConfiguredEncountered(component=self.component, what_to_set=self.what_to_set))

    def availability(self) -> HealthReport:
        return HealthReport(component=self.component, availability=Availability.NOT_CONFIGURED, detail=self.detail, enable_hint=self.what_to_set)

    async def consult(self, request: StrategistRequest) -> StrategistResult:
        return (await self.consult_detailed(request)).result

    async def consult_detailed(self, request: StrategistRequest, parse_context: ParseContext | None = None, *, digest: Any = None) -> ConsultOutcome:
        self.stats.calls += 1
        self.stats.by_status[StrategistStatus.UNAVAILABLE.value] += 1
        return ConsultOutcome(result=StrategistResult(status=StrategistStatus.UNAVAILABLE, error=self.detail))


__all__ = [
    "STABLE_SECTIONS",
    "ConsultOutcome",
    "LlmStrategist",
    "RejectReason",
    "StrategistStats",
    "UnavailableStrategist",
    "request_to_llm",
]
