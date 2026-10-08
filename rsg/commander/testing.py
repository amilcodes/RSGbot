"""Test doubles: a scripted Commander (fixed answers) and a policy Commander (reads the packet).

* :class:`ScriptedCommander` replays program dicts / raw texts / exceptions in order.
* :class:`PolicyCommander` reads the request's OFFERED / AVOID / last-steps lines and answers a
  one-step ``use_skill`` program for the best offered skill that has not failed recently: a
  deterministic stand-in that lets the SimBody campaign exercise the whole loop (program ->
  directive -> option -> call -> verify -> replan) without a model.
* :class:`FixedGlance` / :class:`FixedCritic` answer glances and critic reviews.
"""

from __future__ import annotations

import json
import re
from typing import Any, Sequence

from rsg.core.availability import Availability, HealthReport
from rsg.llm.base import LlmRequest, LlmResponse, StopKind, TokenUsage, ToolExecutor

USAGE = TokenUsage(input_tokens=1800, output_tokens=320, cache_read_tokens=6000)


def program(*steps: dict[str, Any], intent: str = "test program", confidence: float = 0.8, escalate: bool = False, landmarks: Sequence[str] = (), replan_if: Sequence[str] = (), strategy: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "intent": intent,
        "confidence": confidence,
        "escalate": escalate,
        "strategy_change": strategy is not None,
        "strategy": strategy,
        "landmarks": list(landmarks),
        "replan_if": list(replan_if),
        "steps": [
            {"op": s["op"], "args": s.get("args", ""), "why": s.get("why", "test"), "budget_s": s.get("budget_s", 60), "guards": list(s.get("guards", [])), "expect": list(s.get("expect", [])), "on_fail": s.get("on_fail", "replan"), "serves": s.get("serves")}
            for s in steps
        ],
    }


class _Base:
    provider = "scripted"

    def __init__(self, model: str = "scripted-commander") -> None:
        self.model = model
        self.requests: list[LlmRequest] = []

    def availability(self) -> HealthReport:
        return HealthReport(component="commander.scripted", availability=Availability.AVAILABLE, detail="test double")

    def _resp(self, text: str | None, stop: StopKind = StopKind.END) -> LlmResponse:
        return LlmResponse(provider=self.provider, model_requested=self.model, model_served=self.model, text=text, stop=stop, usage=USAGE)


class ScriptedCommander(_Base):
    """Answers in order; the last answer repeats. An answer is a dict (JSON-encoded), a str, or an exception."""

    def __init__(self, answers: Sequence[Any], model: str = "scripted-commander") -> None:
        super().__init__(model)
        self.answers = list(answers)
        self.calls = 0

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: Any = None) -> LlmResponse:
        self.requests.append(request)
        a = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        if isinstance(a, BaseException):
            raise a
        if callable(a):
            a = a(request)
        return self._resp(a if isinstance(a, str) else json.dumps(a))


def _volatile(request: LlmRequest) -> str:
    return "\n\n".join(b.render() for b in request.volatile_blocks())


class PolicyCommander(_Base):
    """A deterministic Commander over the packet text (see module docstring)."""

    def __init__(self, model: str = "policy-commander", *, prefer: Sequence[str] = (), budget_s: float = 600.0) -> None:
        super().__init__(model)
        self.prefer = tuple(prefer)
        self.budget_s = budget_s
        self.calls = 0

    def choose(self, text: str) -> list[str]:
        m = re.search(r"OFFERED now \(gated\): (.+)", text)
        offered = [s.strip() for s in m.group(1).split(",")] if m else []
        avoid = set(re.findall(r"AVOID (\S+) at", text))
        recent_fail = set()
        for line in text.splitlines():
            mm = re.search(r"use_skill skill=(\S+).* -> (FAILED|CANCELLED|UNVERIFIED)", line)
            if mm:
                recent_fail.add(mm.group(1))
        ranked = [s for s in self.prefer if s in offered] + [s for s in offered if s not in self.prefer]
        good = [s for s in ranked if s not in avoid and s not in recent_fail and not s.startswith("commander.")]
        return good or [s for s in ranked if s not in avoid] or ranked

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: Any = None) -> LlmResponse:
        self.requests.append(request)
        self.calls += 1
        text = _volatile(request)
        picks = self.choose(text)
        if not picks:
            prog = program({"op": "wait", "args": "seconds=2", "budget_s": 5, "on_fail": "skip"}, intent="nothing offered: wait")
        else:
            prog = program({"op": "use_skill", "args": f"skill={picks[0]}", "budget_s": self.budget_s, "why": "best offered"}, intent=f"run {picks[0]}")
        return self._resp(json.dumps(prog))


