"""The strategist's tools: every M02 calculator plus the M01 ``knowledge_plan`` goal-graph tool.

Numbers never come from recall. The model asks, code computes over the version-pinned fact
base, and the answer (with the fact ids it used) goes back as a tool result:

* :meth:`StrategistToolbox.specs` - deterministic, name-sorted :class:`ToolSpec` s (a stable
  tool list keeps the provider's prompt-cache prefix stable);
* :meth:`StrategistToolbox.executor` - a :data:`ToolExecutor` for one call. Calculators run in
  a worker thread (Monte Carlo must not block the event loop). Every failure becomes an
  ``is_error`` result the model can read: unknown tool, invalid arguments, or an unavailable
  dependency (``loot_simulate`` without the client jar raises ``NotConfigured``);
* ``knowledge_plan`` without ``have`` plans from the verified inventory of this call's state
  digest (passed to M01 as ``inventory=``, so the result says ``inventory_source: ledger``),
  an explicit ``have`` is a hypothetical (``have_argument``), and with neither M01 reports
  ``unknown_planned_as_empty``: the provenance label comes from one place only;
* each call is published as :class:`~rsg.strategist.events.StrategistToolCalled`.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable, Mapping, Sequence

from rsg.calculators.tools import CalculatorToolbox, ToolArgumentError, UnknownTool, tool_descriptions, tool_names
from rsg.core.availability import Availability, HealthReport
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.knowledge import PLAN_TOOL, GoalGraph, call_plan_tool
from rsg.llm.base import ToolCall, ToolExecutor, ToolResult, ToolSpec

from .events import StrategistToolCalled

PLAN_TOOL_NAME = str(PLAN_TOOL["name"])
DEFAULT_RESULT_MAX_CHARS = 4000


def inventory_from_digest(digest: Mapping[str, Any] | None) -> dict[str, int] | None:
    """Verified inventory counts from a worldmodel digest (``inventory.items`` when known)."""
    if not isinstance(digest, Mapping):
        return None
    inv = digest.get("inventory")
    if not isinstance(inv, Mapping) or not inv.get("known"):
        return None
    items = inv.get("items")
    if not isinstance(items, Mapping):
        return None
    out: dict[str, int] = {}
    for k, v in items.items():
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[str(k)] = v
    return out


class StrategistToolbox:
    """Calculator + goal-graph tools bound to one fact base."""

    def __init__(
        self,
        calculators: CalculatorToolbox | None,
        graph: GoalGraph | None = None,
        *,
        names: Sequence[str] | None = None,
        bus: EventBus | None = None,
        result_max_chars: int = DEFAULT_RESULT_MAX_CHARS,
        run_in_thread: bool = True,
    ) -> None:
        self.calculators = calculators
        self.graph = graph
        self.bus = bus
        self.result_max_chars = result_max_chars
        self.run_in_thread = run_in_thread
        available = set(tool_names()) if calculators is not None else set()
        if graph is not None:
            available.add(PLAN_TOOL_NAME)
        if names is not None:
            unknown = sorted(set(names) - available)
            if unknown:
                raise ValueError(f"unknown strategist tools: {', '.join(unknown)}")
            available = set(names)
        self._names = tuple(sorted(available))

    @classmethod
    def from_facts(
        cls,
        facts: FactBase,
        *,
        settings: Settings | None = None,
        graph: GoalGraph | None = None,
        bus: EventBus | None = None,
        names: Sequence[str] | None = None,
    ) -> "StrategistToolbox":
        calc = CalculatorToolbox.from_settings(settings, facts) if settings is not None else CalculatorToolbox(facts)
        return cls(calc, graph if graph is not None else GoalGraph(facts), names=names, bus=bus)

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def specs(self) -> tuple[ToolSpec, ...]:
        """Tool definitions, sorted by name (stable across calls)."""
        calc = {d["name"]: d for d in tool_descriptions("anthropic")} if self.calculators is not None else {}
        out: list[ToolSpec] = []
        for n in self._names:
            if n == PLAN_TOOL_NAME:
                out.append(ToolSpec(name=n, description=str(PLAN_TOOL["description"]), input_schema=dict(PLAN_TOOL["input_schema"])))
            else:
                d = calc[n]
                out.append(ToolSpec(name=n, description=d["description"], input_schema=d["input_schema"]))
        return tuple(out)

    def availability(self) -> list[HealthReport]:
        reports = [
            HealthReport(
                component="strategist.tools",
                availability=Availability.AVAILABLE if self._names else Availability.DEGRADED,
                detail=f"{len(self._names)} tools",
            )
        ]
        if self.calculators is not None:
            reports += self.calculators.availability()
        return reports

    def executor(self, inventory: Mapping[str, int] | None = None) -> ToolExecutor:
        """A tool executor for one strategist call (``inventory``: verified counts or None)."""
        inv = None if inventory is None else dict(inventory)

        async def run(call: ToolCall) -> ToolResult:
            return await self.execute(call, inventory=inv)

        return run

    # -- execution -----------------------------------------------------------------------------------
    async def execute(self, call: ToolCall, *, inventory: Mapping[str, int] | None = None) -> ToolResult:
        t0 = time.perf_counter()
        fact_ids: list[str] = []
        error = ""
        try:
            if call.name not in self._names:
                raise UnknownTool(f"unknown tool {call.name!r}")
            if call.argument_error:
                raise ToolArgumentError(call.argument_error)
            fn = self._plan if call.name == PLAN_TOOL_NAME else self._calc
            payload = await (asyncio.to_thread(fn, call, inventory) if self.run_in_thread else _immediate(fn, call, inventory))
            fact_ids = [str(f) for f in payload.get("fact_ids_used", [])]
            result = ToolResult(call_id=call.id, content=self._render(payload))
        except UnknownTool as exc:
            error = str(exc.args[0]) if exc.args else str(exc)
            result = ToolResult(call_id=call.id, content=f"{error}; available: {', '.join(self._names)}", is_error=True)
        except ToolArgumentError as exc:
            error = str(exc)
            result = ToolResult(call_id=call.id, content=f"invalid arguments: {error}", is_error=True)
        except NotConfigured as exc:
            error = f"unavailable: {exc.what_to_set}"
            result = ToolResult(call_id=call.id, content=f"{call.name} is unavailable here ({exc.what_to_set}); do not guess the number", is_error=True)
        except Exception as exc:  # a tool failure must never crash the strategist call
            error = f"{type(exc).__name__}: {exc}"
            result = ToolResult(call_id=call.id, content=f"{call.name} failed ({type(exc).__name__}); do not guess the number", is_error=True)
        if self.bus is not None:
            self.bus.publish(
                StrategistToolCalled(
                    tool=call.name,
                    arguments=dict(call.arguments),
                    is_error=result.is_error,
                    fact_ids_used=fact_ids,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                    error=error[:300],
                )
            )
        return result

    def _calc(self, call: ToolCall, inventory: Mapping[str, int] | None) -> dict[str, Any]:
        assert self.calculators is not None
        return self.calculators.call_json(call.name, dict(call.arguments))

    def _plan(self, call: ToolCall, inventory: Mapping[str, int] | None) -> dict[str, Any]:
        assert self.graph is not None
        args = dict(call.arguments)
        unknown = sorted(set(args) - {"targets", "have"})
        if unknown:
            raise ToolArgumentError(f"knowledge_plan: unknown arguments {unknown}")
        if args.get("have") is None:
            args.pop("have", None)  # null means "use what you know", not an empty hypothetical
        try:
            return call_plan_tool(self.graph, args, inventory=None if inventory is None else dict(inventory))
        except (ValueError, TypeError, KeyError) as exc:
            raise ToolArgumentError(f"knowledge_plan: {exc}") from exc

    def _render(self, payload: Mapping[str, Any]) -> str:
        text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)
        if len(text) > self.result_max_chars:
            text = text[: self.result_max_chars] + f"...[truncated {len(text) - self.result_max_chars} chars]"
        return text


async def _immediate(fn: Callable[[ToolCall, Mapping[str, int] | None], dict[str, Any]], call: ToolCall, inv: Mapping[str, int] | None) -> dict[str, Any]:
    return fn(call, inv)


__all__ = ["PLAN_TOOL_NAME", "StrategistToolbox", "inventory_from_digest"]
