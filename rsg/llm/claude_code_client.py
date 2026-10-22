"""Claude Code strategist client: Claude through the user's Claude Code login (subscription).

Runs each strategist call as one **stateless** Claude Code headless session through the official
Claude Agent SDK for Python (``claude-agent-sdk``), which drives the installed ``claude`` CLI.
The CLI authenticates with whatever ``claude auth login`` stored (a claude.ai Pro/Max login), so
no Anthropic API key is needed and calls draw on the plan's usage limits, not on API billing.

One call:

* a fresh CLI process (``query()``), no session carried over and none written to disk
  (``--no-session-persistence``); nothing from the project or the user's setup is loaded:
  ``setting_sources=[]`` (no settings, hooks or CLAUDE.md), ``--strict-mcp-config`` (only our
  server), ``--disable-slash-commands`` (no skills), auto-memory off, and the working directory
  is an empty private temp directory;
* no built-in tools (``tools=[]``: no Read/Write/Bash/Web*). The only tools are the request's
  calculator tools, served in-process as an SDK MCP server (``mcp__rsg__<name>``) and executed
  through the strategist's :data:`~rsg.llm.base.ToolExecutor`; ``permission_mode="dontAsk"``
  denies anything not on that allow-list;
* the PROTOCOL block as the system prompt, the context blocks as the prompt (delivered verbatim:
  no ``@path`` expansion of game text), the Directive schema as structured output
  (``--json-schema``; the CLI asks the model for a schema-checked ``StructuredOutput`` answer),
  ``models.claude_code_model`` (default ``claude-opus-5-5``; ``claude-fable-5-1`` and
  ``claude-sonnet-5-5`` also supported) with adaptive thinking at ``models.claude_code_effort``.

Answers are never invented. The structured output is passed on unchanged; when the CLI returns
only free text, the one repair applied is lossless (a surrounding code fence is removed, or the
single JSON object is cut out of surrounding prose); anything else is returned as-is and the
strategist's strict parser rejects it. Refusals, truncation and an exhausted tool budget are
reported as such (:class:`~rsg.llm.base.StopKind`).

Usage: each model round's tokens are reported through ``on_round`` as it arrives, then reconciled
against the CLI's final totals. Subscription calls have no per-token charge, so cost is $0 (see
:data:`rsg.llm.pricing.SUBSCRIPTION_PRICE`); the CLI's API-equivalent estimate, durations,
turns and the plan's rate-limit status are kept per call in :attr:`ClaudeCodeClient.call_log`
and logged on ``rsg.llm.claude_code``.

Fails closed with ``NotConfigured`` when the SDK is not installed, no ``claude`` CLI is found,
or ``claude auth status`` does not report ``loggedIn: true``.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import Availability, HealthReport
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
    ToolSpec,
    report_round,
)

COMPONENT = "strategist.claude_code"
PROVIDER = "claude_code"
ENABLE_HINT = (
    "install Claude Code (`claude` on PATH or models.claude_code_cli_path), run `claude auth login`, "
    "pip install claude-agent-sdk; models.strategist_provider: claude_code"
)
DEFAULT_MODEL = "claude-opus-5-5"
SUPPORTED_MODELS: tuple[str, ...] = ("claude-opus-5-5", "claude-fable-5-1", "claude-sonnet-5-5", "claude-haiku-4-5")
NO_EFFORT_MODELS: tuple[str, ...] = ("claude-haiku-",)
"""Model id prefixes without effort / adaptive thinking (Haiku 4.5): the options omit both."""
SERVER_NAME = "rsg"
TOOL_PREFIX = f"mcp__{SERVER_NAME}__"
SUBSCRIPTION_AUTH_METHODS = frozenset({"claude.ai"})

Effort = Literal["low", "medium", "high", "xhigh", "max"]

logger = logging.getLogger("rsg.llm.claude_code")


# -- configuration ----------------------------------------------------------------------------------
class ClaudeCodeClientConfig(BaseModel):
    """Per-deployment knobs. ``from_settings`` fills model, effort, CLI path, timeout and retries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = DEFAULT_MODEL
    effort: Effort = "high"
    cli_path: str | None = None  # None: `claude` on PATH, else the SDK's bundled CLI
    request_timeout_s: float = Field(90.0, gt=0, le=600)  # per attempt; the scheduler's call budget wraps the whole call
    max_retries: int = Field(1, ge=0, le=5)  # only for retryable failures before any round was billed
    retry_backoff_s: float = Field(1.0, ge=0, le=30)
    extra_turns: int = Field(2, ge=1, le=8)  # CLI turns beyond the tool rounds (the structured-output turn + margin)
    force_subscription: bool = True  # blank ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN for the CLI so it uses the login
    auth_timeout_s: float = Field(20.0, gt=0, le=120)
    call_log_size: int = Field(256, ge=1, le=10_000)


