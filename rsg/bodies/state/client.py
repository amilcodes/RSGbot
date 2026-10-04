"""Capability-gated JSON-RPC clients for the Mineflayer bridge.

:class:`StateBridgeClient` is the student/rehearsal client: it needs ``MINEFLAYER_STATE_LOS`` and
``INPUT_PROTOCOL`` capability tokens (minted only by ``Ruleset.require``, which refuses them in
ruleset runs), opens a line-of-sight session and refuses any snapshot carrying privileged labels.
:class:`TeacherBridgeClient` additionally needs ``MINEFLAYER_STATE_FULL`` and opens a ``full``
session whose snapshots carry teacher labels in ``WireSnapshot.privileged``.

Bridge errors map onto the core exception hierarchy: NOT_CONFIGURED -> ``NotConfigured``,
NOT_READY / connection loss -> ``Unavailable``, FORBIDDEN -> ``PrivilegedChannelForbidden`` (on
``hello``) or ``InputDenied`` (on inputs), invalid params -> ``ContractViolation``,
ACTION_FAILED -> :class:`BridgeActionFailed`.
"""

import asyncio
import itertools
import json
import logging
import time
from typing import Any, Callable, ClassVar, Literal

from pydantic import ValidationError

from rsg.core.availability import Availability, HealthReport
from rsg.core.errors import (
    ContractViolation,
    InputDenied,
    NotConfigured,
    PrivilegedChannelForbidden,
    RsgError,
    Unavailable,
)
from rsg.core.events import EventBus, RulesetViolationAttempt
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter, active_ruleset

from .protocol import METHODS, PROTOCOL_VERSION, HelloResult, RpcErrorCode, WireSnapshot
from .transport import Transport, TransportClosed

log = logging.getLogger(__name__)

SnapshotListener = Callable[[WireSnapshot], None]


class BridgeError(RsgError):
    """The bridge answered with an error that has no closer core equivalent."""

    def __init__(self, method: str, code: int, message: str) -> None:
        self.method = method
        self.code = code
        super().__init__(f"bridge {method}: {message} (code {code})")


class BridgeActionFailed(BridgeError):
    """The bridge could not perform the action (no target, no open screen, world frozen ...)."""


def map_bridge_error(method: str, code: int, message: str) -> Exception:
    """Translate a JSON-RPC error from the bridge into the core exception hierarchy."""
    if code == RpcErrorCode.NOT_CONFIGURED:
        return NotConfigured(
            f"bridge.{method}",
            message,
            config_key="bridge.bridge_dir",
            doc="docs/ENABLING.md#mineflayer-bridge",
        )
    if code == RpcErrorCode.NOT_READY:
        return Unavailable(f"bridge {method}: {message}")
    if code == RpcErrorCode.FORBIDDEN:
        if method == "hello":
            return PrivilegedChannelForbidden(f"bridge refused the session: {message}")
        return InputDenied(f"bridge refused {method}: {message}")
    if code in (RpcErrorCode.INVALID_PARAMS, RpcErrorCode.INVALID_REQUEST, RpcErrorCode.METHOD_NOT_FOUND):
        return ContractViolation(f"bridge {method}: {message} (code {code})")
    if code in (RpcErrorCode.ACTION_FAILED, RpcErrorCode.BUSY):
        return BridgeActionFailed(method, code, message)
    return BridgeError(method, code, message)


