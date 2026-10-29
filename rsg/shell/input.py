"""Keyboard and mouse injection into the verified game window, with its safety layer.

Backends
    :class:`QuartzBackend` posts CGEvents (keyboard events with modifier flags, mouse buttons,
    relative mouse motion through the ``kCGMouseEventDeltaX/Y`` fields that a captured cursor
    reads, and absolute cursor moves for GUI work). :class:`PynputBackend` is the fallback
    (keyboard and GUI cursor; its relative motion carries no delta fields, so camera turns
    need Quartz). :func:`make_backend` picks one; both are written against the real APIs and
    marked untested until run on a machine with the Accessibility permission.

:class:`InputController` (everything the PixelBody sends goes through it)
    * **Event batches.** ``async with controller.batch(name) as b:`` checks focus BEFORE the
      batch (:class:`FocusGuard`: the frontmost application is the game's process and its
      frontmost window is the verified game window). A lost focus releases every held key
      and raises :class:`~rsg.shell.errors.FocusLost`. Any exception (including
      cancellation) inside a batch releases every held key and re-raises.
    * **Holds** are tracked per physical key with the time they were last asserted. Re-asserting a
      held key refreshes it without sending an event. Sleeps inside a batch are sliced and
      re-check the kill switch, focus and the max-hold limit each slice.
    * **Max key hold.** A key nobody re-asserted within ``input.max_key_hold_s`` is released by the
      watchdog (:meth:`InputController.enforce_max_hold`, also run by :meth:`run_watchdog`).
    * **Denylist.** Every press is checked against :class:`~rsg.shell.keys.PhysicalDenylist` with
      the keys currently held; Escape needs a reservation issued by THIS controller
      (:meth:`InputController.issue_reservation`): one for the pause actuator and one for the
      screen-close path, each issued once, at body construction. A token is an unforgeable
      capability object (identity-checked against the controller's private set), so code that
      can import this module still cannot press Escape.
    * **Kill.** :meth:`InputController.kill` (operator kill switch, thread-safe) releases every key
      and refuses all further input in this process (:class:`~rsg.shell.errors.InputKilled`).
    * **Latency.** The time spent inside backend calls of each batch is recorded as
      :data:`~rsg.core.latency.Layer.INPUT_INJECTION`.

Releasing when focus is lost: posting key-ups into the HID stream would reach whichever
application now has focus, so they are posted to the game's process only
(``release_to_target``, Quartz ``CGEventPostToPid`` to ``target_pid``, which the PixelBody
sets from the located window) or not at all; GLFW itself releases every key and button of a
window that loses focus. A focus probe that raises counts as "focus lost" everywhere: the
release paths never raise and never forget a key without having tried to release it.

Camera turns need relative motion WITH the ``kCGMouseEventDeltaX/Y`` fields (a captured GLFW
cursor reads only those). Backends declare ``supports_relative_motion``; the pynput fallback
does not, its ``move_relative`` raises ``NotConfigured`` (never a silent no-op turn), and ruleset
builds refuse the fallback altogether (:func:`make_backend` with ``allow_fallback=False``).
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol, Sequence, runtime_checkable

from rsg.core.availability import untested
from rsg.core.errors import InputDenied, NotConfigured
from rsg.core.latency import Layer, LatencyMonitor

from .errors import FocusLost, InputKilled
from .events import InputAborted, InputRefused, KeyHoldWatchdog
from .keys import MAC_KEYCODES, MOUSE_BUTTONS, ChordPlan, PhysicalDenylist, is_mouse
from .macos import appkit, is_macos, quartz
from .operator_pause import SYNTHETIC_EVENT_TAG, OperatorPaused
from .window import GameWindow

COMPONENT = "shell.input"

RESERVATION_HOLDERS: frozenset[str] = frozenset({"pause", "screen_close"})
"""The only holders an Escape reservation is issued to (each once per controller)."""


class Reservation:
    """An Escape reservation issued by one :class:`InputController` (identity is the capability)."""

    __slots__ = ("holder",)

    def __init__(self, holder: str) -> None:
        self.holder = holder

    def __repr__(self) -> str:
        return f"Reservation({self.holder!r})"


# ------------------------------------------------------------------------------------------------------------
# backends


@runtime_checkable
class InputBackend(Protocol):
    name: str

    def key_down(self, key: str) -> None: ...

    def key_up(self, key: str) -> None: ...

    def mouse_down(self, button: str) -> None: ...

    def mouse_up(self, button: str) -> None: ...

    def move_relative(self, dx: int, dy: int) -> None: ...

    def move_to(self, x_pt: float, y_pt: float) -> None: ...


@untested("needs macOS with the Accessibility permission and a focused 1.16.1 client")
class QuartzBackend:
    """CGEvent injection (HID event tap)."""

    name = "quartz"

    _FLAG_ATTR = {
        "left.shift": "kCGEventFlagMaskShift",
        "right.shift": "kCGEventFlagMaskShift",
        "left.control": "kCGEventFlagMaskControl",
        "right.control": "kCGEventFlagMaskControl",
        "left.alt": "kCGEventFlagMaskAlternate",
        "right.alt": "kCGEventFlagMaskAlternate",
        "left.win": "kCGEventFlagMaskCommand",
        "right.win": "kCGEventFlagMaskCommand",
    }

    supports_relative_motion = True
    tags_events = True  # kCGEventSourceUserData = SYNTHETIC_EVENT_TAG (the operator daemon ignores tagged events)

    def __init__(self, target_pid: int | None = None) -> None:
        self.q = quartz(COMPONENT)
        self.target_pid = target_pid
        self._source = self.q.CGEventSourceCreate(self.q.kCGEventSourceStateHIDSystemState)
        self._mods: set[str] = set()
        self._buttons: set[str] = set()

    def _flags(self) -> int:
        f = 0
        for m in self._mods:
            f |= int(getattr(self.q, self._FLAG_ATTR[m]))
        return f

    def _post(self, ev: Any, *, to_target: bool = False) -> None:
        # tag every event as ours: the operator daemon's auto-pause reads this field to ignore it
        self.q.CGEventSetIntegerValueField(ev, self.q.kCGEventSourceUserData, SYNTHETIC_EVENT_TAG)
        if to_target and self.target_pid is not None:
            self.q.CGEventPostToPid(self.target_pid, ev)
        else:
            self.q.CGEventPost(self.q.kCGHIDEventTap, ev)

    def _key(self, key: str, down: bool, *, to_target: bool = False) -> None:
        code = MAC_KEYCODES[key]
        if key in self._FLAG_ATTR:
            (self._mods.add if down else self._mods.discard)(key)
        ev = self.q.CGEventCreateKeyboardEvent(self._source, code, down)
        self.q.CGEventSetFlags(ev, self._flags())
        self._post(ev, to_target=to_target)

    def key_down(self, key: str) -> None:
        self._key(key, True)

    def key_up(self, key: str) -> None:
        self._key(key, False)

    def _location(self) -> Any:
        return self.q.CGEventGetLocation(self.q.CGEventCreate(None))

    def _button(self, button: str, down: bool, *, to_target: bool = False) -> None:
        q = self.q
        kinds = {
            "mouse.left": (q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft),
            "mouse.right": (q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGMouseButtonRight),
            "mouse.middle": (q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGMouseButtonCenter),
        }
        down_t, up_t, btn = kinds[button]
        ev = q.CGEventCreateMouseEvent(self._source, down_t if down else up_t, self._location(), btn)
        q.CGEventSetFlags(ev, self._flags())
        (self._buttons.add if down else self._buttons.discard)(button)
        self._post(ev, to_target=to_target)

    def mouse_down(self, button: str) -> None:
        self._button(button, True)

    def mouse_up(self, button: str) -> None:
        self._button(button, False)

    def _motion_type(self) -> tuple[Any, Any]:
        q = self.q
        if "mouse.left" in self._buttons:
            return q.kCGEventLeftMouseDragged, q.kCGMouseButtonLeft
        if "mouse.right" in self._buttons:
            return q.kCGEventRightMouseDragged, q.kCGMouseButtonRight
        return q.kCGEventMouseMoved, q.kCGMouseButtonLeft

    def move_relative(self, dx: int, dy: int) -> None:
        q = self.q
        kind, btn = self._motion_type()
        ev = q.CGEventCreateMouseEvent(self._source, kind, self._location(), btn)
        q.CGEventSetIntegerValueField(ev, q.kCGMouseEventDeltaX, int(dx))
        q.CGEventSetIntegerValueField(ev, q.kCGMouseEventDeltaY, int(dy))
        self._post(ev)

    def move_to(self, x_pt: float, y_pt: float) -> None:
        q = self.q
        kind, btn = self._motion_type()
        ev = q.CGEventCreateMouseEvent(self._source, kind, (float(x_pt), float(y_pt)), btn)
        self._post(ev)

    def release_to_target(self, keys: Sequence[str]) -> bool:
        """Post key / button ups to the game process only (focus may be elsewhere)."""
        if self.target_pid is None:
            return False
        for k in keys:
            if is_mouse(k):
                self._button(k, False, to_target=True)
            else:
                self._key(k, False, to_target=True)
        return True


@untested("needs macOS with the Accessibility permission; relative motion carries no delta fields")
class PynputBackend:
    """pynput fallback: keyboard and GUI cursor work. Camera turns need :class:`QuartzBackend`."""

    name = "pynput"
    supports_relative_motion = False
    tags_events = False  # pynput posts untagged events: sessions announce an injection window instead

    def __init__(self) -> None:
        from pynput import keyboard, mouse  # lazy: platform listeners load on import

        self._kb_mod = keyboard
        self._mouse_mod = mouse
        self.kb = keyboard.Controller()
        self.mouse = mouse.Controller()

    def _keycode(self, key: str) -> Any:
        if is_macos():
            return self._kb_mod.KeyCode.from_vk(MAC_KEYCODES[key])
        special = {
            "space": "space", "escape": "esc", "enter": "enter", "tab": "tab", "backspace": "backspace",
            "left.shift": "shift_l", "right.shift": "shift_r", "left.control": "ctrl_l", "right.control": "ctrl_r",
            "left.alt": "alt_l", "right.alt": "alt_r", "left.win": "cmd_l", "right.win": "cmd_r",
            "up": "up", "down": "down", "left": "left", "right": "right", "caps.lock": "caps_lock",
        }  # fmt: skip
        if key in special:
            return getattr(self._kb_mod.Key, special[key])
        if key.startswith("f") and key[1:].isdigit():
            return getattr(self._kb_mod.Key, key)
        chars = {"slash": "/", "minus": "-", "equal": "=", "comma": ",", "period": ".", "semicolon": ";", "apostrophe": "'",
                 "left.bracket": "[", "right.bracket": "]", "backslash": "\\", "grave.accent": "`"}  # fmt: skip
        return self._kb_mod.KeyCode.from_char(chars.get(key, key))

    def _btn(self, button: str) -> Any:
        return {"mouse.left": self._mouse_mod.Button.left, "mouse.right": self._mouse_mod.Button.right, "mouse.middle": self._mouse_mod.Button.middle}[button]

    def key_down(self, key: str) -> None:
        self.kb.press(self._keycode(key))

    def key_up(self, key: str) -> None:
        self.kb.release(self._keycode(key))

    def mouse_down(self, button: str) -> None:
        self.mouse.press(self._btn(button))

    def mouse_up(self, button: str) -> None:
        self.mouse.release(self._btn(button))

    def move_relative(self, dx: int, dy: int) -> None:
        """Refused: a pynput move carries no delta fields, so a captured camera would not turn
        while the caller believed it had (a fabricated success)."""
        raise NotConfigured(COMPONENT, "camera turns need the Quartz backend (kCGMouseEventDeltaX/Y); pynput cannot turn the camera", doc="docs/ENABLING.md#os-permissions")

    def move_to(self, x_pt: float, y_pt: float) -> None:
        self.mouse.position = (float(x_pt), float(y_pt))


def make_backend(prefer: str = "quartz", *, target_pid: int | None = None, allow_fallback: bool = True) -> InputBackend:
    """Quartz when available, else (``allow_fallback``) pynput. NotConfigured when none can be loaded.

    Ruleset builds pass ``allow_fallback=False``: without Quartz the camera cannot turn.
    """
    errors: list[str] = []
    order = ["quartz", "pynput"] if prefer == "quartz" else ["pynput", "quartz"]
    if not allow_fallback:
        order = ["quartz"]
    for name in order:
        try:
            if name == "quartz":
                return QuartzBackend(target_pid=target_pid)
            return PynputBackend()
        except (NotConfigured, ImportError, AttributeError) as exc:
            errors.append(f"{name}: {exc}")
    raise NotConfigured(COMPONENT, "no input backend: run on macOS with pyobjc Quartz or pynput (" + "; ".join(errors) + ")", doc="docs/ENABLING.md#os-permissions")


# ------------------------------------------------------------------------------------------------------------
# focus


@runtime_checkable
class FocusProbe(Protocol):
    def frontmost_pid(self) -> int | None: ...

    def front_window_id(self, pid: int) -> int | None: ...


@untested("needs macOS (NSWorkspace, CGWindowList) and a running client")
class QuartzFocusProbe:
    """Frontmost application (NSWorkspace) and its frontmost layer-0 window (CGWindowList, front to back).

    NSWorkspace's ``frontmostApplication`` is cached per process and only refreshed when the
    run loop of the main thread turns (activation notifications). A long-running Python process
    with no Cocoa run loop therefore keeps reporting the application that was in front when it
    first asked, so a focus loss would go unnoticed. :meth:`frontmost_pid` turns the main run
    loop for ``pump_s`` first (live finding 2026-10-06; the ops toolbox's FreshFocusProbe).
    """

    def __init__(self, pump_s: float = 0.01) -> None:
        self.pump_s = pump_s

    def _pump(self) -> None:
        if self.pump_s <= 0:
            return
        ak = appkit(COMPONENT)
        try:
            if not ak.NSThread.isMainThread():
                return  # only the main run loop delivers the activation notifications
            ak.NSRunLoop.currentRunLoop().runUntilDate_(ak.NSDate.dateWithTimeIntervalSinceNow_(self.pump_s))
        except Exception:  # noqa: BLE001 - a failed pump leaves the (possibly stale) cached answer
            pass

    def frontmost_pid(self) -> int | None:
        self._pump()
        app = appkit(COMPONENT).NSWorkspace.sharedWorkspace().frontmostApplication()
        return None if app is None else int(app.processIdentifier())

    def front_window_id(self, pid: int) -> int | None:
        q = quartz(COMPONENT)
        infos = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID) or []
        for d in infos:
            if int(d.get(q.kCGWindowOwnerPID, -1)) == pid and int(d.get(q.kCGWindowLayer, 0)) == 0:
                return int(d.get(q.kCGWindowNumber, 0))
        return None


@dataclass(frozen=True)
class FocusStatus:
    ok: bool
    reason: str = ""


class FocusGuard:
    """Is the verified game window the frontmost window of the frontmost application?"""

    def __init__(self, probe: FocusProbe, window: GameWindow, *, require: bool = True) -> None:
        self.probe = probe
        self.window = window
        self.require = require

    def check(self) -> FocusStatus:
        if not self.require:
            return FocusStatus(True, "focus check disabled (input.require_focus = false)")
        if not self.window.located:
            return FocusStatus(False, "game window not located")
        g = self.window.geometry()
        pid = self.probe.frontmost_pid()
        if pid != g.window.owner_pid:
            return FocusStatus(False, f"frontmost process {pid} is not the game (pid {g.window.owner_pid})")
        wid = self.probe.front_window_id(pid)
        if wid != g.window.window_id:
            return FocusStatus(False, f"frontmost window {wid} is not the game window {g.window.window_id}")
        return FocusStatus(True)


# ------------------------------------------------------------------------------------------------------------
# controller


class InputController:
    """The only path from the PixelBody to the OS input stream."""

    def __init__(
        self,
        backend: InputBackend,
        *,
        denylist: PhysicalDenylist,
        focus: FocusGuard | None = None,
        max_hold_s: float = 10.0,
        latency: LatencyMonitor | None = None,
        publish: Callable[[Any], Any] | None = None,
        wall: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        poll_s: float = 0.05,
        max_relative_step: int = 400,
        operator_gate: Any = None,
    ) -> None:
        if max_hold_s <= 0:
            raise ValueError("max_hold_s must be positive")
        self.backend = backend
        self.denylist = denylist
        self.focus = focus
        self.max_hold_s = float(max_hold_s)
        self.latency = latency
        self._publish = publish
        self._wall = wall
        self._sleep = sleep
        self.poll_s = poll_s
        self.max_relative_step = max(1, int(max_relative_step))
        # rsg.live.lockstep.LockstepTicker while an attempt runs in lockstep: a batch's waits then pass exact game
        # ticks (the world stays frozen otherwise) instead of wall time with the world running
        self.ticker: Any = None
        self._held: dict[str, float] = {}
        self.pinned: set[str] = set()
        """Keys held for as long as they are pinned (the crouch of sneak mode): every batch sends their key-down again
        (a client that dropped the key, e.g. on a screen change, is re-synced), the max-hold watchdog and ``hold_only``
        leave them alone, and only the safety releases (operator pause, focus loss, kill, an exception) let go; the next
        batch presses them again (live 2026-10-14: crouch mode on, yet moves at walking speed and two falls)."""
        self._tokens: list[Reservation] = []  # issued Escape reservations (identity-checked)
        self._lock = threading.RLock()
        self._killed: str | None = None
        self.events_sent = 0
        self.watchdog_trips = 0
        self.aborts = 0
        self.cursor_pt: tuple[float, float] | None = None
        self.last_event_wall: float | None = None
        self.operator_gate = operator_gate
        """:class:`~rsg.shell.operator_pause.OperatorGate` (None: no operator pause). While it is
        closed every batch releases everything and waits, and a running batch aborts
        (``OperatorPaused``) before its next press or motion."""

    # -- pinned keys ------------------------------------------------------------------------------------
    def pin(self, key: str) -> None:
        """Hold ``key`` until :meth:`unpin`; the next batch presses it."""
        with self._lock:
            self.pinned.add(key)

    def unpin(self, key: str) -> None:
        """Stop holding ``key`` and release it now if it is down. Never raises."""
        with self._lock:
            self.pinned.discard(key)
            if key in self._held:
                try:
                    self._release_keys([key], self.focus_status().ok)
                finally:
                    self._held.pop(key, None)

    # -- operator pause ---------------------------------------------------------------------------------
    def operator_closed(self) -> bool:
        """The operator pause gate is closed for the current task (an unreadable gate counts as closed)."""
        gate = self.operator_gate
        if gate is None:
            return False
        try:
            return bool(gate.closed())
        except Exception:  # noqa: BLE001 - fail closed
            return True

    async def _operator_wait(self, batch: str) -> None:
        """Before a batch: while the operator pause is on, release every held key and button and
        wait (cancellable). The caller's focus check runs after the wait (focus is never assumed)."""
        gate = self.operator_gate
        if gate is None:
            return
        if self.operator_closed():
            self.release_all(f"operator pause before batch {batch}", batch=batch)
            if getattr(gate, "exempt_active", lambda: None)() is not None:
                # the coordinator's resume sequence, paused again: abort it (it never waits inside an exemption)
                raise OperatorPaused(f"operator pause before batch {batch} (during {gate.exempt_active()})")
            await gate.wait_open(cancel=lambda: self.killed)  # the kill switch ends the wait (InputKilled below)
            self._check_alive()
        self._note_injection()

    def _operator_check(self, batch: str) -> None:
        """Inside a batch, before a press or a motion: a pause that began mid-batch releases
        everything and aborts the batch."""
        if self.operator_closed():
            self.aborts += 1
            self.release_all(f"operator pause during batch {batch}", batch=batch)
            raise OperatorPaused(f"operator pause during batch {batch}")

    def _note_injection(self) -> None:
        gate = self.operator_gate
        note = getattr(gate, "note_injection", None)
        if note is not None:
            try:
                note(tags_events=bool(getattr(self.backend, "tags_events", False)))
            except Exception:  # noqa: BLE001 - the heartbeat never blocks input
                pass

    # -- state ------------------------------------------------------------------------------------------
    @property
    def held(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._held)

    @property
    def killed(self) -> bool:
        return self._killed is not None

    def _emit(self, event: Any) -> None:
        if self._publish is not None:
            try:
                self._publish(event)
            except Exception:  # logging must never block a release
                pass

    def _check_alive(self) -> None:
        if self._killed is not None:
            raise InputKilled(f"input is disabled: operator kill ({self._killed})")

    @property
    def supports_relative_motion(self) -> bool:
        """Whether the backend can turn a captured camera (delta fields on relative motion)."""
        return bool(getattr(self.backend, "supports_relative_motion", True))

    # -- Escape reservations -------------------------------------------------------------------------------
    def issue_reservation(self, holder: str) -> Reservation:
        """Issue the Escape reservation for ``holder`` ("pause" or "screen_close"), once per holder."""
        with self._lock:
            if holder not in RESERVATION_HOLDERS:
                raise InputDenied(f"{holder!r} may not hold the Escape reservation")
            if any(t.holder == holder for t in self._tokens):
                raise InputDenied(f"the {holder!r} Escape reservation was already issued")
            token = Reservation(holder)
            self._tokens.append(token)
            return token

    def _reservation_ok(self, reservation: object | None) -> bool:
        return reservation is not None and any(t is reservation for t in self._tokens)

    # -- focus ------------------------------------------------------------------------------------------
    def focus_status(self) -> FocusStatus:
        """The focus check; a probe that raises counts as focus lost (never raises)."""
        if self.focus is None:
            return FocusStatus(True)
        try:
            return self.focus.check()
        except Exception as exc:  # window-server hiccup, NSWorkspace error, ...
            return FocusStatus(False, f"focus probe failed: {type(exc).__name__}: {exc}")

    def _release_keys(self, keys: list[str], focused: bool) -> None:
        """Send ups for ``keys`` (focused) or post them to the game process only. Never raises."""
        if focused:
            for k in keys:
                try:
                    self._send_up(k)
                except Exception:  # keep releasing the rest
                    pass
            return
        target = getattr(self.backend, "release_to_target", None)
        if target is not None:
            try:
                target(keys)
            except Exception:
                pass

    # -- releases ---------------------------------------------------------------------------------------
    def _send_up(self, key: str) -> None:
        if is_mouse(key):
            self.backend.mouse_up(key)
        else:
            self.backend.key_up(key)
        self.events_sent += 1

    def release_all(self, reason: str = "release_all", *, focused: bool | None = None, batch: str | None = None,
                    keep_pinned: bool = False) -> list[str]:
        """Release every held key and button (reverse press order). Never raises.

        ``focused=False`` means the game may not have focus: ups go to the game process only
        (``release_to_target``) or are skipped (GLFW releases a window's keys on focus loss).
        ``keep_pinned`` (the motor's release between actions) leaves pinned keys held; the safety paths release them too.
        """
        with self._lock:
            keys = [k for k in list(self._held)[::-1] if not (keep_pinned and k in self.pinned)]
            if not keys:
                return []
            if focused is None:
                focused = self.focus_status().ok
            try:
                self._release_keys(keys, focused)
            finally:
                for k in keys:
                    self._held.pop(k, None)
        if reason != "release_all":
            self._emit(InputAborted(reason=reason, released=keys, batch=batch))
        return keys

    def kill(self, reason: str = "operator kill switch") -> list[str]:
        """Disable all further input in this process and release everything (thread-safe)."""
        with self._lock:
            self._killed = reason
            try:
                released = self.release_all(f"killed: {reason}")
            except Exception:  # release_all does not raise; belt and braces for the kill path
                released = []
        # A backend with its own engagement (rsg.shell.mod_input: the practice mod's remote input)
        # releases and ends it too, also when this controller believes nothing is held.
        hook = getattr(self.backend, "on_kill", None)
        if callable(hook):
            try:
                hook(reason)
            except Exception:  # noqa: BLE001 - the kill path never raises
                pass
        return released

    def refresh_held(self) -> None:
        """Re-assert every held key now (no input events): the caller still means to hold them. Under lockstep a long
        hold outlasts ``max_hold_s`` of wall time while only a few game seconds pass (live 2026-10-29: 200 ticks of a
        held attack took ~15 s; the watchdog let go ~140 ticks in and hand breaks of stone or cobblestone never ended)."""
        with self._lock:
            t = self._wall()
            for k in self._held:
                self._held[k] = t

    def enforce_max_hold(self, now: float | None = None) -> list[str]:
        """Release keys not re-asserted within ``max_hold_s``; returns the released keys."""
        t = self._wall() if now is None else now
        with self._lock:
            stale = [k for k, since in self._held.items() if t - since > self.max_hold_s and k not in self.pinned]
            if not stale:
                return []
            held_s = max(t - self._held[k] for k in stale)
            focused = self.focus_status().ok
            try:
                self._release_keys(stale, focused)
            finally:
                for k in stale:
                    self._held.pop(k, None)
            self.watchdog_trips += 1
        self._emit(KeyHoldWatchdog(keys=stale, held_s=held_s))
        return stale

    def check_focus(self, batch: str | None = None) -> None:
        """Raise FocusLost (after releasing every held key) unless the game window has focus."""
        if self.focus is None:
            return
        st = self.focus_status()
        if not st.ok:
            self.aborts += 1
            self.release_all(f"focus lost: {st.reason}", focused=False, batch=batch)
            raise FocusLost(st.reason)

    async def run_watchdog(self, interval_s: float = 0.25) -> None:
        """Background task: max-hold enforcement and focus loss while keys are held."""
        while True:
            await self._sleep(interval_s)
            try:
                self.enforce_max_hold()
                if self.held and self.operator_closed():  # keys held between batches (set_keys) when the pause began
                    self.aborts += 1
                    self.release_all("operator pause while keys were held")
                if self.held and self.focus is not None and not self.focus_status().ok:
                    self.aborts += 1
                    self.release_all("focus lost while keys were held", focused=False)
            except Exception:  # the watchdog must keep running
                pass

    # -- batches ----------------------------------------------------------------------------------------
    @asynccontextmanager
    async def batch(self, name: str, *, pins: bool = True) -> AsyncIterator["InputBatch"]:
        """One event batch: focus checked first; any exception releases every key. Pinned keys are pressed again first;
        ``pins=False`` (a click in a screen: the pinned crouch is left shift, which makes every click a shift-click)
        lets go of them for this batch instead, and the next batch presses them again."""
        self._check_alive()
        await self._operator_wait(name)
        self.check_focus(name)
        b = InputBatch(self, name)
        for k in sorted(self.pinned):
            if pins:
                b.reassert(k)
            else:
                b.release(k)
        try:
            yield b
        except BaseException as exc:
            if not isinstance(exc, (FocusLost, InputKilled)):
                self.aborts += 1
                self.release_all(f"exception in batch {name}: {type(exc).__name__}", batch=name)
            raise
        finally:
            if b.events and self.latency is not None:
                self.latency.record(Layer.INPUT_INJECTION, b.send_ms)


class InputBatch:
    """Events of one batch. Created only by :meth:`InputController.batch`."""

    def __init__(self, controller: InputController, name: str) -> None:
        self.c = controller
        self.name = name
        self.events = 0
        self.send_ms = 0.0

    def _timed(self, fn: Callable[[], None]) -> None:
        c = self.c
        with c._lock:
            c._check_alive()
            t0 = time.perf_counter()
            fn()
            self.send_ms += (time.perf_counter() - t0) * 1000.0
            self.events += 1
            c.events_sent += 1
            c.last_event_wall = c._wall()
        c._note_injection()

    def press(self, key: str, *, reservation: object | None = None) -> None:
        """Hold ``key`` (keyboard key or mouse button); re-asserting a held key only refreshes it."""
        c = self.c
        with c._lock:
            c._check_alive()
            c._operator_check(self.name)
            if key in c._held:
                c._held[key] = c._wall()
                return
            why = c.denylist.refusal(key, c._held, reserved_ok=c._reservation_ok(reservation))
            if why is not None:
                c._emit(InputRefused(key=key, reason=why))
                raise InputDenied(why)
            self._timed(lambda: c.backend.mouse_down(key) if is_mouse(key) else c.backend.key_down(key))
            c._held[key] = c._wall()

    def release(self, key: str) -> None:
        c = self.c
        with c._lock:
            if key not in c._held:
                return
            del c._held[key]
            self._timed(lambda: c.backend.mouse_up(key) if is_mouse(key) else c.backend.key_up(key))

    def tap(self, key: str, *, reservation: object | None = None) -> None:
        """Press and release ``key`` (a key that was already held is released afterwards)."""
        self.press(key, reservation=reservation)
        self.release(key)

    def hold_only(self, keys: frozenset[str] | set[str], managed: frozenset[str] | set[str]) -> None:
        """Make the held subset of ``managed`` exactly ``keys`` (releases first, then presses)."""
        for k in sorted(set(managed) - set(keys) - self.c.pinned):
            self.release(k)
        for k in sorted(keys):
            self.press(k)

    def reassert(self, key: str) -> None:
        """Send ``key``'s down event even if it is recorded as held (a pinned key the client may have dropped)."""
        c = self.c
        with c._lock:
            c._check_alive()
            c._operator_check(self.name)
            self._timed(lambda: c.backend.mouse_down(key) if is_mouse(key) else c.backend.key_down(key))
            c._held[key] = c._wall()

    def chord(self, plan: ChordPlan, *, reservation: object | None = None) -> None:
        """Hold the plan's keys, tap its key, release the holds in reverse order."""
        pressed: list[str] = []
        try:
            for k in plan.hold:
                if k not in self.c._held:
                    self.press(k)
                    pressed.append(k)
            self.tap(plan.tap, reservation=reservation)
        finally:
            for k in reversed(pressed):
                self.release(k)

    def move_relative(self, dx: int, dy: int) -> None:
        """Relative mouse motion in counts, split into steps of at most ``max_relative_step``.

        NotConfigured when the backend cannot turn a captured camera (no delta fields).
        """
        if not self.c.supports_relative_motion:
            raise NotConfigured(COMPONENT, f"the {getattr(self.c.backend, 'name', 'input')} backend cannot turn the camera (relative motion without delta fields); use Quartz")
        self.c._operator_check(self.name)
        dx, dy = int(dx), int(dy)
        step = self.c.max_relative_step
        while dx or dy:
            sx = max(-step, min(step, dx))
            sy = max(-step, min(step, dy))
            self._timed(lambda sx=sx, sy=sy: self.c.backend.move_relative(sx, sy))
            dx -= sx
            dy -= sy
        ticker = getattr(self.c, "ticker", None)
        if ticker is not None:
            ticker.turned = True  # the crosshair ray follows on the next tick (LockstepTicker.turned)

    def move_to(self, x_pt: float, y_pt: float) -> None:
        """Absolute cursor move in global screen points (GUI screens)."""
        self.c._operator_check(self.name)
        self._timed(lambda: self.c.backend.move_to(x_pt, y_pt))
        self.c.cursor_pt = (float(x_pt), float(y_pt))

    async def sleep(self, seconds: float, *, game: bool = True) -> None:
        """Wait inside the batch, re-checking kill, focus and the max-hold limit every slice. In lockstep
        (``controller.ticker``) a ``game`` wait is ``seconds`` of game time as exact ticks (at least one); a
        pacing wait (``game=False``: input events spaced in wall time, e.g. the cursor re-lock primer) never
        runs the world."""
        c = self.c
        if c.ticker is not None and game:
            c._check_alive()
            c._operator_check(self.name)
            c.check_focus(self.name)
            await c.ticker.pass_ticks(c.ticker.ticks_for(seconds))
            return
        end = c._wall() + max(0.0, seconds)
        while True:
            c._check_alive()
            c._operator_check(self.name)
            c.check_focus(self.name)
            c.enforce_max_hold()
            left = end - c._wall()
            if left <= 0:
                return
            await c._sleep(min(c.poll_s, left))


__all__ = [
    "FocusGuard",
    "FocusProbe",
    "FocusStatus",
    "InputBackend",
    "InputBatch",
    "InputController",
    "MOUSE_BUTTONS",
    "PynputBackend",
    "QuartzBackend",
    "QuartzFocusProbe",
    "RESERVATION_HOLDERS",
    "Reservation",
    "make_backend",
]