class FixedGlance(_Base):
    def __init__(self, verdict: str = "continue", hazard: str = "none", reason: str = "looks fine", adjust: tuple[str, float] | None = None) -> None:
        super().__init__("fixed-glance")
        self.answer = {"verdict": verdict, "reason": reason, "hazard": hazard, "adjust_param": adjust[0] if adjust else None, "adjust_value": adjust[1] if adjust else None}

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: Any = None) -> LlmResponse:
        self.requests.append(request)
        return self._resp(json.dumps(self.answer))


class FixedCritic(_Base):
    def __init__(self, verdict: str = "approve", precondition: str | None = None, reason: str = "ok") -> None:
        super().__init__("fixed-critic")
        self.answer = {"verdict": verdict, "risk": "medium", "reason": reason, "precondition": precondition}

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: Any = None) -> LlmResponse:
        self.requests.append(request)
        return self._resp(json.dumps(self.answer))


# --- Direct v2: a scripted Claude Agent SDK client (rsg.llm.claude_session.SessionActor's client_factory) ---------


class ResultMessage:  # the SDK's message class names (SessionActor classifies by name)
    def __init__(self, **kw: Any) -> None:
        self.subtype = "success"
        self.is_error = False
        self.structured_output: Any = None
        self.result: Any = None
        self.usage: dict[str, Any] = {}
        self.session_id = "fake-session"
        self.api_error_status: int | None = None
        self.model_usage: dict[str, Any] = {}
        self.duration_api_ms = 1
        self.stop_reason: str | None = None
        self.__dict__.update(kw)


class SystemMessage:
    def __init__(self, subtype: str, data: dict[str, Any] | None = None) -> None:
        self.subtype = subtype
        self.data = data or {}


class AssistantMessage:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.content: list[Any] = []


class FakeTurn:
    """A special scripted turn: ``crash`` (the pipe breaks), ``hang`` (never answers), ``api`` (an API error
    status), ``invalid`` (structured output retries exhausted), ``usage_limit``, ``compact`` (a compact boundary,
    then ``answer``)."""

    def __init__(self, kind: str, *, status: int | None = None, answer: Any = None, text: str | None = None, assistant_error: str | None = None) -> None:
        self.kind, self.status, self.answer = kind, status, answer
        self.text, self.assistant_error = text, assistant_error  # api: the result text / the assistant message's error kind


class FakeSessionScript:
    """Shared by every session a test opens. ``answer(sess, content)`` returns the next scripted answer: a dict
    (the structured output), a :class:`FakeTurn`, or a callable ``(script, sess, content) -> either``. The last
    answer repeats. ``sessions`` lists every client opened (each keeps its own ``turns``)."""

    def __init__(self, answers: Sequence[Any], *, fail_connect: int = 0, image_tokens: int = 1500) -> None:
        self.answers = list(answers)
        self.i = 0
        self.sessions: list["FakeSessionClient"] = []
        self.fail_connect = fail_connect
        self.image_tokens = image_tokens

    def factory(self, options: Any) -> "FakeSessionClient":
        return FakeSessionClient(self, options)

    def next(self, sess: "FakeSessionClient", content: list[dict[str, Any]]) -> Any:
        a = self.answers[min(self.i, len(self.answers) - 1)]
        self.i += 1
        return a(self, sess, content) if callable(a) else a

    @property
    def all_turns(self) -> list[list[dict[str, Any]]]:
        return [t for s in self.sessions for t in s.turns]


