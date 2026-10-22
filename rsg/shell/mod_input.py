"""Background input through the rsg-practice mod (TRAINING / VALIDATION only; never a ruleset run).

The PixelBody normally injects OS events (Quartz), which macOS delivers only to the frontmost
application, so the game must hold focus. In the background-input mode the agent still
perceives only rendered pixels (:class:`~rsg.shell.window_capture.WindowImageGrabber`: the game
window's own image, also while it is covered), but its key, button and mouse events go to the
practice mod over the oracle socket (``input.*`` ops, ``mods/rsg-practice/PROTOCOL.md``
section 14) and are applied inside the client through the vanilla input handlers. Minecraft
then keeps playing while the operator works in another application.

:class:`ModInputBackend` (an :class:`~rsg.shell.input.InputBackend`)
    A :class:`~rsg.core.ruleset.PrivilegedAdapter` that needs a ``Channel.INPUT_MOD`` token
    (granted to TRAINING / TRAINER and VALIDATION / VALIDATOR only, so a ruleset AGENT can never
    build one). It maps the shell's physical key names to GLFW key codes, posts every press,
    release and motion as one ``input.events`` request without waiting (order is the socket's
    order), keeps the lease alive with ``input.heartbeat`` every ``heartbeat_s`` (listing the keys
    it holds: the mod releases any it no longer lists), and latches the first error response
    (``suspended``, ``not_engaged``, ``denied``, a lost session) as a fault. ``release_to_target``
    is ``input.release_all``. The mod itself releases everything when the session closes, the
    heartbeat lapses, the gate is lost, the game window gains focus or a real key / click
    reaches the focused window.

:class:`ModInputGuard` (the controller's focus guard in this mode)
    Fails while the backend is not engaged or has a fault, when the mod has not acknowledged
    anything for ``ack_max_age_s``, when the client renders under ``min_fps`` for ``low_fps_s``
    (App Nap / occlusion) or stopped rendering, and when the window is no longer on screen
    (minimized, another Space). :class:`~rsg.shell.input.InputController` then releases every
    held key and raises ``FocusLost`` exactly as for a focus loss.

The transport is duck-typed (``connect``, ``call(op, args)``, ``post(op, args) -> Future``,
``connected``, ``close``): :class:`rsg.practice.PracticeOracleClient` in a run, a fake in tests.
This module imports nothing from ``rsg.practice``.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import sys
import threading
import time
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from rsg.core.availability import untested
from rsg.core.errors import NotConfigured
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter

from .errors import FocusLost
from .input import FocusStatus
from .keys import MOUSE_BUTTONS, is_mouse

log = logging.getLogger(__name__)

COMPONENT = "shell.mod_input"

GLFW_KEYCODES: dict[str, int] = {
    **{chr(c): 65 + i for i, c in enumerate(range(ord("a"), ord("z") + 1))},
    **{str(d): 48 + d for d in range(10)},
    "space": 32, "apostrophe": 39, "comma": 44, "minus": 45, "period": 46, "slash": 47,
    "semicolon": 59, "equal": 61, "left.bracket": 91, "backslash": 92, "right.bracket": 93, "grave.accent": 96,
    "escape": 256, "enter": 257, "tab": 258, "backspace": 259,
    "right": 262, "left": 263, "down": 264, "up": 265, "caps.lock": 280,
    **{f"f{i}": 289 + i for i in range(1, 13)},
    "left.shift": 340, "left.control": 341, "left.alt": 342, "left.win": 343,
    "right.shift": 344, "right.control": 345, "right.alt": 346, "right.win": 347,
}  # fmt: skip
"""GLFW key codes (``GLFW_KEY_*``, US layout) of every physical key name in :mod:`rsg.shell.keys`."""

MOUSE_GLFW: dict[str, int] = {"mouse.left": 0, "mouse.right": 1, "mouse.middle": 2}
"""GLFW mouse button numbers."""

DEFAULT_HEARTBEAT_S = 0.15
DEFAULT_HEARTBEAT_TIMEOUT_MS = 5000
"""The mod releases every held key when no heartbeat arrives for this long. 500 ms released held
attack mid-log under load (live 2026-10-08, two instances: 12 lapses per attempt, a log left unbroken
after 59 s); 2 s still lapsed 2-5 times per attempt on this memory-starved Mac (live 2026-10-15, swap
nearly full: a scan failed, input was suspended mid-mine); 5 s is the mod's maximum and still releases
within seconds if the agent process dies."""
OPERATOR_REASONS = ("operator_focus", "operator_input")
"""Suspension reasons that mean the operator took the game window (focus / a real key or click)."""

RECOVERABLE_REASONS = ("heartbeat_timeout", "busy", "apply_error", "controller_error")
"""Faults the keepalive recovers from by itself (re-engage), once the guard has reported them, so
the InputController has released its own held-key state first. ``apply_error`` /
``controller_error``: a vanilla handler (or the mod's render hook) threw; the mod suspended and
released every key, so starting again from nothing held is safe. Operator suspensions wait for the
operator's resume; gate losses (world unloaded, dev_mode off, sentinel) are never recovered."""

KNOWN_REASONS = OPERATOR_REASONS + RECOVERABLE_REASONS + ("session_closed", "world_unloaded", "re-engage", "client", "killed")


class ModInputTransport(Protocol):
    @property
    def connected(self) -> bool: ...

    async def connect(self) -> Any: ...

    async def call(self, op: str, args: Mapping[str, Any] | None = None, /) -> Any: ...

    def post(self, op: str, args: Mapping[str, Any] | None = None) -> "asyncio.Future[Any]": ...

    async def close(self) -> None: ...


def glfw_key(key: str) -> int:
    try:
        return GLFW_KEYCODES[key]
    except KeyError:
        raise NotConfigured(COMPONENT, f"no GLFW key code for {key!r}") from None


def glfw_button(button: str) -> int:
    try:
        return MOUSE_GLFW[button]
    except KeyError:
        raise NotConfigured(COMPONENT, f"no GLFW mouse button for {button!r}") from None


def _code_of(exc: BaseException) -> str:
    return str(getattr(exc, "code", None) or type(exc).__name__)


@untested("exercised against fakes only; never against a live rsg-practice build with remote_input enabled")
class ModInputBackend(PrivilegedAdapter):
    """InputBackend over the practice mod's ``input.*`` ops (see the module docstring)."""

    REQUIRED_CHANNELS = (Channel.INPUT_MOD,)

    name = "mod"
    input_path = "mod"
    supports_relative_motion = True  # look counts go through Mouse#updateMouse's own arithmetic
    tags_events = True  # no OS events exist: nothing for the operator daemon to tell apart

    def __init__(
        self,
        *tokens: CapabilityToken,
        transport: ModInputTransport,
        window: Any = None,
        heartbeat_s: float = DEFAULT_HEARTBEAT_S,
        heartbeat_timeout_ms: int = DEFAULT_HEARTBEAT_TIMEOUT_MS,
        on_operator_suspend: Callable[[str], Any] | None = None,
        close_transport: bool = False,
        auto_reengage: bool = True,
        recover_backoff_s: float = 1.0,
        wall: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        super().__init__(*tokens)
        if not 250 <= int(heartbeat_timeout_ms) <= 5000:
            raise ValueError("heartbeat_timeout_ms must be in [250, 5000]")
        if not 0 < heartbeat_s < heartbeat_timeout_ms / 1000.0 / 2:
            raise ValueError("heartbeat_s must be positive and under half the heartbeat timeout")
        self.transport = transport
        self.window = window
        self.heartbeat_s = float(heartbeat_s)
        self.heartbeat_timeout_ms = int(heartbeat_timeout_ms)
        self.on_operator_suspend = on_operator_suspend
        self.close_transport = close_transport
        self.auto_reengage = auto_reengage
        self.recover_backoff_s = recover_backoff_s
        self._wall = wall
        self._sleep = sleep
        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lease: str | None = None
        self._fault: str | None = None
        self._fault_reason: str | None = None
        self._fault_reported = False
        self._last_recover: float | None = None
        self.recoveries = 0
        self._keys: set[int] = set()
        self._buttons: set[int] = set()
        self._seq = itertools.count(1)
        self._keepalive: asyncio.Task[Any] | None = None
        self._remove_listener: Callable[[], Any] | None = None
        self.last_ack: float | None = None
        self.status: dict[str, Any] = {}
        self.engage_info: dict[str, Any] = {}
        self.posted = 0
        self.errors: list[str] = []
        self._last_post: "asyncio.Future[Any] | None" = None

    # -- state ---------------------------------------------------------------------------------------------
    @property
    def engaged(self) -> bool:
        return self._lease is not None

    @property
    def fault(self) -> str | None:
        return self._fault

    @property
    def held_codes(self) -> tuple[list[int], list[int]]:
        with self._lock:
            return sorted(self._keys), sorted(self._buttons)

    def bind_window(self, window: Any) -> None:
        self.window = window

    @property
    def fault_reason(self) -> str | None:
        return self._fault_reason

    def note_fault_reported(self) -> None:
        """The guard reported the fault (the controller released its held keys): recovery may start."""
        self._fault_reported = True

    def _latch(self, why: str, reason: str | None = None) -> None:
        with self._lock:
            if self._fault is None:
                self._fault = why
                self._fault_reason = reason
                self._fault_reported = False
                log.warning("mod input fault: %s", why)
            self.errors.append(why)
            del self.errors[:-20]

    # -- lifecycle -------------------------------------------------------------------------------------------
    async def start_input(self) -> None:
        """Connect (if needed), engage and start the keepalive. Called by ``PixelBody.start``."""
        self._loop = asyncio.get_running_loop()
        if not self.transport.connected:
            await self.transport.connect()
        await self._subscribe()
        await self.engage()
        if self._keepalive is None or self._keepalive.done():
            self._keepalive = self._loop.create_task(self._keepalive_loop(), name="mod_input.heartbeat")

    async def _subscribe(self) -> None:
        add = getattr(self.transport, "add_listener", None)
        sub = getattr(self.transport, "subscribe", None)
        if add is None or sub is None or self._remove_listener is not None:
            return
        self._remove_listener = add("input", self._on_push)
        try:
            await sub(["input"], queue=False)
        except Exception as exc:  # noqa: BLE001 - pushes are a fast path; the heartbeat also sees suspensions
            log.warning("mod input: subscribing to the input channel failed: %s", exc)

    def _on_push(self, msg: Mapping[str, Any]) -> None:
        kind = msg.get("kind")
        if kind in ("suspended", "disengaged") and self._lease is not None:
            sess = msg.get("session")
            mine = getattr(self.transport, "session_id", None)
            if sess is not None and mine is not None and sess != mine:
                return
            reason = str(msg.get("reason") or kind)
            self._suspended(reason)

    def _suspended(self, reason: str) -> None:
        self._latch(f"remote input {reason}", reason)
        with self._lock:
            self._keys.clear()
            self._buttons.clear()
        if reason in OPERATOR_REASONS and self.on_operator_suspend is not None:
            try:
                self.on_operator_suspend(reason)
            except Exception:  # noqa: BLE001
                log.exception("on_operator_suspend failed")

    async def engage(self) -> dict[str, Any]:
        """Take (or re-take) the lease; clears a latched fault. The mod releases what it held."""
        self._loop = asyncio.get_running_loop()
        r = await self.transport.call("input.engage", {"heartbeat_timeout_ms": self.heartbeat_timeout_ms, "client": "rsg.shell.mod_input"})
        if not isinstance(r, Mapping) or not isinstance(r.get("lease"), str):
            raise NotConfigured(COMPONENT, f"input.engage returned no lease: {r!r}")
        with self._lock:
            self._lease = str(r["lease"])
            self._fault = None
            self._fault_reason = None
            self._fault_reported = False
            self._keys.clear()
            self._buttons.clear()
        self.engage_info = dict(r)
        self.status = {"phase": "engaged", "fps": r.get("fps"), "focused": r.get("focused"), "frame": r.get("frame")}
        self.last_ack = self._wall()
        if r.get("smooth_camera"):
            log.warning("mod input: the client has smooth camera on; look events will be refused")
        return dict(r)

    async def reengage(self) -> bool:
        """Engage again after a suspension (operator resume); True when engaged without a fault."""
        if self._lease is not None and self._fault is None:
            return True
        if self._fault_reason == "killed":
            return False  # the kill switch is final for this process
        await self.engage()
        return True

    async def stop_input(self) -> None:
        """Stop the keepalive, release everything and end the engagement (never raises)."""
        task, self._keepalive = self._keepalive, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        lease, self._lease = self._lease, None
        with self._lock:
            self._keys.clear()
            self._buttons.clear()
        if lease is not None and self.transport.connected:
            for op, args in (("input.release_all", {"lease": lease, "reason": "stop"}), ("input.disengage", {"lease": lease})):
                try:
                    await asyncio.wait_for(self.transport.call(op, args), 2.0)
                except Exception as exc:  # noqa: BLE001 - the mod releases on session close anyway
                    log.warning("mod input: %s at stop failed: %s", op, exc)
        if self._remove_listener is not None:
            try:
                self._remove_listener()
            finally:
                self._remove_listener = None
        if self.close_transport:
            try:
                await self.transport.close()
            except Exception:  # noqa: BLE001
                pass

    async def _keepalive_loop(self) -> None:
        while True:
            await self._sleep(self.heartbeat_s)
            if self._lease is None:
                continue
            if self._fault is not None:
                await self._maybe_recover()
                continue
            try:
                fut = self._post("input.heartbeat", self._heartbeat_args)
                r = await fut
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - latched; the guard fails the next batch
                self._on_error("input.heartbeat", exc)
                continue
            if isinstance(r, Mapping):
                self.status = dict(r)
                self.last_ack = self._wall()
                phase = r.get("phase")
                if phase != "engaged" and self._fault is None:
                    self._suspended(str(r.get("reason") or phase))

    async def _maybe_recover(self) -> None:
        """Re-engage after a recoverable fault, once reported by the guard, at most every ``recover_backoff_s``."""
        if not self.auto_reengage or not self._fault_reported or self._fault_reason not in RECOVERABLE_REASONS:
            return
        now = self._wall()
        if self._last_recover is not None and now - self._last_recover < self.recover_backoff_s:
            return
        self._last_recover = now
        why = self._fault
        try:
            await self.engage()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - stays faulted; tried again after the backoff
            self.errors.append(f"re-engage failed: {_code_of(exc)}: {exc}")
            return
        self.recoveries += 1
        log.warning("mod input: re-engaged after %s", why)

    def _heartbeat_args(self) -> dict[str, Any]:
        keys, buttons = self.held_codes
        return {"lease": self._lease, "held": keys, "held_buttons": buttons}

    # -- sending ---------------------------------------------------------------------------------------------
    def _on_error(self, op: str, exc: BaseException) -> None:
        code = _code_of(exc)
        msg = str(exc)
        reason = code
        if code == "suspended":
            reason = next((r for r in KNOWN_REASONS if r in msg), "suspended")
        self._latch(f"{op}: {code}: {exc}", reason)
        if reason in OPERATOR_REASONS:
            self._suspended(reason)

    def _post(self, op: str, args: Mapping[str, Any] | Callable[[], Mapping[str, Any]]) -> "asyncio.Future[Any]":
        """Post on the loop thread (args built at write time when callable). Raises when it cannot be sent."""
        a = args() if callable(args) else args
        fut = self.transport.post(op, a)
        self.posted += 1
        self._last_post = fut

        def done(f: "asyncio.Future[Any]") -> None:
            if f.cancelled():
                return
            exc = f.exception()
            if exc is not None:
                self._on_error(op, exc)
            else:
                self.last_ack = self._wall()

        fut.add_done_callback(done)
        return fut

    async def flush(self, timeout_s: float = 1.0) -> float:
        """Wait until the mod has acknowledged every request posted so far, and return the wall
        clock (``time.time()``, the clock of the frame headers' ``wall_ms``) at that moment.

        An acknowledged ``input.events`` is queued for the render thread, which applies it at the
        head of the next frame it renders: every frame whose rendering started after the returned
        time shows it (a look event: the new facing). The instant survey sweep
        (:mod:`rsg.bodies.pixel.sweep`) grabs the first such frame instead of sleeping a settle
        time per turn. An error response is latched as usual (the next event raises FocusLost)."""
        fut = self._last_post
        if fut is not None and not fut.done():
            try:
                await asyncio.wait_for(asyncio.shield(fut), timeout_s)
            except Exception:  # noqa: BLE001 - a failed post is latched by its done callback
                pass
        return time.time()

    def _dispatch(self, op: str, args: Mapping[str, Any] | Callable[[], Mapping[str, Any]]) -> None:
        """Send from any thread: inline on the loop thread, else scheduled onto it (kill switch)."""
        loop = self._loop
        if loop is None:
            raise FocusLost("remote input is not started (no event loop)")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            try:
                self._post(op, args)
            except Exception as exc:
                self._on_error(op, exc)
                raise FocusLost(f"remote input: {op} could not be sent: {exc}") from exc
            return

        def later() -> None:
            try:
                self._post(op, args)
            except Exception as exc:  # noqa: BLE001
                self._on_error(op, exc)

        loop.call_soon_threadsafe(later)

    def _events(self, events: Sequence[Mapping[str, Any]]) -> None:
        lease = self._lease
        if lease is None:
            raise FocusLost("remote input is not engaged")
        if self._fault is not None:
            raise FocusLost(f"remote input fault: {self._fault}")
        self._dispatch("input.events", {"lease": lease, "seq": next(self._seq), "events": list(events)})

    # -- InputBackend -------------------------------------------------------------------------------------------
    def key_down(self, key: str) -> None:
        code = glfw_key(key)
        with self._lock:
            self._events([{"t": "key", "code": code, "action": "down"}])
            self._keys.add(code)

    def key_up(self, key: str) -> None:
        code = glfw_key(key)
        with self._lock:
            self._keys.discard(code)
            self._events([{"t": "key", "code": code, "action": "up"}])

    def mouse_down(self, button: str) -> None:
        b = glfw_button(button)
        with self._lock:
            self._events([{"t": "button", "button": b, "action": "down"}])
            self._buttons.add(b)

    def mouse_up(self, button: str) -> None:
        b = glfw_button(button)
        with self._lock:
            self._buttons.discard(b)
            self._events([{"t": "button", "button": b, "action": "up"}])

    def move_relative(self, dx: int, dy: int) -> None:
        self._events([{"t": "look", "dx": int(dx), "dy": int(dy)}])

    def to_window_points(self, x_pt: float, y_pt: float) -> tuple[float, float]:
        """Global screen points -> the window's content points (GLFW cursor coordinates)."""
        if self.window is None:
            raise NotConfigured(COMPONENT, "a GUI cursor move needs the game window (bind_window)")
        cx, cy, w, h = self.window.geometry().content_pt
        lx, ly = float(x_pt) - cx, float(y_pt) - cy
        if not (0.0 <= lx < w and 0.0 <= ly < h):
            raise ValueError(f"cursor point ({x_pt:.1f}, {y_pt:.1f}) is outside the game window's content {self.window.geometry().content_pt}")
        return lx, ly

    def move_to(self, x_pt: float, y_pt: float) -> None:
        lx, ly = self.to_window_points(x_pt, y_pt)
        self._events([{"t": "cursor", "x": lx, "y": ly}])

    def on_kill(self, reason: str) -> None:
        """The operator kill switch (``InputController.kill``, any thread; never raises): latch a
        fault that is never recovered, release everything and end the engagement, so the mod is back
        to vanilla input even if this process's held-key view was wrong."""
        self._latch(f"killed: {reason}", "killed")
        lease = self._lease
        with self._lock:
            self._keys.clear()
            self._buttons.clear()
        if lease is None or self._loop is None:
            return
        self._lease = None  # the keepalive stops; nothing is re-engaged automatically
        for op, args in (("input.release_all", {"lease": lease, "reason": "kill_switch"}), ("input.disengage", {"lease": lease})):
            try:
                self._dispatch(op, args)
            except Exception:  # noqa: BLE001 - the mod also releases on heartbeat lapse / session close
                pass

    def release_to_target(self, keys: Sequence[str]) -> bool:
        """Release everything through the mod (``input.release_all``); the window need not have focus."""
        with self._lock:
            for k in keys:
                if is_mouse(k):
                    self._buttons.discard(MOUSE_GLFW.get(k, -1))
                else:
                    self._keys.discard(GLFW_KEYCODES.get(k, -1))
        if self._lease is None or self._loop is None:
            return False
        try:
            self._dispatch("input.release_all", {"lease": self._lease, "reason": "release_to_target"})
        except Exception:  # noqa: BLE001 - the release path never raises
            return False
        return True


class ModInputGuard:
    """The focus guard of the background-input mode (``check() -> FocusStatus``; see the module docstring)."""

    def __init__(
        self,
        backend: ModInputBackend,
        window: Any = None,
        *,
        min_fps: float | None = None,
        low_fps_s: float = 2.0,
        ack_max_age_s: float = 1.0,
        max_frame_age_ms: float = 1000.0,
        window_check_s: float = 1.0,
        wall: Callable[[], float] = time.monotonic,
    ) -> None:
        self.backend = backend
        self.window = window
        # a covered window's client is throttled by macOS (App Nap, occlusion); elsewhere a low rate is the machine's
        # own (the cloud machine's software renderer runs at ~18 fps, 2026-10-22) and a stalled client is still caught
        # by ``max_frame_age_ms``
        self.min_fps = (20.0 if sys.platform == "darwin" else 0.0) if min_fps is None else min_fps
        self.low_fps_s = low_fps_s
        self.ack_max_age_s = ack_max_age_s
        self.max_frame_age_ms = max_frame_age_ms
        self.window_check_s = window_check_s
        self._wall = wall
        self._low_since: float | None = None
        self._window_checked: float | None = None
        self._window_ok: FocusStatus = FocusStatus(True)

    def _window_status(self, now: float) -> FocusStatus:
        if self.window is None:
            return FocusStatus(True)
        if self._window_checked is not None and now - self._window_checked < self.window_check_s:
            return self._window_ok
        self._window_checked = now
        if not getattr(self.window, "located", True):
            st = FocusStatus(False, "game window not located")
        else:
            cur = self.window.current()
            if cur is None or not cur.on_screen:
                st = FocusStatus(False, "the game window is not on screen (minimized, closed, or on another Space); keep a corner of it visible on this Space")
            else:
                st = FocusStatus(True)
        self._window_ok = st
        return st

    def check(self) -> FocusStatus:
        b = self.backend
        now = self._wall()
        if b.fault is not None:
            b.note_fault_reported()
            return FocusStatus(False, f"remote input: {b.fault}")
        if not b.engaged:
            return FocusStatus(False, "remote input is not engaged")
        if b.last_ack is None or now - b.last_ack > self.ack_max_age_s:
            age = None if b.last_ack is None else now - b.last_ack
            return FocusStatus(False, f"no acknowledgement from the practice mod for {age if age is None else round(age, 2)} s")
        st = b.status
        frame_age = st.get("last_frame_age_ms")
        if isinstance(frame_age, (int, float)) and frame_age > self.max_frame_age_ms:
            return FocusStatus(False, f"the client has not rendered a frame for {frame_age:.0f} ms (App Nap or a stalled client)")
        fps = st.get("fps")
        if isinstance(fps, (int, float)) and fps > 0:
            if fps < self.min_fps:
                if self._low_since is None:
                    self._low_since = now
                elif now - self._low_since >= self.low_fps_s:
                    return FocusStatus(False, f"the client renders at {fps:.0f} fps (< {self.min_fps:.0f}) while covered; keep part of the window visible, vsync off")
            else:
                self._low_since = None
        return self._window_status(now)


__all__ = [
    "DEFAULT_HEARTBEAT_S",
    "GLFW_KEYCODES",
    "MOUSE_BUTTONS",
    "MOUSE_GLFW",
    "ModInputBackend",
    "ModInputGuard",
    "ModInputTransport",
    "OPERATOR_REASONS",
    "RECOVERABLE_REASONS",
    "glfw_button",
    "glfw_key",
]