class StateBridgeClient(PrivilegedAdapter):
    """Line-of-sight session with the Mineflayer bridge (rehearsal student, hybrid ladder)."""

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = (Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL)
    SESSION_MODE: ClassVar[Literal["los", "full"]] = "los"
    COMPONENT: ClassVar[str] = "bridge.mineflayer"

    def __init__(
        self,
        *tokens: CapabilityToken,
        transport: Transport,
        config: dict[str, Any],
        bus: EventBus | None = None,
        request_timeout_s: float = 30.0,
        snapshot_rate_hz: float = 20.0,
        client_name: str = "rsg.bodies.state",
        wall: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(*tokens)
        active = active_ruleset()
        if active is not None and active.mode.is_ruleset:
            raise PrivilegedChannelForbidden(f"the Mineflayer bridge cannot exist in a {active.mode.value} run")
        if any(t.mode.is_ruleset for t in self._capability_tokens):
            raise PrivilegedChannelForbidden("capability tokens from a ruleset run cannot open the bridge")
        self.transport = transport
        self.config = config
        self.bus = bus
        self.request_timeout_s = request_timeout_s
        self.snapshot_rate_hz = snapshot_rate_hz
        self.client_name = client_name
        self._wall = wall
        self._ids = itertools.count(1)
        self._pending: dict[int, tuple[str, asyncio.Future[Any]]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._listeners: list[SnapshotListener] = []
        self._new_snapshot = asyncio.Event()
        self.latest: WireSnapshot | None = None
        self.latest_wall: float | None = None
        self.hello_result: HelloResult | None = None
        self.closed_reason: str | None = None
        self.rejected_snapshots = 0
        self.privileged_leaks = 0

    # -- lifecycle -----------------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._reader is not None and not self._reader.done() and self.closed_reason is None

    async def connect(self) -> HelloResult:
        """Connect, say hello (protocol, session mode, config) and subscribe to snapshots.

        Any failure (refused session, timeout, protocol mismatch) closes the transport and stops
        the reader before re-raising, so a retry starts clean and the bridge's single session slot
        is not held by a dead socket.
        """
        if self.connected:
            raise ContractViolation("the bridge client is already connected")
        await self.transport.connect()
        self.closed_reason = None
        self.hello_result = None
        self._reader = asyncio.create_task(self._read_loop(), name="state-bridge-reader")
        try:
            raw = await self.call(
                "hello", protocol=PROTOCOL_VERSION, mode=self.SESSION_MODE, client=self.client_name, config=self.config
            )
            try:
                hello = HelloResult.model_validate(raw)
            except ValidationError as exc:
                raise ContractViolation(f"bridge hello result does not match protocol v{PROTOCOL_VERSION}: {exc}") from exc
            if hello.protocol != PROTOCOL_VERSION or hello.mode != self.SESSION_MODE:
                raise ContractViolation(f"bridge answered protocol {hello.protocol} / mode {hello.mode}")
            await self.call("subscribe", rate_hz=self.snapshot_rate_hz)
        except BaseException:
            await self.close()
            raise
        self.hello_result = hello
        if hello.frozen:
            log.warning("the bridge reports the server frozen at connect (a pause left behind); resume() lifts it")
        return hello

    async def close(self) -> None:
        self.closed_reason = self.closed_reason or "closed by client"
        reader, self._reader = self._reader, None
        try:
            await self.transport.close()
        finally:
            if reader is not None and not reader.done():
                reader.cancel()
                try:
                    await reader
                except (asyncio.CancelledError, Exception):
                    pass
            self._fail_pending(Unavailable("bridge client closed"))

    def availability(self) -> HealthReport:
        if self.connected and self.hello_result is not None:
            h = self.hello_result
            detail = f"{h.world} bridge {h.bridge_version}, game {h.game_version}, spawned={h.spawned}"
            avail = Availability.AVAILABLE if h.world == "mineflayer" else Availability.DEGRADED
            return HealthReport(component=self.COMPONENT, availability=avail, detail=detail)
        return HealthReport(
            component=self.COMPONENT,
            availability=Availability.NOT_CONFIGURED if self.hello_result is None else Availability.UNAVAILABLE,
            detail=self.closed_reason or "not connected",
            enable_hint="cd bridge/mineflayer && npm install; run a local offline-mode 1.16.1 server (docs/ENABLING.md)",
        )

    # -- RPC -------------------------------------------------------------------------------------------
    async def call(self, method: str, timeout_s: float | None = None, **params: Any) -> Any:
        if method not in METHODS:
            raise ContractViolation(f"unknown bridge method {method!r}")
        if self.closed_reason is not None and method != "hello":
            raise Unavailable(f"bridge connection is closed ({self.closed_reason})")
        req_id = next(self._ids)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = (method, fut)
        try:
            await self.transport.send(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}))
            return await asyncio.wait_for(fut, timeout_s if timeout_s is not None else self.request_timeout_s)
        except asyncio.TimeoutError as exc:
            raise Unavailable(f"bridge {method} timed out") from exc
        finally:
            self._pending.pop(req_id, None)

    async def _read_loop(self) -> None:
        try:
            while True:
                text = await self.transport.recv()
                self._on_message(text)
        except TransportClosed as exc:
            self.closed_reason = str(exc)
            self._fail_pending(Unavailable(f"bridge connection lost: {exc}"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never let a bad frame kill the body silently
            log.exception("bridge reader failed")
            self.closed_reason = repr(exc)
            self._fail_pending(Unavailable(f"bridge reader failed: {exc!r}"))

    def _fail_pending(self, exc: Exception) -> None:
        for _, fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    def _on_message(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            log.error("bridge sent invalid JSON: %.200s", text)
            return
        if not isinstance(msg, dict):
            return
        if "method" in msg and "id" not in msg:
            self._on_notification(str(msg["method"]), msg.get("params") or {})
            return
        entry = self._pending.get(msg.get("id"))  # type: ignore[arg-type]
        if entry is None:
            return
        method, fut = entry
        if fut.done():
            return
        if "error" in msg and msg["error"] is not None:
            err = msg["error"]
            fut.set_exception(map_bridge_error(method, int(err.get("code", RpcErrorCode.INTERNAL)), str(err.get("message", ""))))
        else:
            fut.set_result(msg.get("result"))

    # -- snapshots -------------------------------------------------------------------------------------
    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "snapshot":
            return
        try:
            snap = WireSnapshot.model_validate(params)
        except ValidationError as exc:
            self.rejected_snapshots += 1
            log.error("bridge snapshot rejected by protocol v%d: %s", PROTOCOL_VERSION, exc)
            return
        self.accept_snapshot(snap)

    def refusal(self, snap: WireSnapshot) -> str | None:
        """Why this session must refuse ``snap`` (``"version"`` / ``"privileged"``), or None."""
        if snap.v != PROTOCOL_VERSION:
            return "version"
        if self.SESSION_MODE == "los" and (snap.privileged is not None or snap.mode != "los"):
            return "privileged"
        return None

    def accept_snapshot(self, snap: WireSnapshot) -> bool:
        """Store a validated snapshot (streamed or pulled). Returns False when refused or not newer."""
        reason = self.refusal(snap)
        if reason == "version":
            self.rejected_snapshots += 1
            return False
        if reason == "privileged":
            self.privileged_leaks += 1
            if self.bus is not None:
                self.bus.publish(RulesetViolationAttempt(detail="bridge sent privileged labels to a line-of-sight session"))
            return False
        if self.latest is not None and snap.seq <= self.latest.seq:
            return False
        self.latest = snap
        self.latest_wall = self._wall()
        for cb in list(self._listeners):
            try:
                cb(snap)
            except Exception:
                log.exception("snapshot listener failed")
        # Wake every waiter: swap in a fresh event, then set the old one.
        fired, self._new_snapshot = self._new_snapshot, asyncio.Event()
        fired.set()
        return True

    def add_listener(self, cb: SnapshotListener) -> None:
        self._listeners.append(cb)

    def remove_listener(self, cb: SnapshotListener) -> None:
        if cb in self._listeners:
            self._listeners.remove(cb)

    async def pull_snapshot(self) -> WireSnapshot:
        """Request a snapshot now (independent of the stream)."""
        raw = await self.call("snapshot")
        try:
            snap = WireSnapshot.model_validate(raw)
        except ValidationError as exc:
            self.rejected_snapshots += 1
            raise ContractViolation(f"bridge snapshot does not match protocol v{PROTOCOL_VERSION}: {exc}") from exc
        reason = self.refusal(snap)
        self.accept_snapshot(snap)
        if reason == "privileged":
            raise PrivilegedChannelForbidden("refused a privileged snapshot on a line-of-sight session")
        if reason == "version":
            raise ContractViolation(f"bridge snapshot is protocol v{snap.v}, expected v{PROTOCOL_VERSION}")
        assert self.latest is not None
        return self.latest

    async def wait_snapshot(self, after_seq: int = 0, timeout_s: float = 2.0) -> WireSnapshot:
        """Wait for a snapshot newer than ``after_seq`` (streamed, or pulled after the timeout)."""
        if self.latest is not None and self.latest.seq > after_seq:
            return self.latest
        if not self.connected:
            raise Unavailable("bridge client is not connected")

        async def newer() -> WireSnapshot:
            while self.latest is None or self.latest.seq <= after_seq:
                await self._new_snapshot.wait()
            return self.latest

        try:
            return await asyncio.wait_for(newer(), timeout_s)
        except asyncio.TimeoutError:
            return await self.pull_snapshot()

    def snapshot_age_s(self) -> float | None:
        return None if self.latest_wall is None else self._wall() - self.latest_wall


class TeacherBridgeClient(StateBridgeClient):
    """Full-information session (teacher labels): needs ``MINEFLAYER_STATE_FULL`` as well."""

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = (
        Channel.MINEFLAYER_STATE_LOS,
        Channel.INPUT_PROTOCOL,
        Channel.MINEFLAYER_STATE_FULL,
    )
    SESSION_MODE: ClassVar[Literal["los", "full"]] = "full"
    COMPONENT: ClassVar[str] = "bridge.mineflayer.teacher"

    def privileged_labels(self) -> dict[str, Any] | None:
        """Teacher labels of the latest snapshot (never fed to a student)."""
        return None if self.latest is None else self.latest.privileged