def content_text(content: list[dict[str, Any]]) -> str:
    return "\n".join(str(b.get("text", "")) for b in content if b.get("type") == "text")


def content_images(content: list[dict[str, Any]]) -> int:
    return sum(1 for b in content if b.get("type") == "image")


class FakeSessionClient:
    """The ``ClaudeSDKClient`` surface :class:`rsg.llm.claude_session.SessionActor` uses, answering from a script.
    Context usage grows with every turn (text / 4 + ``image_tokens`` per image + 600 per answer)."""

    def __init__(self, script: FakeSessionScript, options: Any) -> None:
        self.script = script
        self.options = options
        self.turns: list[list[dict[str, Any]]] = []
        self.answers: list[Any] = []
        self.tokens = 3000  # the system prompt
        self.connected = False
        self.disconnected = False
        self.interrupted = 0
        self._pending: list[dict[str, Any]] | None = None

    async def connect(self, prompt: Any = None) -> None:
        if self.script.fail_connect > 0:
            self.script.fail_connect -= 1
            raise ConnectionError("fake: the CLI did not start")
        self.connected = True
        self.script.sessions.append(self)

    async def query(self, prompt: Any, session_id: str = "default") -> None:
        async for msg in prompt:
            content = msg["message"]["content"]
            self.turns.append(content)
            self.tokens += len(content_text(content)) // 4 + self.script.image_tokens * content_images(content)
            self._pending = content

    async def receive_response(self) -> Any:
        import asyncio

        content, self._pending = self._pending, None
        if content is None:  # draining after an interrupt
            yield ResultMessage(is_error=True, subtype="error_during_execution", result="interrupted")
            return
        a = self.script.next(self, content)
        yield SystemMessage("init", {"session_id": f"fake-{len(self.script.sessions)}"})
        if isinstance(a, FakeTurn):
            if a.kind == "crash":
                raise ConnectionResetError("fake: the CLI pipe broke")
            if a.kind == "hang":
                await asyncio.sleep(3600)
            if a.kind == "api":
                if a.assistant_error:
                    yield AssistantMessage(error=a.assistant_error)
                yield ResultMessage(is_error=True, subtype="error_during_execution", api_error_status=a.status, result=a.text or f"API Error: {a.status}")
                return
            if a.kind == "usage_limit":
                yield ResultMessage(is_error=True, subtype="error_during_execution", api_error_status=429, result="Claude usage limit reached")
                return
            if a.kind == "invalid":
                yield ResultMessage(is_error=True, subtype="error_max_structured_output_retries")
                return
            if a.kind == "compact":
                yield SystemMessage("compact_boundary", {})
                a = a.answer
        self.answers.append(a)
        self.tokens += 600
        n_in = len(content_text(content)) // 4 + self.script.image_tokens * content_images(content)
        yield AssistantMessage()
        yield ResultMessage(structured_output=a, usage={"input_tokens": 4, "cache_read_input_tokens": max(0, self.tokens - n_in - 600), "cache_creation_input_tokens": n_in, "output_tokens": 600})

    async def interrupt(self) -> None:
        self.interrupted += 1

    async def get_context_usage(self) -> dict[str, Any]:
        return {"totalTokens": self.tokens, "maxTokens": 1_000_000}

    async def disconnect(self) -> None:
        self.disconnected = True


def fake_session_provider(script: FakeSessionScript, *, model: str = "claude-fable-5-1") -> Any:
    """A :class:`rsg.llm.claude_session.ClaudeSessionProvider` whose sessions are scripted (no CLI)."""
    from rsg.llm.claude_session import ClaudeSessionProvider

    p = ClaudeSessionProvider(model=model, effort="medium", cli_path=None, client_factory=script.factory)
    p.provider = "scripted"  # type: ignore[misc]
    return p


__all__ = ["AssistantMessage", "FakeSessionClient", "FakeSessionScript", "FakeTurn", "FixedCritic", "FixedGlance", "PolicyCommander", "ResultMessage", "ScriptedCommander", "SystemMessage", "USAGE", "content_images", "content_text", "fake_session_provider", "program"]