class AuthStatus(BaseModel):
    """What ``claude auth status`` reported (the account e-mail is deliberately not kept)."""

    model_config = ConfigDict(frozen=True)

    logged_in: bool
    auth_method: str | None = None
    subscription_type: str | None = None
    api_provider: str | None = None
    detail: str = ""

    @property
    def is_subscription(self) -> bool:
        return self.auth_method in SUBSCRIPTION_AUTH_METHODS


class CallLogEntry(BaseModel):
    """One strategist call through Claude Code (kept in :attr:`ClaudeCodeClient.call_log`)."""

    model_config = ConfigDict(frozen=True)

    provider: str = PROVIDER
    model_requested: str
    model_served: str | None = None
    outcome: str  # a StopKind value, "timeout", "error" or "cancelled"
    detail: str | None = None
    attempts: int = 1
    wall_s: float  # measured here, including CLI start-up
    duration_ms: int | None = None  # as reported by the CLI
    duration_api_ms: int | None = None
    num_turns: int | None = None
    rounds: int = 0
    tool_calls: int = 0
    usage: TokenUsage = Field(default_factory=TokenUsage)
    cost_usd: float = 0.0  # subscription: no per-token charge
    api_equivalent_usd: float | None = None  # the CLI's list-price estimate (not billed on a subscription)
    api_key_source: str | None = None  # "none" when the claude.ai login served the call
    rate_limit: dict[str, Any] | None = None
    images: int = 0  # images sent in the user turn (vision calls)
    image_bytes: int = 0  # their decoded size


# -- environment probes -----------------------------------------------------------------------------
def _import_sdk() -> Any:
    try:
        import claude_agent_sdk  # noqa: PLC0415 - optional dependency, imported lazily
    except ImportError as exc:  # pragma: no cover - exercised only without the package
        raise NotConfigured(COMPONENT, "pip install claude-agent-sdk (into the project venv)") from exc
    return claude_agent_sdk


def _bundled_cli(sdk: Any | None) -> str | None:
    if sdk is None:
        return None
    root = Path(getattr(sdk, "__file__", "") or "").parent
    p = root / "_bundled" / "claude"
    return str(p) if p.is_file() and os.access(p, os.X_OK) else None


def resolve_cli(cli_path: str | Path | None, *, which: Callable[[str], str | None] = shutil.which, sdk: Any | None = None) -> str | None:
    """The ``claude`` executable to use: the configured path, else ``claude`` on PATH, else the SDK's bundled CLI."""
    if cli_path:
        p = Path(cli_path).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    found = which("claude")
    if found:
        return found
    return _bundled_cli(sdk)


