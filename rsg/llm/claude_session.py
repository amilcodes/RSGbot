"""One persistent Claude Code conversation (Direct v2, docs/DIRECT_V2.md section 1).

:class:`ClaudeCodeClient` starts a fresh CLI process for every call: the model sees one packet and
nothing it said before. Here one ``ClaudeSDKClient`` in streaming-input mode is opened per session
and every step is one more user turn in the same conversation, so the model's own earlier answers
and frames stay in its context (prompt caching makes the old turns cache reads).

* **Options** are the stateless client's (:func:`rsg.llm.claude_code_client.isolated_option_kwargs`):
  no tools, no settings / hooks / CLAUDE.md, ``dontAsk``, verbatim prompts, no session file, an empty
  private cwd, the Max login; the answer schema as structured output on every turn.
* **One asyncio owner.** The SDK client holds an anyio task group, so it is used only from the task
  that connected it: :class:`SessionActor` runs that task and takes turns over a queue. The caller
  awaits a future (inside the planner's think pause, so the world stays frozen).
* **A turn** is one stream-json user message whose content blocks are text and base64 images, then
  ``receive_response()`` up to its ``ResultMessage``; after it the context usage is read
  (``get_context_usage().totalTokens``) so the planner can rotate chapters.
* **Failures** come back as :class:`TurnResult` errors, never raised: ``crash`` (the CLI process or its
  pipe died; the session is dead), ``timeout`` (interrupted, then the process killed; dead), ``api``
  (an API error status; the session lives), ``usage_limit`` (the plan's limit), ``invalid`` (the CLI
  gave up on schema-valid structured output; the session lives).

Test doubles replace the SDK client through ``client_factory`` (``rsg.commander.testing.FakeSessionClient``).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Mapping

from rsg.core.errors import NotConfigured

from .base import TokenUsage
from .claude_code_client import (
    _ASSISTANT_ERRORS,
    COMPONENT,
    ClaudeCodeClient,
    _import_sdk,
    _served_model,
    _validate_model,
    isolated_option_kwargs,
    make_auth_probe,
    resolve_cli,
    usage_from_dict,
)

log = logging.getLogger("rsg.llm.claude_session")

ClientFactory = Callable[[Any], Any]
"""``options -> client`` with ``connect() / query(prompt) / receive_response() / interrupt() /
get_context_usage() / disconnect()`` (the ``ClaudeSDKClient`` surface the actor uses)."""

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504, 529})


@dataclass
class TurnResult:
    ok: bool
    structured: dict[str, Any] | None = None
    text: str | None = None
    error: str | None = None  # None | crash | timeout | api | usage_limit | invalid | closed
    detail: str = ""
    api_status: int | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    latency_s: float = 0.0
    api_ms: int | None = None
    context_tokens: int | None = None
    context_max: int | None = None
    session_id: str | None = None
    model: str | None = None
    compacted: bool = False  # the CLI's own autocompact ran during this turn (compact_boundary)
    turn_no: int = 0

    @property
    def dead(self) -> bool:
        """The session cannot take another turn (the planner starts a new one from SEED)."""
        return self.error in ("crash", "timeout", "closed")


def _kind(m: Any) -> str:
    """Message class by name (the real SDK's types and the test double's share the names)."""
    return type(m).__name__


async def _one_message(msg: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    yield msg


class SessionActor:
    """Owns one SDK client in its own task; :meth:`turn` sends one user turn and awaits its result."""

    def __init__(self, options: Any, client_factory: ClientFactory, *, model: str = "", interrupt_grace_s: float = 5.0, context_timeout_s: float = 10.0, connect_timeout_s: float = 60.0, name: str = "session") -> None:
        self.options = options
        self.factory = client_factory
        self.model = model
        self.interrupt_grace_s = interrupt_grace_s
        self.context_timeout_s = context_timeout_s
        self.connect_timeout_s = connect_timeout_s
        self.name = name
        self.turns = 0
        self.alive = False
        self.connect_s: float | None = None
        self.session_id: str | None = None
        self.last_rate_limit: dict[str, Any] | None = None
        self._queue: asyncio.Queue[tuple[list[dict[str, Any]], float, asyncio.Future[TurnResult]] | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self.stderr: collections.deque[str] = collections.deque(maxlen=20)

    # -- lifecycle ------------------------------------------------------------------------------------------
    async def start(self) -> None:
        """Connect (in the actor's own task). Raises the connect error, the session then is not alive."""
        loop = asyncio.get_running_loop()
        self._ready = loop.create_future()
        t0 = time.perf_counter()
        self._task = loop.create_task(self._run(), name=f"claude_session.{self.name}")
        try:
            await asyncio.wait_for(asyncio.shield(self._ready), timeout=self.connect_timeout_s)
        except BaseException:
            await self.close()
            raise
        self.connect_s = time.perf_counter() - t0

    async def close(self) -> None:
        """End the session (the actor disconnects, which ends the CLI process). Idempotent."""
        self.alive = False
        t = self._task
        if t is None:
            return
        if not t.done():
            self._queue.put_nowait(None)
            try:
                await asyncio.wait_for(asyncio.shield(t), timeout=self.interrupt_grace_s + 5.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - a stuck actor is cancelled
                t.cancel()
                with contextlib.suppress(BaseException):
                    await t
        self._task = None

    async def turn(self, content: list[dict[str, Any]], timeout_s: float) -> TurnResult:
        """One user turn (text and image content blocks). Never raises for model / transport problems."""
        if not self.alive or self._task is None or self._task.done():
            return TurnResult(False, error="closed", detail="the session is not running")
        fut: asyncio.Future[TurnResult] = asyncio.get_running_loop().create_future()
        self._queue.put_nowait((content, float(timeout_s), fut))
        try:
            # the actor enforces the timeout itself; this outer bound only catches a wedged actor
            return await asyncio.wait_for(asyncio.shield(fut), timeout=timeout_s + self.interrupt_grace_s + self.context_timeout_s + 10.0)
        except asyncio.TimeoutError:
            self.alive = False
            if self._task is not None:
                self._task.cancel()
            return TurnResult(False, error="timeout", detail=f"the session actor did not answer within {timeout_s:g} s (+ grace); killed")

    # -- the actor task -------------------------------------------------------------------------------------
    async def _run(self) -> None:
        assert self._ready is not None
        client = None
        try:
            try:
                client = self.factory(self.options)
                await client.connect()
            except BaseException as exc:  # noqa: BLE001 - reported to start()
                if not self._ready.done():
                    self._ready.set_exception(exc if isinstance(exc, Exception) else RuntimeError(repr(exc)))
                return
            self.alive = True
            self._ready.set_result(None)
            while True:
                req = await self._queue.get()
                if req is None:
                    break
                content, timeout_s, fut = req
                res = await self._one(client, content, timeout_s)
                if not fut.done():
                    fut.set_result(res)
                if res.dead:
                    break
        finally:
            self.alive = False
            while not self._queue.empty():  # turns queued behind a dead session
                with contextlib.suppress(Exception):
                    req = self._queue.get_nowait()
                    if req is not None and not req[2].done():
                        req[2].set_result(TurnResult(False, error="closed", detail="the session ended"))
            if client is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(client.disconnect(), timeout=10.0)

    async def _drain(self, client: Any) -> Any:
        result = None
        async for m in client.receive_response():
            if _kind(m) == "ResultMessage":
                result = m
        return result

    async def _one(self, client: Any, content: list[dict[str, Any]], timeout_s: float) -> TurnResult:
        self.turns += 1
        n = self.turns
        t0 = time.perf_counter()
        msg = {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}
        result: Any = None
        compacted = False
        assistant_error: str | None = None
        rate_status: str | None = None
        try:
            async with asyncio.timeout(timeout_s):
                await client.query(_one_message(msg))
                async for m in client.receive_response():
                    k = _kind(m)
                    if k == "ResultMessage":
                        result = m
                    elif k == "SystemMessage":
                        sub = getattr(m, "subtype", None)
                        if sub == "compact_boundary":
                            compacted = True
                        elif sub == "init":
                            data = getattr(m, "data", None)
                            if isinstance(data, Mapping) and isinstance(data.get("session_id"), str):
                                self.session_id = data["session_id"]
                    elif k == "AssistantMessage":
                        err = getattr(m, "error", None)
                        if err:
                            assistant_error = str(err)
                    elif k == "RateLimitEvent":
                        info = getattr(m, "rate_limit_info", None)
                        rate_status = getattr(info, "status", None)
                        self.last_rate_limit = {"status": rate_status, "resets_at": getattr(info, "resets_at", None)}
        except TimeoutError:
            # interrupt, give the CLI a few seconds to end the turn, then the session is dropped (the
            # actor disconnects, which kills the process); the planner reseeds a new one
            with contextlib.suppress(BaseException):
                async with asyncio.timeout(self.interrupt_grace_s):
                    await client.interrupt()
                    await self._drain(client)
            return TurnResult(False, error="timeout", detail=f"no answer within {timeout_s:g} s; interrupted and dropped", latency_s=time.perf_counter() - t0, turn_no=n, model=self.model)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - CLIConnectionError, ProcessError, a broken pipe ...
            tail = " | ".join(s.strip() for s in list(self.stderr)[-3:] if s.strip())
            return TurnResult(False, error="crash", detail=f"{type(exc).__name__}: {exc}"[:300] + (f" | {tail}"[:200] if tail else ""), latency_s=time.perf_counter() - t0, turn_no=n, model=self.model)
        lat = time.perf_counter() - t0
        if result is None:
            return TurnResult(False, error="crash", detail="the CLI ended the turn without a result", latency_s=lat, turn_no=n, model=self.model)
        usage = usage_from_dict(getattr(result, "usage", None))
        served = _served_model(result, self.model)
        sid = getattr(result, "session_id", None) or self.session_id
        api_ms = getattr(result, "duration_api_ms", None)
        ctx_tokens, ctx_max = await self._context(client)
        base = dict(usage=usage, latency_s=lat, api_ms=api_ms if isinstance(api_ms, int) else None, context_tokens=ctx_tokens, context_max=ctx_max, session_id=sid, model=served, compacted=compacted, turn_no=n)
        if getattr(result, "is_error", False):
            sub = getattr(result, "subtype", None)
            if sub == "error_max_structured_output_retries":
                return TurnResult(False, error="invalid", detail="the model did not produce schema-valid structured output", **base)
            status = getattr(result, "api_error_status", None)
            if status is None and assistant_error in _ASSISTANT_ERRORS:
                # the CLI names the error kind on the assistant message only (as the stateless client reads it):
                # without the status an auth / billing / bad-request error looked transient and cost restarts
                status = _ASSISTANT_ERRORS[assistant_error][0]
            text = str(getattr(result, "result", None) or "; ".join(str(e) for e in (getattr(result, "errors", None) or [])) or sub or "error")[:300]
            low = text.lower()
            if rate_status == "rejected" or (status in (None, 429) and ("usage limit" in low or "limit reached" in low)):
                # the plan limit, whether or not the CLI reported a status: never retried, never a restart
                return TurnResult(False, error="usage_limit", detail=text, api_status=429, **base)
            return TurnResult(False, error="api", detail=text, api_status=int(status) if isinstance(status, int) else None, **base)
        if getattr(result, "stop_reason", None) == "refusal":
            return TurnResult(False, error="api", detail="refusal", **base)
        structured = getattr(result, "structured_output", None)
        if isinstance(structured, dict):
            return TurnResult(True, structured=structured, **base)
        text = getattr(result, "result", None)
        return TurnResult(True, text=str(text) if text is not None else None, **base)

    async def _context(self, client: Any) -> tuple[int | None, int | None]:
        try:
            async with asyncio.timeout(self.context_timeout_s):
                u = await client.get_context_usage()
        except Exception:  # noqa: BLE001 - context usage is advice for rotation; never fail a turn on it
            return None, None
        if not isinstance(u, Mapping):
            return None, None
        tot, mx = u.get("totalTokens"), u.get("maxTokens")
        return (int(tot) if isinstance(tot, (int, float)) else None, int(mx) if isinstance(mx, (int, float)) else None)


class ClaudeSessionProvider:
    """Opens :class:`SessionActor` sessions with the isolated options on the Claude Code login."""

    provider = "claude_code"

    def __init__(self, *, model: str, effort: str = "medium", cli_path: str | None, sdk: Any | None = None, client_factory: ClientFactory | None = None, workdir: str | Path | None = None, max_turns: int = 4, force_subscription: bool = True) -> None:
        self.model = model
        self.effort = effort
        self.cli_path = cli_path
        self._sdk = sdk
        self.client_factory = client_factory
        self.workdir = str(workdir) if workdir is not None else tempfile.mkdtemp(prefix="rsg-claude-session-")
        self.max_turns = max_turns
        self.force_subscription = force_subscription
        self.opened = 0

    @classmethod
    def from_settings(cls, settings: Any, ruleset: Any, *, model: str, effort: str = "medium", auth_probe: Any = None, which: Callable[[str], str | None] = shutil.which) -> "ClaudeSessionProvider":
        """NotConfigured without the SDK, the CLI or a logged-in ``claude auth status`` (as the stateless client)."""
        from rsg.core.ruleset import Channel

        model = _validate_model(model)
        if ruleset is not None:
            ruleset.require(Channel.LLM_API)
        sdk = _import_sdk()
        m = getattr(settings, "models", None)
        cli = resolve_cli(getattr(m, "claude_code_cli_path", None), which=which, sdk=sdk)
        if cli is None:
            raise NotConfigured(COMPONENT, "install Claude Code or set models.claude_code_cli_path (no `claude` CLI found)", config_key="models.claude_code_cli_path")
        status = (auth_probe or make_auth_probe(force_subscription=True))(cli, 20.0)
        if not status.logged_in:
            raise NotConfigured(COMPONENT, f"run `claude auth login` ({status.detail})")
        return cls(model=model, effort=effort, cli_path=cli, sdk=sdk)

    def options(self, system: str, schema: Mapping[str, Any], stderr: Callable[[str], None] | None = None) -> Any:
        sdk = self._sdk if self._sdk is not None else _import_sdk()
        self._sdk = sdk
        return sdk.ClaudeAgentOptions(
            **isolated_option_kwargs(
                system_prompt=system + ClaudeCodeClient.STRUCTURED_OUTPUT_NOTE,
                model=self.model,
                effort=self.effort,
                output_schema=schema,
                cwd=self.workdir,
                cli_path=self.cli_path,
                force_subscription=self.force_subscription,
                stderr=stderr,
            ),
            allowed_tools=[],
            mcp_servers={},
            strict_mcp_config=True,
            max_turns=self.max_turns,
        )

    async def open(self, system: str, schema: Mapping[str, Any], *, name: str = "session") -> SessionActor:
        """A connected session (raises the connect error)."""
        factory = self.client_factory
        if factory is None:
            sdk = self._sdk if self._sdk is not None else _import_sdk()
            factory = sdk.ClaudeSDKClient
        actor = SessionActor(None, factory, model=self.model, name=name)
        actor.options = self.options(system, schema, stderr=actor.stderr.append)
        await actor.start()
        self.opened += 1
        return actor


__all__ = ["RETRYABLE_STATUS", "ClaudeSessionProvider", "ClientFactory", "SessionActor", "TurnResult"]
