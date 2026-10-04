"""Test doubles and wire fixtures for the strategist's LLM clients. Never used at run time.

* :class:`ScriptedLlmClient` - an :class:`~rsg.llm.base.LlmClient` that replays scripted
  replies (optionally executing scripted tool calls through the real tool executor first).
* :func:`anthropic_message` / :func:`responses_object` - JSON bodies shaped like the
  Anthropic Messages and OpenAI Responses APIs, for ``httpx2.MockTransport`` handlers that
  drive the real SDK clients offline.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import dataclass, field
from typing import Any

from rsg.core.availability import Availability, HealthReport

from .base import LlmRequest, LlmResponse, RoundCallback, RoundUsage, StopKind, TokenUsage, ToolCall, ToolExecutor, ToolResult, report_round


@dataclass
class ScriptedReply:
    """One scripted strategist call.

    Timeline: sleep ``delay_s``; raise ``raise_exc`` if set; with ``tool_calls``, report a first
    round costing ``tool_round_usage``, run the tools, then sleep ``delay_after_tools_s``; finally
    report the answering round (``usage``) and return. The returned usage is the sum of the
    reported rounds, as the real clients do.
    """

    text: str | None = None
    stop: StopKind = StopKind.END
    tool_calls: tuple[ToolCall, ...] = ()
    usage: TokenUsage = field(default_factory=lambda: TokenUsage(input_tokens=1200, output_tokens=180, cache_read_tokens=2400))
    delay_s: float = 0.0
    raise_exc: Exception | None = None
    model_served: str | None = None
    stop_detail: str | None = None
    tool_round_usage: TokenUsage = field(default_factory=TokenUsage)
    delay_after_tools_s: float = 0.0


class ScriptedLlmClient:
    """Replays :class:`ScriptedReply` objects in order (the last one repeats)."""

    provider = "scripted"

    def __init__(self, replies: list[ScriptedReply] | None = None, *, model: str = "scripted-model") -> None:
        self.model = model
        self.replies = list(replies or [])
        self.requests: list[LlmRequest] = []
        self.tool_results: list[ToolResult] = []
        self.calls = 0

    def push(self, reply: ScriptedReply) -> None:
        self.replies.append(reply)

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse:
        self.requests.append(request)
        idx = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        if idx < 0:
            raise RuntimeError("ScriptedLlmClient has no scripted reply")
        r = self.replies[idx]
        if r.delay_s:
            await asyncio.sleep(r.delay_s)
        if r.raise_exc is not None:
            raise r.raise_exc
        served = r.model_served or self.model
        total = r.usage
        rounds = 1
        if r.tool_calls:
            report_round(on_round, RoundUsage(provider=self.provider, model_served=served, round=1, usage=r.tool_round_usage))
            for call in r.tool_calls:
                self.tool_results.append(await execute_tool(call))
            if r.delay_after_tools_s:
                await asyncio.sleep(r.delay_after_tools_s)
            total = r.tool_round_usage + r.usage
            rounds = 2
        report_round(on_round, RoundUsage(provider=self.provider, model_served=served, round=rounds, usage=r.usage))
        return LlmResponse(
            provider=self.provider,
            model_requested=self.model,
            model_served=served,
            text=r.text,
            stop=r.stop,
            stop_detail=r.stop_detail,
            usage=total,
            rounds=rounds,
            tool_calls=r.tool_calls,
        )

    def availability(self) -> HealthReport:
        return HealthReport(component="strategist.scripted", availability=Availability.AVAILABLE, detail="test double")


_ids = itertools.count(1)


def anthropic_message(
    content: list[dict[str, Any]],
    *,
    stop_reason: str = "end_turn",
    model: str = "claude-opus-5-5",
    usage: dict[str, int] | None = None,
    stop_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Messages API response body."""
    body: dict[str, Any] = {
        "id": f"msg_test_{next(_ids)}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 900, "output_tokens": 150, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 3100},
    }
    if stop_details is not None:
        body["stop_details"] = stop_details
    return body


def anthropic_text(obj: Any) -> dict[str, Any]:
    return {"type": "text", "text": obj if isinstance(obj, str) else json.dumps(obj)}


def anthropic_tool_use(name: str, args: dict[str, Any], tool_id: str | None = None) -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id or f"toolu_{next(_ids)}", "name": name, "input": args}


def responses_object(
    output: list[dict[str, Any]],
    *,
    model: str = "gpt-6-astra",
    status: str = "completed",
    usage: dict[str, Any] | None = None,
    incomplete_reason: str | None = None,
) -> dict[str, Any]:
    """A Responses API response body."""
    return {
        "id": f"resp_test_{next(_ids)}",
        "object": "response",
        "created_at": 1_790_000_000,
        "model": model,
        "status": status,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "incomplete_details": None if incomplete_reason is None else {"reason": incomplete_reason},
        "usage": usage
        or {
            "input_tokens": 4000,
            "input_tokens_details": {"cached_tokens": 3000},
            "output_tokens": 200,
            "output_tokens_details": {"reasoning_tokens": 120},
            "total_tokens": 4200,
        },
    }


def responses_message(text: str | None = None, *, refusal: str | None = None) -> dict[str, Any]:
    part: dict[str, Any] = (
        {"type": "refusal", "refusal": refusal} if refusal is not None else {"type": "output_text", "text": text or "", "annotations": []}
    )
    return {"type": "message", "id": f"msg_{next(_ids)}", "role": "assistant", "status": "completed", "content": [part]}


def responses_function_call(name: str, args: dict[str, Any] | str, call_id: str | None = None) -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": f"fc_{next(_ids)}",
        "call_id": call_id or f"call_{next(_ids)}",
        "name": name,
        "arguments": args if isinstance(args, str) else json.dumps(args),
        "status": "completed",
    }


__all__ = [
    "ScriptedLlmClient",
    "ScriptedReply",
    "anthropic_message",
    "anthropic_text",
    "anthropic_tool_use",
    "responses_function_call",
    "responses_message",
    "responses_object",
]