def cli_env(force_subscription: bool) -> dict[str, str]:
    """Environment overrides for the CLI subprocess (merged over the parent environment by the SDK)."""
    env = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    if force_subscription:
        env.update({"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""})
    return env


def isolated_option_kwargs(*, system_prompt: str, model: str, effort: str, output_schema: Mapping[str, Any], cwd: str, cli_path: str | None, force_subscription: bool = True, stderr: Callable[[str], None] | None = None) -> dict[str, Any]:
    """The ``ClaudeAgentOptions`` keywords every rsg Claude Code session shares (the stateless
    :class:`ClaudeCodeClient` call and the persistent Direct v2 session, :mod:`rsg.llm.claude_session`):
    no built-in tools, no settings / hooks / CLAUDE.md, nothing prompted, the model with adaptive
    thinking at ``effort`` (none for Haiku), the answer schema as structured output, an empty private
    working directory, the subscription login, verbatim prompts, no session file, no slash commands."""
    reasoning: dict[str, Any] = {"effort": effort, "thinking": {"type": "adaptive"}}
    if model.startswith(NO_EFFORT_MODELS):
        # Haiku 4.5 has no effort and no adaptive thinking (rsg.commander glances). Left unset, the
        # CLI still let it think: ~600 output tokens and 6-9 s for a 40-token verdict (eval
        # 2026-10-07), so thinking is switched off explicitly.
        reasoning = {"thinking": {"type": "disabled"}}
    return dict(
        system_prompt=system_prompt,
        tools=[],  # no built-in tools at all
        setting_sources=[],  # no user/project/local settings, hooks or CLAUDE.md
        permission_mode="dontAsk",  # anything not allow-listed is denied, never prompted
        model=model,
        **reasoning,
        output_format={"type": "json_schema", "schema": output_schema},
        cwd=cwd,
        env=cli_env(force_subscription),
        verbatim_prompts=True,  # game text in the prompt is never expanded as @paths or /commands
        extra_args={"no-session-persistence": None, "disable-slash-commands": None},
        cli_path=cli_path,
        stderr=stderr,
    )


AuthProbe = Callable[[str, float], AuthStatus]
"""``(cli_path, timeout_s) -> AuthStatus``; injected in tests."""


AUTH_PROBE_TRIES = 3
AUTH_PROBE_RETRY_S = 5.0
"""A probe that times out or cannot run is tried again (a clean "loggedIn": false is final): live 2026-10-22 the cloud
machine's claude is a bridge over an ssh tunnel, the tunnel reconnected as an attempt started, the one 20 s probe timed
out, and the whole attempt ran with no model and ended stuck."""


def make_auth_probe(*, force_subscription: bool = True, runner: Callable[..., Any] = subprocess.run,
                    sleep: Callable[[float], Any] = time.sleep) -> AuthProbe:
    """A probe that runs ``<cli> auth status`` (no model call) and parses its JSON."""

    def probe(cli: str, timeout_s: float) -> AuthStatus:
        env = {**os.environ, **cli_env(force_subscription)}
        env.pop("CLAUDECODE", None)
        failed = ""
        for k in range(AUTH_PROBE_TRIES):
            if k:
                sleep(AUTH_PROBE_RETRY_S)
            try:
                proc = runner([cli, "auth", "status"], capture_output=True, text=True, timeout=timeout_s, env=env, check=False)
            except (OSError, subprocess.SubprocessError) as exc:
                failed = f"`claude auth status` failed: {type(exc).__name__}: {exc}"
                continue
            return parse_auth_status(getattr(proc, "stdout", "") or "", getattr(proc, "returncode", 0))
        return AuthStatus(logged_in=False, detail=f"{failed} ({AUTH_PROBE_TRIES} tries)"[:300])

    return probe


def parse_auth_status(stdout: str, returncode: int = 0) -> AuthStatus:
    """Parse ``claude auth status`` output; anything but a JSON object with ``loggedIn: true`` is not logged in."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return AuthStatus(logged_in=False, detail=f"`claude auth status` printed no JSON (exit {returncode})")
    if not isinstance(data, dict):
        return AuthStatus(logged_in=False, detail="`claude auth status` printed unexpected JSON")
    logged_in = data.get("loggedIn") is True

    def s(key: str) -> str | None:
        v = data.get(key)
        return v if isinstance(v, str) else None

    return AuthStatus(
        logged_in=logged_in,
        auth_method=s("authMethod"),
        subscription_type=s("subscriptionType"),
        api_provider=s("apiProvider"),
        detail="" if logged_in else "`claude auth status` reports loggedIn=false",
    )


def _validate_model(model: str) -> str:
    if model in SUPPORTED_MODELS:
        return model
    if model.startswith("claude-"):
        logger.warning("claude_code model %s is not one of %s; passing it to the CLI unchanged", model, SUPPORTED_MODELS)
        return model
    raise NotConfigured(
        COMPONENT,
        f"models.claude_code_model must be a Claude model id ({', '.join(SUPPORTED_MODELS)}), got {model!r}",
        config_key="models.claude_code_model",
    )


def claude_code_availability(
    settings: Settings,
    *,
    auth_probe: AuthProbe | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> HealthReport:
    """Configuration-level health without starting a model call (``rsg doctor``)."""
    m = settings.models
    try:
        _validate_model(m.claude_code_model)
        sdk = _import_sdk()
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    cli = resolve_cli(m.claude_code_cli_path, which=which, sdk=sdk)
    if cli is None:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail="no `claude` CLI found", enable_hint=ENABLE_HINT)
    status = (auth_probe or make_auth_probe())(cli, 20.0)
    if not status.logged_in:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=f"{status.detail}; run `claude auth login`", enable_hint=ENABLE_HINT)
    return HealthReport(component=COMPONENT, availability=Availability.AVAILABLE, detail=_auth_detail(status, cli, m.claude_code_model, m.claude_code_effort), enable_hint=ENABLE_HINT)


def _auth_detail(status: AuthStatus, cli: str, model: str, effort: str) -> str:
    plan = f"{status.auth_method or '?'} login" + (f" ({status.subscription_type})" if status.subscription_type else "")
    note = "subscription: no per-token charge, plan limits apply" if status.is_subscription else "not a claude.ai login: calls may bill the API"
    return f"{plan} via {cli}; model {model} (effort {effort}); {note}"


# -- usage helpers ----------------------------------------------------------------------------------
def usage_from_dict(u: Mapping[str, Any] | None) -> TokenUsage:
    """Messages-API-shaped usage dict (as the CLI streams it) -> TokenUsage."""
    if not u:
        return TokenUsage()

    def n(key: str, src: Mapping[str, Any] = u) -> int:
        v = src.get(key)
        return int(v) if isinstance(v, (int, float)) and v > 0 else 0

    writes = n("cache_creation_input_tokens")
    breakdown = u.get("cache_creation")
    w1h = n("ephemeral_1h_input_tokens", breakdown) if isinstance(breakdown, Mapping) else 0
    return TokenUsage(
        input_tokens=n("input_tokens"),
        output_tokens=n("output_tokens"),
        cache_read_tokens=n("cache_read_input_tokens"),
        cache_write_tokens=writes,
        cache_write_1h_tokens=min(writes, w1h),
    )


def usage_delta(total: TokenUsage, reported: TokenUsage) -> TokenUsage:
    """What ``total`` has beyond ``reported`` (component-wise, never negative)."""
    writes = max(0, total.cache_write_tokens - reported.cache_write_tokens)
    return TokenUsage(
        input_tokens=max(0, total.input_tokens - reported.input_tokens),
        output_tokens=max(0, total.output_tokens - reported.output_tokens),
        cache_read_tokens=max(0, total.cache_read_tokens - reported.cache_read_tokens),
        cache_write_tokens=writes,
        cache_write_1h_tokens=min(writes, max(0, total.cache_write_1h_tokens - reported.cache_write_1h_tokens)),
    )


def _is_zero(u: TokenUsage) -> bool:
    return not (u.input_tokens or u.output_tokens or u.cache_read_tokens or u.cache_write_tokens)


# -- answer repair (lossless only) ------------------------------------------------------------------
_FENCE = re.compile(r"^\s*```[A-Za-z0-9_-]*[ \t]*\n(?P<body>.*?)\n?```\s*$", re.DOTALL)


def repair_answer_text(text: str | None) -> tuple[str | None, str | None]:
    """Return ``(text, note)``. Valid JSON passes unchanged. The only repairs are lossless:
    removing one surrounding code fence, or cutting out the single JSON object that free text
    surrounds. Anything else comes back unchanged (``note`` says so) for the strict parser to reject."""
    if text is None or not text.strip():
        return None, "no answer text"
    try:
        json.loads(text)
        return text, None
    except json.JSONDecodeError:
        pass
    m = _FENCE.match(text)
    if m:
        body = m.group("body")
        try:
            json.loads(body)
            return body, "repaired: removed a surrounding code fence"
        except json.JSONDecodeError:
            pass
    start = text.find("{")
    if start >= 0:
        try:
            _obj, end = json.JSONDecoder().raw_decode(text, start)
        except json.JSONDecodeError:
            end = -1
        if end > 0 and "{" not in text[:start] and "}" not in text[:start] and "{" not in text[end:] and "}" not in text[end:]:
            return text[start:end], "repaired: extracted the only JSON object from surrounding text"
    return text, "unrepairable: answer is not a single JSON object"


# -- the per-call state -----------------------------------------------------------------------------
class _CallState:
    """Round accounting, tool calls and diagnostics of one attempt."""

    def __init__(self, provider: str, model: str, on_round: RoundCallback | None) -> None:
        self.provider = provider
        self.model_served = model
        self.on_round = on_round
        self.rounds = 0
        self.reported = TokenUsage()
        self.calls: list[ToolCall] = []
        self.tools_run = 0
        self._pending_id: str | None = None
        self._pending: TokenUsage | None = None
        self.api_key_source: str | None = None
        self.rate_limit: dict[str, Any] | None = None
        self.assistant_error: str | None = None
        self.stderr: collections.deque[str] = collections.deque(maxlen=20)
        self.images = 0
        self.image_bytes = 0

    @property
    def billed(self) -> bool:
        return self.rounds > 0 or self._pending is not None or self.tools_run > 0

    def observe_assistant(self, message_id: str | None, model: str | None, usage: Mapping[str, Any] | None) -> None:
        """The CLI streams one assistant message per content block, each repeating the response's usage."""
        if model:
            self.model_served = model
        mid = message_id or f"anon-{self.rounds + 1}"
        if self._pending_id is not None and mid != self._pending_id:
            self.flush()
        self._pending_id = mid
        u = usage_from_dict(usage)
        if self._pending is None or u.total_input + u.output_tokens >= self._pending.total_input + self._pending.output_tokens:
            self._pending = u

    def flush(self) -> None:
        """Report the round in flight (called when its tools run, its results arrive, the call ends or is cancelled)."""
        if self._pending is None:
            return
        u, self._pending, self._pending_id = self._pending, None, None
        self.rounds += 1
        self.reported = self.reported + u
        report_round(self.on_round, RoundUsage(provider=self.provider, model_served=self.model_served, round=self.rounds, usage=u))

    def reconcile(self, total: TokenUsage) -> TokenUsage:
        """Report what the CLI's final totals add over the streamed rounds; return the call's usage."""
        self.flush()
        extra = usage_delta(total, self.reported)
        if not _is_zero(extra):
            self.reported = self.reported + extra
            report_round(self.on_round, RoundUsage(provider=self.provider, model_served=self.model_served, round=max(1, self.rounds), usage=extra))
        return self.reported


QueryFn = Callable[..., AsyncIterator[Any]]
ServerFactory = Callable[[str, list[Any]], Any]


# -- the client -------------------------------------------------------------------------------------
class ClaudeCodeClient:
    """Claude as the strategist model through the Claude Code CLI and the user's subscription login.

    Transport failures raise :class:`LlmError` (:class:`LlmTimeout` on the per-attempt timeout);
    the strategist then reports UNAVAILABLE / TIMEOUT and never a fabricated directive.
    """

    provider = PROVIDER

    def __init__(
        self,
        config: ClaudeCodeClientConfig | None = None,
        *,
        cli_path: str,
        auth: AuthStatus,
        sdk: Any | None = None,
        query_fn: QueryFn | None = None,
        server_factory: ServerFactory | None = None,
        workdir: str | Path | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.config = config or ClaudeCodeClientConfig()
        self.model = self.config.model
        self.cli_path = cli_path
        self.auth = auth
        self._sdk = sdk if sdk is not None else _import_sdk()
        self._query = query_fn if query_fn is not None else self._sdk.query
        self._server_factory = server_factory or self._default_server
        self._workdir = str(workdir) if workdir is not None else tempfile.mkdtemp(prefix="rsg-claude-code-")
        self._sleep = sleep
        self.call_log: collections.deque[CallLogEntry] = collections.deque(maxlen=self.config.call_log_size)
        self.last_rate_limit: dict[str, Any] | None = None

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        ruleset: Ruleset,
        *,
        config: ClaudeCodeClientConfig | None = None,
        sdk: Any | None = None,
        query_fn: QueryFn | None = None,
        server_factory: ServerFactory | None = None,
        auth_probe: AuthProbe | None = None,
        which: Callable[[str], str | None] = shutil.which,
        workdir: str | Path | None = None,
    ) -> "ClaudeCodeClient":
        """Build from ``Settings.models``. NotConfigured without the SDK, the CLI or a logged-in
        ``claude auth status``; PrivilegedChannelForbidden when the role holds no ``LLM_API`` grant."""
        m = settings.models
        model = _validate_model(settings.require("models.claude_code_model", component=COMPONENT, what="set models.claude_code_model (default claude-opus-5-5)"))
        ruleset.require(Channel.LLM_API)
        cfg = (config or ClaudeCodeClientConfig()).model_copy(
            update={
                "model": model,
                "effort": m.claude_code_effort,
                "cli_path": str(m.claude_code_cli_path) if m.claude_code_cli_path is not None else None,
                "request_timeout_s": m.claude_code_timeout_s,
                "max_retries": m.claude_code_max_retries,
            }
        )
        sdk = sdk if sdk is not None else _import_sdk()
        cli = resolve_cli(cfg.cli_path, which=which, sdk=sdk)
        if cli is None:
            where = f"models.claude_code_cli_path={cfg.cli_path} is not an executable file" if cfg.cli_path else "no `claude` on PATH and no CLI bundled with claude-agent-sdk"
            raise NotConfigured(COMPONENT, f"install Claude Code or set models.claude_code_cli_path ({where})", config_key="models.claude_code_cli_path")
        probe = auth_probe or make_auth_probe(force_subscription=cfg.force_subscription)
        status = probe(cli, cfg.auth_timeout_s)
        if not status.logged_in:
            raise NotConfigured(COMPONENT, f"run `claude auth login` ({status.detail})")
        if not status.is_subscription:
            logger.warning("claude_code: %s is logged in with %r, not a claude.ai subscription login", cli, status.auth_method)
        return cls(cfg, cli_path=cli, auth=status, sdk=sdk, query_fn=query_fn, server_factory=server_factory, workdir=workdir)

    # -- request building ------------------------------------------------------------------------
    def _default_server(self, name: str, tools: list[Any]) -> Any:
        return self._sdk.create_sdk_mcp_server(name=name, version="1.0.0", tools=tools)

    @staticmethod
    def tool_schema(spec: ToolSpec) -> dict[str, Any]:
        """The tool's JSON schema in the shape the SDK passes through unchanged (object with properties)."""
        schema = dict(spec.input_schema)
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        return schema

    def max_turns(self, request: LlmRequest) -> int:
        return request.max_tool_rounds + 1 + self.config.extra_turns

    def _sdk_tools(self, request: LlmRequest, execute_tool: ToolExecutor, state: _CallState) -> list[Any]:
        tools = []
        for spec in request.tools:
            tools.append(self._sdk.tool(spec.name, spec.description, self.tool_schema(spec))(self._handler(spec.name, request, execute_tool, state)))
        return tools

    def _handler(self, name: str, request: LlmRequest, execute_tool: ToolExecutor, state: _CallState) -> Callable[[dict[str, Any]], Any]:
        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            state.flush()  # the round that asked for this tool has been billed
            call = ToolCall(id=f"{SERVER_NAME}_{len(state.calls) + 1}", name=name, arguments=dict(args) if isinstance(args, Mapping) else {})
            if len(state.calls) >= request.max_tool_calls:
                return _tool_text("tool-call budget for this strategist call is spent; answer now", True)
            if state.rounds > request.max_tool_rounds:
                return _tool_text("tool rounds for this strategist call are spent; answer now", True)
            state.calls.append(call)
            state.tools_run += 1
            try:
                result = await execute_tool(call)
            except Exception as exc:  # the executor must not raise; never let it break the call
                result = ToolResult(call_id=call.id, content=f"tool failed: {type(exc).__name__}: {exc}"[:500], is_error=True)
            return _tool_text(result.content, result.is_error)

        return handler

    STRUCTURED_OUTPUT_NOTE = (
        "\n\nAnswer channel: when the answer is ready, call the StructuredOutput tool once with it. "
        "Do not write the answer (or any JSON) as text first."
    )
    """Appended to every system prompt (byte-stable, so the prefix cache holds). Without it Sonnet
    5.5 wrote the JSON as text and then again through the tool in about 1 call in 4 (a second
    model round: about 2x tokens and +3-5 s; the Commander eval of 2026-10-07)."""

    def build_options(self, request: LlmRequest, execute_tool: ToolExecutor, state: _CallState) -> Any:
        """``ClaudeAgentOptions`` for one stateless call."""
        tools = self._sdk_tools(request, execute_tool, state)
        servers = {SERVER_NAME: self._server_factory(SERVER_NAME, tools)} if tools else {}
        return self._sdk.ClaudeAgentOptions(
            **isolated_option_kwargs(
                system_prompt=request.system + self.STRUCTURED_OUTPUT_NOTE,
                model=self.config.model,
                effort=self.config.effort,
                output_schema=request.output_schema,
                cwd=self._workdir,
                cli_path=self.cli_path,
                force_subscription=self.config.force_subscription,
                stderr=state.stderr.append,
            ),
            allowed_tools=[TOOL_PREFIX + t.name for t in request.tools],
            mcp_servers=servers,
            strict_mcp_config=True,
            max_turns=self.max_turns(request),
        )

    # -- the call --------------------------------------------------------------------------------
    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse:
        if not request.blocks:
            raise ValueError("a strategist request needs at least one context block")
        t0 = time.perf_counter()
        attempt = 0
        while True:
            attempt += 1
            state = _CallState(self.provider, self.config.model, on_round)
            state.images = len(request.images)
            state.image_bytes = sum(img.approx_bytes for img in request.images)
            try:
                async with asyncio.timeout(self.config.request_timeout_s):
                    resp, result = await self._attempt(request, execute_tool, state)
            except TimeoutError as exc:
                self._log(state, t0, attempt, outcome="timeout", detail=f"no answer within {self.config.request_timeout_s:g} s")
                raise LlmTimeout(f"no answer within {self.config.request_timeout_s:g} s", provider=self.provider) from exc
            except asyncio.CancelledError:
                self._log(state, t0, attempt, outcome="cancelled")
                raise
            except LlmError as exc:
                retry = exc.retryable and not state.billed and attempt <= self.config.max_retries
                self._log(state, t0, attempt, outcome="error", detail=str(exc) + ("; retrying" if retry else ""))
                if retry:
                    await self._sleep(self.config.retry_backoff_s * attempt)
                    continue
                raise
            self._log(state, t0, attempt, outcome=resp.stop.value, detail=resp.stop_detail, result=result, usage=resp.usage)
            return resp

    async def _attempt(self, request: LlmRequest, execute_tool: ToolExecutor, state: _CallState) -> tuple[LlmResponse, Any]:
        sdk = self._sdk
        options = self.build_options(request, execute_tool, state)
        # text-only: the prompt string; with images: one streamed user message whose content
        # blocks are the stable text, the labelled images and the volatile text (the CLI's
        # stream-json input; verbatim_prompts stamps it like a string prompt)
        prompt: Any = request.user_text() if not request.images else _user_message_stream(request)
        stream = self._query(prompt=prompt, options=options)
        result: Any = None
        try:
            async for msg in stream:
                if isinstance(msg, sdk.AssistantMessage):
                    if getattr(msg, "parent_tool_use_id", None):
                        continue
                    if msg.error:
                        state.assistant_error = str(msg.error)
                        if _is_zero(usage_from_dict(msg.usage)):
                            # The CLI's synthetic error message (model "<synthetic>", zero usage) is
                            # not a model round: counting it would mark the attempt as billed and
                            # block the retry of a 429 / 5xx, and would report "<synthetic>" as the model.
                            continue
                    state.observe_assistant(msg.message_id, msg.model, msg.usage)
                    if logger.isEnabledFor(logging.DEBUG):
                        logger.debug("claude_code assistant blocks: %s", _block_summary(getattr(msg, "content", None)))
                elif isinstance(msg, sdk.UserMessage):
                    if logger.isEnabledFor(logging.DEBUG):
                        logger.debug("claude_code user blocks: %s", _block_summary(getattr(msg, "content", None)))
                    state.flush()
                elif isinstance(msg, sdk.ResultMessage):
                    result = msg
                    break
                elif isinstance(msg, sdk.RateLimitEvent):
                    state.rate_limit = _rate_limit_dict(msg.rate_limit_info)
                    self.last_rate_limit = state.rate_limit
                elif isinstance(msg, sdk.SystemMessage) and msg.subtype == "init":
                    src = msg.data.get("apiKeySource") if isinstance(msg.data, Mapping) else None
                    state.api_key_source = src if isinstance(src, str) else None
                    if self.config.force_subscription and state.api_key_source not in (None, "none"):
                        logger.warning("claude_code: the CLI is using API-key credentials (%s), not the subscription login", state.api_key_source)
        except LlmError:
            raise
        except Exception as exc:
            if result is None:
                raise self._map_exception(exc, state) from exc
        finally:
            state.flush()  # meter the round in flight even when cancelled or timed out
            with contextlib.suppress(BaseException):
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    await aclose()
        if result is None:
            raise LlmError(_with_stderr("the CLI ended without a result", state), provider=self.provider)
        return self._response(result, state), result

    def _response(self, result: Any, state: _CallState) -> LlmResponse:
        usage = state.reconcile(usage_from_dict(getattr(result, "usage", None)))
        served = _served_model(result, state.model_served)
        state.model_served = served

        def done(kind: StopKind, text: str | None = None, detail: str | None = None) -> LlmResponse:
            return LlmResponse(
                provider=self.provider,
                model_requested=self.config.model,
                model_served=served,
                text=text,
                stop=kind,
                stop_detail=detail,
                usage=usage,
                rounds=max(1, state.rounds),
                tool_calls=tuple(state.calls),
                request_ids=(str(result.session_id),) if getattr(result, "session_id", None) else (),
            )

        stop_reason = getattr(result, "stop_reason", None)
        subtype = getattr(result, "subtype", None)
        if stop_reason == "refusal":  # before any content is read
            return done(StopKind.REFUSAL, detail="refusal (Claude Code)")
        if getattr(result, "is_error", False):
            if subtype == "error_max_turns":
                return done(StopKind.TOOL_LIMIT, detail=f"Claude Code turn limit reached ({self.max_turns_hint(result)})")
            if subtype == "error_max_structured_output_retries":
                return done(StopKind.OTHER, detail="the model did not produce schema-valid structured output")
            raise _result_error(result, state, self.provider)
        if stop_reason == "max_tokens":
            return done(StopKind.MAX_TOKENS, detail="max_tokens reached; output discarded")
        structured = getattr(result, "structured_output", None)
        if structured is not None:
            return done(StopKind.END, text=json.dumps(structured, ensure_ascii=False, allow_nan=True))
        text, note = repair_answer_text(getattr(result, "result", None))
        return done(StopKind.END, text=text, detail=note)

    @staticmethod
    def max_turns_hint(result: Any) -> str:
        n = getattr(result, "num_turns", None)
        return f"{n} turns" if n is not None else "turn budget"

    def _map_exception(self, exc: Exception, state: _CallState) -> LlmError:
        sdk = self._sdk
        if isinstance(exc, getattr(sdk, "CLINotFoundError", ())):
            return LlmError(f"Claude Code CLI not found ({self.cli_path})", provider=self.provider, retryable=False)
        if isinstance(exc, getattr(sdk, "ResultError", ())):
            return _status_error(getattr(exc, "api_error_status", None), getattr(exc, "result", None) or str(exc), state, self.provider)
        if isinstance(exc, getattr(sdk, "ProcessError", ())):
            return LlmError(_with_stderr(f"CLI process failed (exit {getattr(exc, 'exit_code', None)})", state), provider=self.provider)
        if isinstance(exc, getattr(sdk, "CLIConnectionError", ())):
            return LlmError(_with_stderr("could not talk to the CLI", state), provider=self.provider)
        return LlmError(f"unexpected Claude Code failure: {type(exc).__name__}: {exc}"[:500], provider=self.provider, retryable=False)

    # -- accounting ------------------------------------------------------------------------------
    def _log(self, state: _CallState, t0: float, attempts: int, *, outcome: str, detail: str | None = None, result: Any = None, usage: TokenUsage | None = None) -> None:
        entry = CallLogEntry(
            model_requested=self.config.model,
            model_served=state.model_served,
            outcome=outcome,
            detail=(detail or None) and detail[:300],
            attempts=attempts,
            wall_s=round(time.perf_counter() - t0, 3),
            duration_ms=_int_or_none(getattr(result, "duration_ms", None)),
            duration_api_ms=_int_or_none(getattr(result, "duration_api_ms", None)),
            num_turns=_int_or_none(getattr(result, "num_turns", None)),
            rounds=state.rounds,
            tool_calls=len(state.calls),
            usage=usage if usage is not None else state.reported,
            api_equivalent_usd=_float_or_none(getattr(result, "total_cost_usd", None)),
            api_key_source=state.api_key_source,
            rate_limit=state.rate_limit,
            images=state.images,
            image_bytes=state.image_bytes,
        )
        self.call_log.append(entry)
        u = entry.usage
        logger.info(
            "claude_code call model=%s outcome=%s attempts=%d wall=%.2fs cli=%sms api=%sms turns=%s rounds=%d tools=%d "
            "in=%d (cache_read=%d cache_write=%d) out=%d images=%d (%d B) cost=$0 api_equiv=%s key_source=%s rate_limit=%s",
            entry.model_served,
            entry.outcome,
            attempts,
            entry.wall_s,
            entry.duration_ms,
            entry.duration_api_ms,
            entry.num_turns,
            entry.rounds,
            entry.tool_calls,
            u.total_input,
            u.cache_read_tokens,
            u.cache_write_tokens,
            u.output_tokens,
            entry.images,
            entry.image_bytes,
            "n/a" if entry.api_equivalent_usd is None else f"${entry.api_equivalent_usd:.4f}",
            entry.api_key_source,
            (entry.rate_limit or {}).get("status"),
        )

    def availability(self) -> HealthReport:
        return HealthReport(
            component=COMPONENT,
            availability=Availability.AVAILABLE if self.auth.logged_in else Availability.NOT_CONFIGURED,
            detail=_auth_detail(self.auth, self.cli_path, self.config.model, self.config.effort),
            enable_hint=ENABLE_HINT,
        )


# -- small helpers ----------------------------------------------------------------------------------
async def _user_message_stream(request: LlmRequest) -> AsyncIterator[dict[str, Any]]:
    """The request as one stream-json user message (content blocks with base64 image sources)."""
    yield {
        "type": "user",
        "message": {"role": "user", "content": request.user_content()},
        "parent_tool_use_id": None,
        "session_id": "",
    }


def _block_summary(content: Any) -> str:
    """Debug trace of one message's content blocks (kinds, sizes, tool names, tool-result errors):
    shows why a structured-output call took more than one model round."""
    if isinstance(content, str):
        return f"text({len(content)})"
    out = []
    for b in content or ():
        kind = type(b).__name__
        if hasattr(b, "thinking"):
            out.append(f"thinking({len(getattr(b, 'thinking', '') or '')})")
        elif hasattr(b, "text"):
            out.append(f"text({len(b.text or '')}): {str(b.text or '')[:160]!r}")
        elif hasattr(b, "name") and hasattr(b, "input"):
            out.append(f"tool_use({b.name})")
        elif hasattr(b, "tool_use_id"):
            c = getattr(b, "content", None)
            out.append(f"tool_result(error={getattr(b, 'is_error', None)}): {str(c)[:300]!r}")
        else:
            out.append(kind)
    return "; ".join(out)


def _tool_text(text: str, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": bool(is_error)}


def _int_or_none(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _float_or_none(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _served_model(result: Any, fallback: str) -> str:
    usage = getattr(result, "model_usage", None)
    if isinstance(usage, Mapping) and len(usage) == 1:
        (only,) = usage.keys()
        return str(only)
    return fallback


def _rate_limit_dict(info: Any) -> dict[str, Any]:
    raw = getattr(info, "raw", None) or {}
    windows = raw.get("unifiedWindows") if isinstance(raw, Mapping) else None
    out: dict[str, Any] = {
        "status": getattr(info, "status", None),
        "type": getattr(info, "rate_limit_type", None),
        "resets_at": getattr(info, "resets_at", None),
    }
    if isinstance(windows, Mapping):
        out["utilization"] = {k: v.get("utilization") for k, v in windows.items() if isinstance(v, Mapping)}
    return out


def _with_stderr(message: str, state: _CallState) -> str:
    tail = " | ".join(line.strip() for line in list(state.stderr)[-3:] if line.strip())
    return f"{message}: {tail}"[:500] if tail else message


_ASSISTANT_ERRORS: dict[str, tuple[int | None, bool]] = {
    "authentication_failed": (401, False),
    "billing_error": (402, False),
    "rate_limit": (429, True),
    "invalid_request": (400, False),
    "server_error": (500, True),
}


def _status_error(status: int | None, text: str | None, state: _CallState, provider: str) -> LlmError:
    if status is None and state.assistant_error in _ASSISTANT_ERRORS:
        status = _ASSISTANT_ERRORS[state.assistant_error][0]
    if status is None and (state.rate_limit or {}).get("status") == "rejected":
        status = 429
    msg = (text or "").strip()[:200]
    if status == 429:
        resets = (state.rate_limit or {}).get("resets_at")
        return LlmError(f"plan usage limit reached (429){f'; resets at {resets}' if resets else ''}", provider=provider, status_code=429)
    if status in (401, 403):
        return LlmError(f"not authorised ({status}); run `claude auth login`", provider=provider, retryable=False, status_code=status)
    if status in (400, 402, 404, 413):
        return LlmError(f"request rejected ({status}): {msg}", provider=provider, retryable=False, status_code=status)
    if status is not None:
        return LlmError(f"API error {status}: {msg}", provider=provider, retryable=status >= 500, status_code=status)
    return LlmError(_with_stderr(f"Claude Code error: {msg or state.assistant_error or 'unknown'}", state), provider=provider)


def _result_error(result: Any, state: _CallState, provider: str) -> LlmError:
    errors = getattr(result, "errors", None) or []
    text = getattr(result, "result", None) or "; ".join(str(e) for e in errors) or str(getattr(result, "subtype", ""))
    return _status_error(getattr(result, "api_error_status", None), text, state, provider)


__all__ = [
    "COMPONENT",
    "DEFAULT_MODEL",
    "ENABLE_HINT",
    "PROVIDER",
    "SUPPORTED_MODELS",
    "AuthProbe",
    "AuthStatus",
    "CallLogEntry",
    "ClaudeCodeClient",
    "ClaudeCodeClientConfig",
    "claude_code_availability",
    "cli_env",
    "isolated_option_kwargs",
    "make_auth_probe",
    "parse_auth_status",
    "repair_answer_text",
    "resolve_cli",
    "usage_delta",
    "usage_from_dict",
]
