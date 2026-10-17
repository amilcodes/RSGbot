"""The authenticated localhost client of the rsg-practice oracle (PROTOCOL.md, protocol 1).

:class:`PracticeOracleClient` is a ``PrivilegedAdapter``. Constructing it needs a
``MINEFLAYER_STATE_FULL`` token (the channel DESIGN.md maps the mod's unfiltered state
onto), so a ruleset AGENT can never build one. Further tokens widen what it may do, and
every request is checked against them *before* it reaches the socket
(:mod:`rsg.practice.protocol`):

=====================  ====================================================================
token                  unlocks
=====================  ====================================================================
STATE_FULL (required)  ``state.*``, ``structures.locate``, scenario / kit / validate reads,
                       the ``events``, ``scenario``, ``validate`` and ``log`` channels
COMMANDS               ``world.command``, ``scenario.start/stop/reset``, ``kit.apply``,
                       ``validate.run/mark/abort``
TEACHER_LABELS         ``labels.*`` and the ``labels`` channel
SYNC_STEPPING          ``tick.*`` and the ``tick`` channel (minted only by TrainingMode)
INPUT_MOD              ``input.*`` and the ``input`` channel: background input through the
                       mod (TRAINING / VALIDATION; used by ``rsg.shell.mod_input``)
FRAME_MOD              ``frame.status`` (the frames travel on the mod's frame socket, read
                       by ``rsg.shell.mod_frames``; TRAINING / VALIDATION)
SEED                   the world seed in results and pushes (redacted to ``None`` otherwise)
=====================  ====================================================================

Transport: NDJSON over TCP to ``127.0.0.1`` only. The first line is ``hello`` with the
token; the client checks ``protocol == 1`` and ``minecraft_version == 1.16.1`` and refuses a
session in which any gate reports ``ruleset_run`` (a ruleset run owns the instance).
Requests are pipelined and matched by id; pushes are kept per channel in order.

The client satisfies both dependency contracts:

* ``rsg.eval.sources.PracticeOracleCaller``: ``await client.call(op, **args)``;
* ``rsg.training.label_source.OracleSession``: ``await client.call(op, args)``,
  ``subscribe(channels)``, ``next_push(channel, timeout_s)``.

``world.command`` runs any command at permission level 2, so the command line itself is
checked too (:mod:`rsg.practice.command_policy`): ``/rsgp tick`` needs SYNC_STEPPING,
``/rsgp labels`` TEACHER_LABELS and ``seed`` SEED, also inside ``execute ... run``. Without a
SEED token, ``Seed: [n]`` text in command feedback and pushes is redacted as well.

Errors carry the protocol ``code`` (:mod:`rsg.practice.errors`). Nothing is retried
silently and nothing is synthesised: a lost session fails every pending request.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence, TypeVar

from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden
from rsg.core.events import Event
from rsg.core.observation import Reading
from rsg.core.provenance import Provenance
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter, Ruleset, active_ruleset, verify_token
from rsg.core.stamp import Stamp
from rsg.core.version import GAME_VERSION

from .command_policy import required_channels
from .config import PracticeClientConfig
from .errors import (
    ENABLE_HINTS,
    NOT_ENABLED_CODES,
    SESSION_FATAL_CODES,
    PracticeBadRequest,
    PracticeDisconnected,
    PracticeNotEnabled,
    PracticeOracleError,
    PracticeProtocolError,
    PracticeTimeout,
    error_from_wire,
)
from .events import PracticeSessionClosed, PracticeSessionOpened
from .protocol import (
    PROTOCOL_VERSION,
    ClockReading,
    CommandResult,
    HelloInfo,
    OracleEvent,
    PushChannel,
    channel_for_op,
    channel_for_push,
    client_timeout_s,
    decode_frame,
    encode_request,
    int_or_none,
    redact_seed,
    redact_seed_text,
)

log = logging.getLogger(__name__)

T = TypeVar("T")

Opener = Callable[[str, int, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
PushListener = Callable[[dict[str, Any]], Any]
ProgressCallback = Callable[[dict[str, Any]], Any]
Publish = Callable[[Event], Any]

OPTIONAL_CHANNELS: frozenset[Channel] = frozenset({Channel.COMMANDS, Channel.TEACHER_LABELS, Channel.SYNC_STEPPING, Channel.SEED, Channel.INPUT_MOD, Channel.FRAME_MOD})
"""Channels a client may additionally hold (each verified like the required one)."""

HELLO_ROLES: frozenset[str] = frozenset({"validator", "trainer", "teacher", "evaluator", "reviewer"})

UNREDACTED_CHANNELS: frozenset[str] = frozenset({PushChannel.LABELS.value, PushChannel.TICK.value})
"""High-rate push channels whose messages never carry a world seed (no redaction pass)."""


async def _open_tcp(host: str, port: int, limit: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(host, port, limit=limit)


_CLOSED = object()


@dataclass
class _Pending:
    op: str
    future: asyncio.Future[Any]
    on_progress: ProgressCallback | None = None


@dataclass
class _ChannelState:
    """Per push channel, per session."""

    queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)
    history: deque[dict[str, Any]] = field(default_factory=deque)
    waiters: list[tuple[Callable[[dict[str, Any]], bool], asyncio.Future[dict[str, Any]]]] = field(default_factory=list)
    queued: bool = True  # pushes are kept for next_push consumers
    last_seq: int = 0
    received: int = 0
    gaps: int = 0
    client_dropped: int = 0  # labels dropped here because the consumer fell behind
    pending_drops: int = 0  # dropped here, not yet reported in a delivered message's ``dropped``
    server_dropped: int = 0  # labels the mod dropped (``dropped`` field)
    overflowed: int = 0  # non-label pushes not queued because the queue was full
    overflow_pending: bool = False


@dataclass
class _Conn:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    task: asyncio.Task[None] | None = None
    hello: HelloInfo | None = None
    closed: bool = False
    fatal: PracticeOracleError | PracticeNotEnabled | None = None
    channels: dict[str, _ChannelState] = field(default_factory=dict)


@dataclass
class ClientStats:
    """Counters for diagnostics and for evidence of a clean session."""

    requests: int = 0
    responses: int = 0
    late_responses: int = 0  # responses that arrived after the client gave up on them
    pushes: dict[str, int] = field(default_factory=dict)
    seq_gaps: dict[str, int] = field(default_factory=dict)
    label_drops_server: int = 0
    label_drops_client: int = 0
    push_overflows: dict[str, int] = field(default_factory=dict)
    session_errors: list[tuple[str, str]] = field(default_factory=list)
    redacted_seeds: int = 0
    sessions: int = 0


@untested("exercised end to end against rsg.practice.testing.FakePracticeServer only; never against a live rsg-practice build with a loaded world")
class PracticeOracleClient(PrivilegedAdapter):
    """Client of the rsg-practice oracle socket. See the module docstring for the privilege map."""

    REQUIRED_CHANNELS = (Channel.MINEFLAYER_STATE_FULL,)

    def __init__(
        self,
        *tokens: CapabilityToken,
        config: PracticeClientConfig | None = None,
        publish: Publish | None = None,
        opener: Opener | None = None,
        env: Mapping[str, str] | None = None,
        now_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        super().__init__(*tokens)
        self.config = config or PracticeClientConfig()
        self._granted: dict[Channel, CapabilityToken] = {Channel.MINEFLAYER_STATE_FULL: self._capability_tokens[0]}
        self.grant(*(t for t in tokens if isinstance(t, CapabilityToken) and t.channel is not Channel.MINEFLAYER_STATE_FULL))
        role = self._capability_tokens[0].role.value
        self.role = role if role in HELLO_ROLES else "validator"
        self._publish = publish
        self._opener: Opener = opener or _open_tcp
        self._env = env
        self._now_ns = now_ns
        self._ids = itertools.count(1)
        self._conn: _Conn | None = None
        self._connect_lock: asyncio.Lock | None = None
        self._write_lock: asyncio.Lock | None = None
        self._pending: dict[str, _Pending] = {}
        self._listeners: dict[str, list[PushListener]] = {}
        self._subscriptions: dict[str, tuple[str, ...] | None] = {}
        self._queue_pref: dict[str, bool] = {}
        self._last_hello: HelloInfo | None = None
        self._close_reason: str | None = None
        self._ruleset_refused: str | None = None
        self._seed_cache: tuple[Ruleset | None, bool] | None = None
        self.stats = ClientStats()

    # -- capabilities --------------------------------------------------------------------------------------
    def grant(self, *tokens: CapabilityToken) -> None:
        """Add optional capability tokens (COMMANDS, TEACHER_LABELS, SYNC_STEPPING, SEED).

        Each token is verified against the installed ruleset; a token for any other channel
        is refused, so the client never becomes a carrier for unrelated privileges.
        """
        for t in tokens:
            if not isinstance(t, CapabilityToken):
                raise PrivilegedChannelForbidden(f"{type(self).__name__}.grant needs CapabilityTokens, got {type(t).__name__}")
            if t.channel not in OPTIONAL_CHANNELS and t.channel is not Channel.MINEFLAYER_STATE_FULL:
                raise PrivilegedChannelForbidden(f"{type(self).__name__} has no use for a {t.channel.value!r} token")
            verify_token(t, t.channel)
            self._granted[t.channel] = t
        self._seed_cache = None

    def holds(self, channel: Channel) -> bool:
        """Whether this client holds a verified token for ``channel``."""
        tok = self._granted.get(channel)
        if tok is None:
            return False
        try:
            verify_token(tok, channel)
        except Exception:  # noqa: BLE001 - the installed ruleset changed: treat as not held
            return False
        return True

    def _seed_ok(self) -> bool:
        """``holds(SEED)``, cached per installed ruleset (pushes would otherwise hash it each time)."""
        rs = active_ruleset()
        cache = self._seed_cache
        if cache is not None and cache[0] is rs:
            return cache[1]
        ok = self.holds(Channel.SEED)
        self._seed_cache = (rs, ok)
        return ok

    @property
    def granted(self) -> frozenset[Channel]:
        return frozenset(c for c in self._granted if self.holds(c))

    def _require(self, channel: Channel, what: str) -> None:
        if not self.holds(channel):
            raise PrivilegedChannelForbidden(f"{what} needs a {channel.value!r} capability token, which this practice client does not hold")

    def _authorize(self, op: str, args: Mapping[str, Any]) -> None:
        self._require(channel_for_op(op), f"op {op!r}")
        if op == "world.command":
            cmd = args.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise PracticeBadRequest("bad_request", "world.command needs a non-empty 'command'", op=op)
            self.authorize_command(cmd)
        if op == "subscribe":
            chans = args.get("channels")
            if not isinstance(chans, (list, tuple)) or not chans:
                raise PracticeBadRequest("bad_request", "subscribe needs a non-empty list of channels", op=op)
            for ch in chans:
                self._require(channel_for_push(str(ch)), f"subscribing to {ch!r}")
            flt = args.get("filter")
            if isinstance(flt, Mapping):
                for ch in flt:
                    self._require(channel_for_push(str(ch)), f"a filter on {ch!r}")

    # -- state -----------------------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._conn is not None and not self._conn.closed and self._conn.hello is not None

    @property
    def hello(self) -> HelloInfo | None:
        """The current session's hello result (or the last one, after a close)."""
        return self._last_hello

    @property
    def session_id(self) -> str | None:
        return self._last_hello.session if (self._last_hello is not None and self.connected) else None

    @property
    def clock_ns(self) -> Callable[[], int]:
        """The local monotonic clock ``clock.sync`` measures against (``time.monotonic_ns``)."""
        return self._now_ns

    @property
    def subscribed(self) -> frozenset[str]:
        return frozenset(self._subscriptions)

    def __repr__(self) -> str:  # never the token
        state = f"session={self.session_id}" if self.connected else "disconnected"
        return f"{type(self).__name__}({self.config.host}:{self.config.port}, role={self.role}, {state})"

    def availability(self) -> HealthReport:
        comp = "practice.oracle"
        if self._ruleset_refused is not None:
            return HealthReport(component=comp, availability=Availability.NOT_CONFIGURED, detail=self._ruleset_refused, enable_hint=ENABLE_HINTS["ruleset_run"])
        try:
            self.config.resolve_token(self._env)
        except NotConfigured as exc:
            return HealthReport(component=comp, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=exc.what_to_set)
        if self.connected:
            assert self._last_hello is not None
            g = self._last_hello.gate
            # only the gates of levels this client may use matter (a validator does not care about tick)
            levels = [("read", g.read)]
            if self.holds(Channel.COMMANDS):
                levels.append(("mutate", g.mutate))
            if self.holds(Channel.SYNC_STEPPING):
                levels.append(("tick", g.tick))
            refusals = {k: v for k, v in levels if v}
            if g.read:
                detail = f"session {self._last_hello.session}: read gate refuses ({g.read})"
                if g.read in NOT_ENABLED_CODES:  # configuration (dev_mode_off ...), not a transient state
                    return HealthReport(component=comp, availability=Availability.NOT_CONFIGURED, detail=detail, enable_hint=ENABLE_HINTS.get(g.read, "docs/PRACTICE_MOD.md"))
                return HealthReport(component=comp, availability=Availability.UNAVAILABLE, detail=detail)
            detail = f"session {self._last_hello.session}, mod {self._last_hello.mod_version}"
            if refusals:
                return HealthReport(component=comp, availability=Availability.DEGRADED, detail=f"{detail}; gates: {refusals}")
            return HealthReport(component=comp, availability=Availability.AVAILABLE, detail=detail)
        if self._close_reason is not None:
            return HealthReport(component=comp, availability=Availability.UNAVAILABLE, detail=f"session closed: {self._close_reason}")
        return HealthReport(
            component=comp,
            availability=Availability.UNTESTED,
            detail=f"configured for {self.config.host}:{self.config.port}; not connected",
            enable_hint="docs/PRACTICE_MOD.md",
        )

    # -- connection ----------------------------------------------------------------------------------------
    async def __aenter__(self) -> "PracticeOracleClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    def _locks(self) -> tuple[asyncio.Lock, asyncio.Lock]:
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        if self._write_lock is None:
            self._write_lock = asyncio.Lock()
        return self._connect_lock, self._write_lock

    async def connect(self) -> HelloInfo:
        """Open and authenticate a session (idempotent while connected); re-subscribes after a reconnect."""
        connect_lock, _ = self._locks()
        async with connect_lock:
            if self.connected:
                assert self._last_hello is not None
                return self._last_hello
            if self._ruleset_refused is not None:
                raise PracticeNotEnabled("ruleset_run", f"{self._ruleset_refused}; this client opens no further sessions (call clear_ruleset_refusal() once the ruleset run is over)", op="hello")
            token = self.config.resolve_token(self._env)
            host, port = self.config.host, self.config.port
            try:
                reader, writer = await asyncio.wait_for(self._opener(host, port, self.config.max_line_bytes), self.config.connect_timeout_s)
            except (OSError, TimeoutError) as exc:
                raise PracticeNotEnabled("not_running", f"{host}:{port}: {type(exc).__name__}; {self.config.not_running_hint()}") from exc
            conn = _Conn(reader=reader, writer=writer)
            self._conn = conn
            self._close_reason = None
            conn.task = asyncio.get_running_loop().create_task(self._read_loop(conn), name="rsg-practice-oracle-reader")
            hello_args = {"token": token, "protocol": PROTOCOL_VERSION, "client": self.config.client_name, "role": self.role}
            del token
            try:
                raw = await self._send_and_wait(conn, "hello", hello_args, self.config.hello_timeout_s, None)
                hello = HelloInfo.model_validate(raw)
                self._check_hello(hello)
            except BaseException as exc:
                reason = exc if isinstance(exc, (PracticeOracleError, PracticeNotEnabled)) else PracticeDisconnected("disconnected", f"hello failed: {exc}")
                await self._abort(conn, reason)
                raise
            finally:
                hello_args.clear()
            conn.hello = hello
            self._last_hello = hello
            self.stats.sessions += 1
            self._emit(
                PracticeSessionOpened(
                    session=hello.session,
                    mod_version=hello.mod_version,
                    minecraft_version=hello.minecraft_version,
                    role=self.role,
                    granted=sorted(c.value for c in self.granted),
                    gate_read=hello.gate.read,
                    gate_mutate=hello.gate.mutate,
                    gate_tick=hello.gate.tick,
                )
            )
        if self._subscriptions:
            await self._resubscribe()
        return hello

    def _check_hello(self, hello: HelloInfo) -> None:
        if hello.protocol != PROTOCOL_VERSION:
            raise PracticeNotEnabled("protocol_mismatch", f"the mod answered protocol {hello.protocol}, this client speaks {PROTOCOL_VERSION}", op="hello")
        if hello.minecraft_version != GAME_VERSION:
            raise PracticeNotEnabled("version_mismatch", f"the practice instance runs Minecraft {hello.minecraft_version!r}, not {GAME_VERSION}", op="hello")
        if hello.gate.any_code("ruleset_run"):
            self._ruleset_refused = "the practice instance reported the ruleset sentinel in its hello"
            raise PracticeNotEnabled("ruleset_run", "the ruleset sentinel is present in this game instance; refusing to hold a privileged session", op="hello")

    @property
    def ruleset_refused(self) -> str | None:
        """Why this client refuses to open sessions (a ruleset run owns the instance), else ``None``."""
        return self._ruleset_refused

    def clear_ruleset_refusal(self) -> None:
        """Allow sessions again after the ruleset run that owned the instance has ended (explicit operator step)."""
        self._ruleset_refused = None

    async def _resubscribe(self) -> None:
        by_filter: dict[tuple[str, ...] | None, list[str]] = {}
        for ch, flt in self._subscriptions.items():
            by_filter.setdefault(flt, []).append(ch)
        for flt, chans in by_filter.items():
            args: dict[str, Any] = {"channels": sorted(chans)}
            if flt is not None:
                args["filter"] = {ch: list(flt) for ch in chans}
            await self.request("subscribe", args)

    async def close(self, reason: str = "closed by the client") -> None:
        """Say ``bye`` (best effort) and close the session. Pending requests fail with ``disconnected``."""
        conn = self._conn
        if conn is None or conn.closed:
            return
        if conn.hello is not None:
            try:
                await self._send_and_wait(conn, "bye", {}, 2.0, None)
            except Exception:  # noqa: BLE001 - closing must not raise
                pass
        await self._abort(conn, PracticeDisconnected("disconnected", reason))
        self._close_reason = None  # a deliberate close is not a failure

    async def _abort(self, conn: _Conn, reason: PracticeOracleError | PracticeNotEnabled) -> None:
        self._teardown(conn, reason)
        task = conn.task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            conn.writer.close()
            await asyncio.wait_for(conn.writer.wait_closed(), 2.0)
        except Exception:  # noqa: BLE001 - the peer may already be gone
            pass

    def _teardown(self, conn: _Conn, reason: PracticeOracleError | PracticeNotEnabled) -> None:
        if conn.closed:
            return
        conn.closed = True
        cause = conn.fatal or reason
        self._close_reason = str(cause)
        code = getattr(cause, "code", "disconnected")
        msg = getattr(cause, "server_message", str(cause))
        for rid, p in list(self._pending.items()):
            if not p.future.done():
                p.future.set_exception(error_from_wire(code, msg, op=p.op))
            self._pending.pop(rid, None)
        for st in conn.channels.values():
            for _, fut in st.waiters:
                if not fut.done():
                    fut.set_exception(error_from_wire(code, msg, op="wait_push"))
            st.waiters.clear()
            st.queue.put_nowait(_CLOSED)
        try:
            conn.writer.close()
        except Exception:  # noqa: BLE001
            pass
        session = conn.hello.session if conn.hello is not None else None
        self._emit(PracticeSessionClosed(session=session, reason=str(cause)))

    async def _ensure_connected(self) -> _Conn:
        if not self.connected:
            if not self.config.auto_connect:
                raise PracticeDisconnected("disconnected", "not connected (auto_connect is off); call connect()")
            await self.connect()
        conn = self._conn
        assert conn is not None
        return conn

    # -- reading -----------------------------------------------------------------------------------------------
    async def _read_loop(self, conn: _Conn) -> None:
        reason: PracticeOracleError | PracticeNotEnabled = PracticeDisconnected("disconnected", "the mod closed the session")
        try:
            while True:
                try:
                    line = await conn.reader.readline()
                except (asyncio.LimitOverrunError, ValueError) as exc:
                    raise PracticeProtocolError("protocol_error", f"a line from the mod exceeds {self.config.max_line_bytes} bytes") from exc
                if not line:
                    break
                if not line.strip():
                    continue
                try:
                    frame = decode_frame(line)
                except ValueError as exc:
                    raise PracticeProtocolError("protocol_error", f"malformed frame from the mod: {exc}") from exc
                self._dispatch(conn, frame)
        except asyncio.CancelledError:
            reason = PracticeDisconnected("disconnected", "closed by the client")
            raise
        except (PracticeOracleError, PracticeNotEnabled) as exc:
            reason = exc
        except (ConnectionError, OSError) as exc:
            reason = PracticeDisconnected("disconnected", f"{type(exc).__name__}: {exc}")
        finally:
            self._teardown(conn, reason)

    def _dispatch(self, conn: _Conn, frame: dict[str, Any]) -> None:
        kind = frame["type"]
        if kind == "response":
            self.stats.responses += 1
            rid = frame.get("id")
            p = self._pending.pop(str(rid), None) if rid is not None else None
            if p is None:
                self.stats.late_responses += 1
                return
            if p.future.done():
                return
            if frame.get("ok") is True:
                p.future.set_result(frame.get("result"))
            else:
                err = frame.get("error") if isinstance(frame.get("error"), Mapping) else {}
                p.future.set_exception(error_from_wire(err.get("code"), str(err.get("message") or ""), op=p.op, detail=err.get("detail")))
        elif kind == "progress":
            rid = frame.get("id")
            p = self._pending.get(str(rid)) if rid is not None else None
            if p is not None and p.on_progress is not None:
                body = {k: v for k, v in frame.items() if k not in ("type", "id")}
                try:
                    p.on_progress(body)
                except Exception:  # noqa: BLE001 - a broken callback must not kill the session
                    log.exception("practice progress callback failed for %s", p.op)
        elif kind == "push":
            self._on_push(conn, frame)
        elif kind == "error":
            code = str(frame.get("code") or "internal")
            message = str(frame.get("message") or "")
            self.stats.session_errors.append((code, message))
            if code == "ruleset_run":
                self._ruleset_refused = f"the practice oracle ended the session: a ruleset run owns this instance ({message or code})"
            if code in SESSION_FATAL_CODES or conn.hello is None:
                conn.fatal = error_from_wire(code, message, op="session")
                for rid, p in list(self._pending.items()):
                    if not p.future.done():
                        p.future.set_exception(error_from_wire(code, message, op=p.op))
                    self._pending.pop(rid, None)
            else:
                log.warning("practice oracle session error %s: %s", code, message)
        # unknown frame types are ignored (PROTOCOL.md section 12: forward compatible)

    def _channel(self, conn: _Conn, ch: str) -> _ChannelState:
        st = conn.channels.get(ch)
        if st is None:
            st = _ChannelState(history=deque(maxlen=self.config.history_size), queued=self._queue_pref.get(ch, True))
            conn.channels[ch] = st
        return st

    def _on_push(self, conn: _Conn, frame: dict[str, Any]) -> None:
        ch, seq, msg = frame.get("ch"), frame.get("seq"), frame.get("msg")
        if not isinstance(ch, str) or int_or_none(seq) is None or not isinstance(msg, dict):
            raise PracticeProtocolError("protocol_error", f"malformed push frame (ch={ch!r}, seq={seq!r})")
        n = int(seq)  # type: ignore[arg-type]
        st = self._channel(conn, ch)
        if n != st.last_seq + 1:  # seq counts from 1 per session and channel (PROTOCOL.md)
            missing = n - st.last_seq - 1 if n > st.last_seq else 1
            st.gaps += missing
            self.stats.seq_gaps[ch] = self.stats.seq_gaps.get(ch, 0) + missing
            if ch != PushChannel.LABELS.value:
                log.error("practice push sequence gap on %s: %d -> %d", ch, st.last_seq, n)
        st.last_seq = n
        if ch not in UNREDACTED_CHANNELS and not self._seed_ok():
            msg, redacted = redact_seed(msg)
            msg, in_text = redact_seed_text(msg)
            self.stats.redacted_seeds += redacted + in_text
        st.received += 1
        self.stats.pushes[ch] = self.stats.pushes.get(ch, 0) + 1
        if ch == PushChannel.LABELS.value:
            d = int_or_none(msg.get("dropped"))
            if d:
                st.server_dropped += d
                self.stats.label_drops_server += d
        st.history.append(msg)
        for listener in list(self._listeners.get(ch, ())):
            try:
                listener(msg)
            except Exception:  # noqa: BLE001
                log.exception("practice push listener failed on %s", ch)
        if st.waiters:
            keep = []
            for pred, fut in st.waiters:
                if fut.done():
                    continue
                try:
                    hit = pred(msg)
                except Exception as exc:  # noqa: BLE001 - surfaced to the waiter
                    fut.set_exception(exc)
                    continue
                if hit:
                    fut.set_result(msg)
                else:
                    keep.append((pred, fut))
            st.waiters = keep
        if not st.queued:
            return
        if ch == PushChannel.LABELS.value:
            while st.queue.qsize() >= self.config.label_queue_size:
                old = st.queue.get_nowait()
                st.client_dropped += 1
                self.stats.label_drops_client += 1
                # the lost message and the gap it reported are carried to the next delivered one
                st.pending_drops += 1 + ((int_or_none(old.get("dropped")) or 0) if isinstance(old, dict) else 0)
            st.queue.put_nowait(msg)
        elif st.queue.qsize() >= self.config.event_queue_size:
            st.overflowed += 1
            st.overflow_pending = True
            self.stats.push_overflows[ch] = self.stats.push_overflows.get(ch, 0) + 1
        else:
            st.queue.put_nowait(msg)

    # -- requests ----------------------------------------------------------------------------------------------
    async def _send_and_wait(
        self,
        conn: _Conn,
        op: str,
        args: Mapping[str, Any],
        timeout_s: float,
        on_progress: ProgressCallback | None,
    ) -> Any:
        if conn.closed:
            raise PracticeDisconnected("disconnected", "the session is closed", op=op)
        rid = f"r{next(self._ids)}"
        line = encode_request(rid, op, args)
        limit = 8192 if op == "hello" else self.config.mod_max_line_bytes
        if len(line) > limit:
            raise PracticeBadRequest("bad_request", f"request line of {len(line)} bytes exceeds the mod's limit of {limit}", op=op)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[rid] = _Pending(op=op, future=fut, on_progress=on_progress)
        _, write_lock = self._locks()
        try:
            async with write_lock:
                conn.writer.write(line)
                await conn.writer.drain()
        except (ConnectionError, OSError) as exc:
            self._pending.pop(rid, None)
            raise PracticeDisconnected("disconnected", f"write failed: {exc}", op=op) from exc
        self.stats.requests += 1
        try:
            return await asyncio.wait_for(fut, timeout_s)
        except (PracticeOracleError, PracticeNotEnabled):
            raise
        except TimeoutError as exc:
            self._pending.pop(rid, None)
            raise PracticeTimeout("client_timeout", f"no reply within {timeout_s:g} s (the request may still run in the game)", op=op) from exc
        finally:
            if fut.done() and not fut.cancelled():
                fut.exception()  # mark retrieved

    async def request(
        self,
        op: str,
        args: Mapping[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Any:
        """Send one op and return its ``result``; raise the mapped error on an error response."""
        if op == "hello":
            raise PracticeBadRequest("bad_request", "hello is sent by connect()", op=op)
        a = dict(args or {})
        self._authorize(op, a)
        conn = await self._ensure_connected()
        timeout = timeout_s if timeout_s is not None else client_timeout_s(op, a, self.config.request_timeout_s)
        result = await self._send_and_wait(conn, op, a, timeout, on_progress)
        if op == "subscribe":
            self._after_subscribe(conn, a)
        elif op == "unsubscribe":
            self._after_unsubscribe(a)
        if result is not None and not self._seed_ok():
            result, redacted = redact_seed(result, root_is_world=(op == "state.world"))
            self.stats.redacted_seeds += redacted
            if op == "world.command":
                result, in_text = redact_seed_text(result)
                self.stats.redacted_seeds += in_text
        return result

    def post(self, op: str, args: Mapping[str, Any] | None = None) -> "asyncio.Future[Any]":
        """Send one op WITHOUT waiting (the remote-input event path, ``rsg.shell.mod_input``).

        Authorised exactly like :meth:`request`; the line is written to the transport at once
        (no drain), so posts keep their order relative to every other request on this session.
        Returns the future of the ``result``; an error response sets the mapped error on it.
        Must be called on the client's event loop thread while connected (never connects).
        """
        if op in ("hello", "subscribe", "unsubscribe", "bye"):
            raise PracticeBadRequest("bad_request", f"{op} cannot be posted", op=op)
        a = dict(args or {})
        self._authorize(op, a)
        conn = self._conn
        if conn is None or conn.closed or conn.hello is None:
            raise PracticeDisconnected("disconnected", "not connected (post never connects); call connect()", op=op)
        rid = f"r{next(self._ids)}"
        line = encode_request(rid, op, a)
        if len(line) > self.config.mod_max_line_bytes:
            raise PracticeBadRequest("bad_request", f"request line of {len(line)} bytes exceeds the mod's limit of {self.config.mod_max_line_bytes}", op=op)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[rid] = _Pending(op=op, future=fut)
        try:
            conn.writer.write(line)
        except (ConnectionError, OSError) as exc:
            self._pending.pop(rid, None)
            raise PracticeDisconnected("disconnected", f"write failed: {exc}", op=op) from exc
        self.stats.requests += 1
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())  # retrieved: a failure is read by the poster's callback
        return fut

    async def call(self, op: str, args: Mapping[str, Any] | None = None, /, **kwargs: Any) -> Any:
        """``call(op, args)`` (training ``OracleSession``) or ``call(op, **args)`` (eval caller)."""
        merged = dict(args or {})
        merged.update(kwargs)
        return await self.request(op, merged)

    # -- push channels -------------------------------------------------------------------------------------------
    def _after_subscribe(self, conn: _Conn, args: Mapping[str, Any]) -> None:
        flt = args.get("filter") if isinstance(args.get("filter"), Mapping) else {}
        for ch in args.get("channels") or ():
            name = str(ch)
            f = flt.get(name)
            self._subscriptions[name] = tuple(str(x) for x in f) if isinstance(f, (list, tuple)) else None
            st = self._channel(conn, name)
            st.queued = self._queue_pref.get(name, True)

    def _after_unsubscribe(self, args: Mapping[str, Any]) -> None:
        chans = args.get("channels")
        if not chans:
            self._subscriptions.clear()
        else:
            for ch in chans:
                self._subscriptions.pop(str(ch), None)

    async def subscribe(self, channels: Sequence[str], filter: Mapping[str, Iterable[str]] | None = None, *, queue: bool = True) -> list[str]:
        """Subscribe to push channels (optionally filtered by event name / ``msg.kind``).

        ``queue=False`` keeps pushes only for listeners, :meth:`wait_push` and the history
        (no unbounded queue for a channel nobody drains); a later :meth:`next_push` on that
        channel turns queueing on from then.
        """
        chans = [str(c) for c in channels]
        for c in chans:
            self._queue_pref[c] = queue or self._queue_pref.get(c, False)
        args: dict[str, Any] = {"channels": chans}
        if filter:
            args["filter"] = {str(k): [str(x) for x in v] for k, v in filter.items()}
        res = await self.request("subscribe", args)
        out = res.get("subscribed") if isinstance(res, Mapping) else None
        return [str(x) for x in out] if isinstance(out, list) else chans

    async def unsubscribe(self, channels: Sequence[str] | None = None) -> list[str]:
        res = await self.request("unsubscribe", {"channels": list(channels)} if channels else {})
        out = res.get("subscribed") if isinstance(res, Mapping) else None
        return [str(x) for x in out] if isinstance(out, list) else []

    def add_listener(self, channel: str, listener: PushListener) -> Callable[[], None]:
        """Call ``listener(msg)`` for every push on ``channel`` (all sessions); returns a remover."""
        self._listeners.setdefault(channel, []).append(listener)

        def remove() -> None:
            lst = self._listeners.get(channel, [])
            if listener in lst:
                lst.remove(listener)

        return remove

    async def next_push(self, channel: str, timeout_s: float | None = None) -> dict[str, Any] | None:
        """The next push ``msg`` on ``channel``; ``None`` once the session closed.

        Raises ``TimeoutError`` (``asyncio.TimeoutError``) when ``timeout_s`` elapses first, and
        :class:`PracticeProtocolError` (``client_overflow``) once after non-label pushes had to
        be discarded because nobody drained the queue.
        """
        conn = self._conn
        if conn is None:
            return None
        self._queue_pref[channel] = True
        st = self._channel(conn, channel)
        st.queued = True
        if st.overflow_pending:
            st.overflow_pending = False
            raise PracticeProtocolError("client_overflow", f"{st.overflowed} pushes on {channel!r} were discarded: the consumer fell behind", op="next_push")
        if conn.closed and st.queue.empty():
            return None
        item = await (asyncio.wait_for(st.queue.get(), timeout_s) if timeout_s is not None else st.queue.get())
        if item is _CLOSED:
            st.queue.put_nowait(_CLOSED)
            return None
        if st.pending_drops:
            # labels this client dropped are reported on the next delivered frame, so a
            # consumer that sums ``dropped`` (OracleLabelSource) sees every gap
            item = dict(item)
            item["dropped"] = (int_or_none(item.get("dropped")) or 0) + st.pending_drops
            st.pending_drops = 0
        return item

    async def wait_push(
        self,
        channel: str,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout_s: float,
        include_history: bool = True,
    ) -> dict[str, Any]:
        """The first push on ``channel`` matching ``predicate`` (recent history first)."""
        conn = await self._ensure_connected()
        st = self._channel(conn, channel)
        if include_history:
            for m in list(st.history):
                if predicate(m):
                    return m
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        st.waiters.append((predicate, fut))
        try:
            return await asyncio.wait_for(fut, timeout_s)
        except (PracticeOracleError, PracticeNotEnabled):
            raise
        except TimeoutError as exc:
            raise PracticeTimeout("client_timeout", f"no matching push on {channel!r} within {timeout_s:g} s", op="wait_push") from exc
        finally:
            st.waiters = [(p, f) for p, f in st.waiters if f is not fut]

    def channel_stats(self, channel: str) -> dict[str, int]:
        """Counters of ``channel`` in the current session (received, gaps, drops, overflows)."""
        conn = self._conn
        st = conn.channels.get(channel) if conn is not None else None
        if st is None:
            return {"received": 0, "gaps": 0, "client_dropped": 0, "server_dropped": 0, "overflowed": 0, "last_seq": 0}
        return {
            "received": st.received,
            "gaps": st.gaps,
            "client_dropped": st.client_dropped,
            "server_dropped": st.server_dropped,
            "overflowed": st.overflowed,
            "last_seq": st.last_seq,
        }

    async def iter_events(self, events: Iterable[str] | None = None, *, timeout_s: float | None = None) -> AsyncIterator[OracleEvent]:
        """Subscribe to the event stream (optionally only ``events``) and yield typed events until the session ends."""
        names = list(events) if events is not None else None
        await self.subscribe([PushChannel.EVENTS.value], {PushChannel.EVENTS.value: names} if names else None)
        while True:
            msg = await self.next_push(PushChannel.EVENTS.value, timeout_s)
            if msg is None:
                return
            yield OracleEvent.from_msg(msg)

    # -- typed helpers ---------------------------------------------------------------------------------------------
    async def ping(self, **echo: Any) -> dict[str, Any]:
        return dict(await self.request("ping", echo))

    async def status(self) -> dict[str, Any]:
        return dict(await self.request("status"))

    async def ops_list(self) -> list[dict[str, Any]]:
        return list(await self.request("ops.list"))

    async def state_player(self, player: str | None = None, *, inventory: bool = True) -> dict[str, Any] | None:
        args: dict[str, Any] = {"inventory": inventory}
        if player is not None:
            args["player"] = player
        res = await self.request("state.player", args)
        return None if res is None else dict(res)

    async def state_world(self) -> dict[str, Any]:
        return dict(await self.request("state.world"))

    async def state_blocks(self, **args: Any) -> dict[str, Any]:
        return dict(await self.request("state.blocks", args))

    async def state_entities(self, **args: Any) -> list[dict[str, Any]]:
        res = await self.request("state.entities", args)
        return list(res.get("entities") or []) if isinstance(res, Mapping) else []

    async def state_structures(self, *, locate: bool = False, **args: Any) -> list[dict[str, Any]]:
        """``state.structures`` (held data only) or, with ``locate``, ``structures.locate`` (generator)."""
        res = await self.request("structures.locate" if locate else "state.structures", args)
        return list(res.get("structures") or []) if isinstance(res, Mapping) else []

    async def eye_target(self, from_pos: Sequence[float] | None = None) -> dict[str, Any]:
        return dict(await self.request("state.eye_target", {"from": list(from_pos)} if from_pos is not None else {}))

    async def dragon(self) -> dict[str, Any]:
        return dict(await self.request("state.dragon"))

    async def snapshot(self, **args: Any) -> dict[str, Any]:
        return dict(await self.request("state.snapshot", args))

    def authorize_command(self, command: str) -> None:
        """Raise ``PrivilegedChannelForbidden`` unless this client may send ``command`` via ``world.command``.

        ``COMMANDS`` plus whatever :func:`rsg.practice.command_policy.required_channels` maps the
        line to (``/rsgp tick`` needs SYNC_STEPPING, ``/rsgp labels`` TEACHER_LABELS, ``seed``
        SEED, also inside ``execute ... run``), so the op cannot bypass the per-op checks.
        """
        self._require(Channel.COMMANDS, "op 'world.command'")
        for ch in sorted(required_channels(command), key=lambda c: c.value):
            what = "the seed command" if ch is Channel.SEED else f"command {command!r}"
            self._require(ch, what)

    async def world_command(self, command: str, *, as_player: str | bool | None = None, timeout_s: float | None = None) -> CommandResult:
        """Run one command at permission level 2 (recorded in the world marker). Needs COMMANDS.

        ``as_player``: a player name runs the command as that player (``player`` +
        ``as_player: true`` on the wire); ``True`` as the default player, ``False`` as the server
        source; ``None`` leaves the mod's default (as the player when one is connected).
        """
        if "\n" in command or "\r" in command:
            raise PracticeBadRequest("bad_request", "a command is one line", op="world.command")
        args: dict[str, Any] = {"command": command}
        if isinstance(as_player, bool):
            args["as_player"] = as_player
        elif as_player is not None:
            args["player"] = str(as_player)
            args["as_player"] = True
        res = await self.request("world.command", args, timeout_s=timeout_s)
        fb = res.get("feedback") if isinstance(res, Mapping) else None
        return CommandResult(
            command=command,
            result=int_or_none(res.get("result")) if isinstance(res, Mapping) else None,
            feedback=tuple(str(x) for x in fb) if isinstance(fb, list) else (),
        )

    async def clock_sync(self, frame: int | None = None) -> ClockReading:
        """One ``clock.sync`` round trip against the local monotonic clock."""
        t0 = self._now_ns()
        args: dict[str, Any] = {"t0_ns": t0}
        if frame is not None:
            args["frame"] = frame
        res = await self.request("clock.sync", args)
        t1 = self._now_ns()
        remote = int_or_none(res.get("mono_ns")) if isinstance(res, Mapping) else None
        if remote is None:
            raise PracticeProtocolError("protocol_error", "clock.sync reply carries no mono_ns", op="clock.sync")
        return ClockReading(
            t0_ns=t0,
            t1_ns=t1,
            remote_mono_ns=remote,
            remote_wall_ms=int_or_none(res.get("wall_ms")),
            frame=int_or_none(res.get("frame")),
            server_tick=int_or_none(res.get("server_tick")),
        )

    # -- readings --------------------------------------------------------------------------------------------------
    def reading(self, value: T | None, *, tick: int | None = None, source: str = "practice.oracle", detail: str | None = None) -> Reading[T]:
        """Wrap an oracle value as a ``Reading`` tagged ``Provenance.PRIVILEGED`` (DESIGN.md 6.7).

        ``None`` (the protocol's "unknown") becomes an UNKNOWN reading, never a default value.
        ``rsg.core.ruleset.provenance_allowed`` then keeps it out of rehearsal and ruleset
        world views automatically. ``tick`` is the stamp's tick (e.g. the oracle's ``igt_ticks``).
        """
        stamp = Stamp(tick=tick, wall=time.monotonic())
        if value is None:
            return Reading.unknown(provenance=Provenance.PRIVILEGED, stamp=stamp, source=source, detail=detail or "the oracle reported null")
        return Reading.ok(value, provenance=Provenance.PRIVILEGED, stamp=stamp, source=source)

    # -- events --------------------------------------------------------------------------------------------------
    def _emit(self, event: Event) -> None:
        if self._publish is None:
            return
        try:
            self._publish(event)
        except Exception:  # noqa: BLE001 - logging must not break the session
            log.exception("publishing %s failed", event.kind)
