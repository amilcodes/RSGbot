"""The operator pause daemon: ``python -m rsg.shell.operator_daemon`` (run it in Terminal).

    Ctrl+Alt+Shift+P   pause / resume the agent (toggles ~/.rsg/operator_pause.json)
    Ctrl+Alt+Shift+K   the kill switch (handled by the agent process itself, not here)

While no pause is on and an agent session is active (its heartbeat ``agent_session.json`` is
younger than ``--session-max-age`` seconds), any REAL keyboard or mouse input pauses the agent
(reason ``user_input``): a key press, a modifier press, a mouse button, the scroll wheel, or a
mouse movement of more than ``--move-threshold`` points within a second. The agent's own
events are recognised by their ``kCGEventSourceUserData`` tag (rsg.shell.input.QuartzBackend);
untagged events inside a pynput session's injection window are ignored (they cannot be told
apart). After a hotkey resume, input is ignored for ``--resume-grace`` seconds (hands off the
keys). A hotkey press that follows the auto-pause its own modifiers caused keeps the pause.
A background-input session (heartbeat ``input_path: "mod"``, ``rsg.shell.mod_input``) is never
auto-paused: its input goes through the practice mod, not the OS, so the operator can work in
other applications meanwhile (the mod itself suspends when the operator clicks into the game).
The hotkey pause applies to every session.

Every change of the flag (hotkey, auto-pause, ``rsg operator pause|resume``) shows a macOS
notification (``osascript display notification``); there is no other UI. One instance per
user (flock on ``operator_daemon.pid``). The daemon never types or clicks anything: the
hotkey is a pynput ``GlobalHotKeys`` listener (with the kill switch's start-up readiness wait,
see :class:`~rsg.shell.killswitch.PynputHotkeyListener`), the auto-pause listener a Quartz
LISTEN-ONLY event tap (pynput's ``darwin_intercept`` would make its tap an active filter).
Both need Input Monitoring (Terminal has it on this Mac).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from rsg.core.availability import untested
from rsg.core.errors import NotConfigured

from .operator_pause import (
    PAUSE_HOTKEY,
    SESSION_MAX_AGE_S,
    SYNTHETIC_EVENT_TAG,
    OperatorPause,
    PauseState,
    SessionHeartbeat,
    daemon_lock_path,
)

log = logging.getLogger(__name__)

COMPONENT = "shell.operator_daemon"
NOTIFY_TITLE = "rsg operator"

# Quartz event flag masks (CGEventFlags) and ANSI key codes of the two hotkeys
FLAG_SHIFT = 1 << 17
FLAG_CONTROL = 1 << 18
FLAG_ALTERNATE = 1 << 19
FLAG_COMMAND = 1 << 20
HOTKEY_FLAGS = FLAG_SHIFT | FLAG_CONTROL | FLAG_ALTERNATE
KEYCODE_P = 35
KEYCODE_K = 40


@dataclass(frozen=True)
class InputEvent:
    """One input event seen by the tap. ``kind``: key | flags | button | scroll | move."""

    kind: str
    tagged: bool
    t: float
    keycode: int | None = None
    flags: int = 0
    dx: float = 0.0
    dy: float = 0.0


def _label(state: PauseState) -> str:
    return {"hotkey": "hotkey", "user_input": "your keyboard / mouse input", "cli": "rsg operator pause", "corrupt": "an unreadable pause file"}.get(state.reason or "", state.reason or "?")


class OperatorDaemon:
    """The daemon's decisions (pure: the listeners and the notifier are injected). Thread-safe."""

    def __init__(
        self,
        flag: OperatorPause,
        heartbeat: SessionHeartbeat,
        *,
        notify: Callable[[str, str], Any],
        now: Callable[[], float] = time.time,
        auto_pause: bool = True,
        session_max_age_s: float = SESSION_MAX_AGE_S,
        resume_grace_s: float = 2.0,
        hotkey_confirm_s: float = 2.0,
        move_threshold: float = 6.0,
        move_window_s: float = 1.0,
        heartbeat_cache_s: float = 0.5,
    ) -> None:
        self.flag = flag
        self.heartbeat = heartbeat
        self.notify = notify
        self._now = now
        self.auto_pause = auto_pause
        self.session_max_age_s = session_max_age_s
        self.resume_grace_s = resume_grace_s
        self.hotkey_confirm_s = hotkey_confirm_s
        self.move_threshold = move_threshold
        self.move_window_s = move_window_s
        self.heartbeat_cache_s = heartbeat_cache_s
        self._lock = threading.RLock()
        self._grace_until = 0.0
        self._moves: list[tuple[float, float]] = []
        self._hb: tuple[float, dict[str, Any] | None] | None = None
        self._last: PauseState | None = None
        self.auto_pauses = 0
        self.hotkeys = 0

    # -- hotkey --------------------------------------------------------------------------------------------
    def on_hotkey(self) -> PauseState:
        """Ctrl+Alt+Shift+P: toggle. A pause the hotkey's own modifiers just caused is kept."""
        with self._lock:
            self.hotkeys += 1
            now = self._now()
            st = self.flag.read()
            fresh_auto = st.paused and st.reason == "user_input" and st.since is not None and now - st.since <= self.hotkey_confirm_s
            if st.paused and not fresh_auto:
                new = self.flag.clear(by="operator hotkey")
                self._grace_until = now + self.resume_grace_s
                self._moves.clear()
            else:
                new = self.flag.set_paused("hotkey", by="operator hotkey")
            self.poll()
            return new

    # -- auto-pause ---------------------------------------------------------------------------------------
    def _session(self, now: float) -> dict[str, Any] | None:
        cached = self._hb
        if cached is None or now - cached[0] >= self.heartbeat_cache_s or now < cached[0]:
            cached = self._hb = (now, self.heartbeat.read())
        return cached[1]

    def is_hotkey_chord(self, ev: InputEvent) -> bool:
        return ev.kind == "key" and ev.keycode in (KEYCODE_P, KEYCODE_K) and (ev.flags & HOTKEY_FLAGS) == HOTKEY_FLAGS

    def is_real(self, ev: InputEvent) -> bool:
        """Operator input (not the agent's): untagged, and not inside an untagged-injection window."""
        if ev.tagged:
            return False
        hb = self._session(ev.t)
        if hb is not None and hb.get("tags_events") is False:
            until = hb.get("inject_until")
            if isinstance(until, (int, float)) and ev.t <= float(until):
                return False
        return True

    def on_input(self, ev: InputEvent) -> PauseState | None:
        """Called by the event tap for every event; returns the new state when it paused."""
        if not self.auto_pause or ev.tagged or self.is_hotkey_chord(ev):
            return None
        with self._lock:
            self.poll()  # a resume made elsewhere (rsg operator resume) starts the grace too
            if ev.t < self._grace_until:
                return None
            if ev.kind == "move":
                self._moves = [(t, d) for t, d in self._moves if ev.t - t <= self.move_window_s]
                self._moves.append((ev.t, abs(ev.dx) + abs(ev.dy)))
                if sum(d for _, d in self._moves) < self.move_threshold:
                    return None
            if not self.is_real(ev):
                return None
            hb = self._session(ev.t)
            t = hb.get("t") if hb else None
            if not isinstance(t, (int, float)) or ev.t - float(t) > self.session_max_age_s:
                return None  # no agent session: input is the operator's own business
            if hb is not None and hb.get("input_path") == "mod":
                return None  # background input: the operator's typing elsewhere does not touch the game
            if self.flag.read().paused:
                return None
            new = self.flag.set_paused("user_input", by="operator daemon", detail=ev.kind)
            self.auto_pauses += 1
            self._moves.clear()
            self.poll()
            return new

    # -- notifications ------------------------------------------------------------------------------------
    def poll(self) -> PauseState | None:
        """Notify when the flag changed since the last poll (any writer). Returns the new state."""
        with self._lock:
            st = self.flag.read()
            last = self._last
            self._last = st
            if last is None or (last.paused, last.reason) == (st.paused, st.reason):
                return None
            if st.paused:
                self.notify(NOTIFY_TITLE, f"Agent PAUSED ({_label(st)}). Ctrl+Alt+Shift+P resumes.")
            else:
                self._grace_until = max(self._grace_until, self._now() + self.resume_grace_s)  # hands off the keys
                self._moves.clear()
                self.notify(NOTIFY_TITLE, "Agent RESUMED: it re-activates Minecraft and continues.")
            return st

    def prime(self) -> PauseState:
        """Remember the current state without notifying (start-up)."""
        with self._lock:
            self._last = self.flag.read()
            return self._last


# ------------------------------------------------------------------------------------------------------------
# OS pieces


def applescript_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def osascript_notify(title: str, message: str, *, popen: Callable[..., Any] = subprocess.Popen) -> None:
    """``display notification`` (no other UI); never raises."""
    script = f"display notification {applescript_string(message)} with title {applescript_string(title)}"
    try:
        popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        log.exception("notification failed")


class SingleInstance:
    """flock on the pid file: one daemon per user."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else daemon_lock_path()
        self._fd: int | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


def running_daemon_pid(path: Path | None = None) -> int | None:
    """The pid of the running daemon (its lock is held), else None."""
    p = Path(path) if path is not None else daemon_lock_path()
    if not p.exists():
        return None
    fd = os.open(p, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            try:
                return int(p.read_text().strip() or "0") or None
            except (OSError, ValueError):
                return None
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


@untested("needs macOS Input Monitoring (a listen-only Quartz event tap); run inside Terminal")
class QuartzInputTap:
    """A LISTEN-ONLY session event tap on its own thread (never alters or delays an event)."""

    def __init__(self, callback: Callable[[InputEvent], Any], *, now: Callable[[], float] = time.time) -> None:
        self.callback = callback
        self._now = now
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._loop: Any = None
        self._tap: Any = None
        self.q: Any = None

    def start(self, timeout_s: float = 5.0) -> None:
        from .macos import quartz

        self.q = quartz(COMPONENT)
        self._thread = threading.Thread(target=self._run, name="operator.input_tap", daemon=True)
        self._thread.start()
        # readiness, like the kill switch's listener: return only once the tap is installed
        if not self._ready.wait(timeout_s):
            raise NotConfigured(COMPONENT, "the input event tap did not start", doc="docs/ENABLING.md#operator-pause")
        if self._error is not None:
            raise NotConfigured(COMPONENT, self._error, doc="docs/ENABLING.md#operator-pause")

    def _mask(self) -> int:
        q = self.q
        kinds = (
            q.kCGEventKeyDown, q.kCGEventFlagsChanged, q.kCGEventLeftMouseDown, q.kCGEventRightMouseDown, q.kCGEventOtherMouseDown,
            q.kCGEventScrollWheel, q.kCGEventMouseMoved, q.kCGEventLeftMouseDragged, q.kCGEventRightMouseDragged, q.kCGEventOtherMouseDragged,
        )  # fmt: skip
        m = 0
        for k in kinds:
            m |= 1 << int(k)
        return m

    def _run(self) -> None:
        q = self.q
        try:
            tap = q.CGEventTapCreate(q.kCGSessionEventTap, q.kCGHeadInsertEventTap, q.kCGEventTapOptionListenOnly, self._mask(), self._on_event, None)
            if tap is None:
                self._error = "CGEventTapCreate failed: grant Input Monitoring to the app running the daemon (Terminal)"
                return
            self._tap = tap
            src = q.CFMachPortCreateRunLoopSource(None, tap, 0)
            self._loop = q.CFRunLoopGetCurrent()
            q.CFRunLoopAddSource(self._loop, src, q.kCFRunLoopCommonModes)
            q.CGEventTapEnable(tap, True)
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            return
        finally:
            self._ready.set()
        q.CFRunLoopRun()

    def _kind(self, etype: int) -> str | None:
        q = self.q
        if etype == q.kCGEventKeyDown:
            return "key"
        if etype == q.kCGEventFlagsChanged:
            return "flags"
        if etype in (q.kCGEventLeftMouseDown, q.kCGEventRightMouseDown, q.kCGEventOtherMouseDown):
            return "button"
        if etype == q.kCGEventScrollWheel:
            return "scroll"
        if etype in (q.kCGEventMouseMoved, q.kCGEventLeftMouseDragged, q.kCGEventRightMouseDragged, q.kCGEventOtherMouseDragged):
            return "move"
        return None

    def _on_event(self, proxy: Any, etype: int, event: Any, refcon: Any) -> Any:
        q = self.q
        try:
            if etype in (q.kCGEventTapDisabledByTimeout, q.kCGEventTapDisabledByUserInput):
                if self._tap is not None:
                    q.CGEventTapEnable(self._tap, True)
                return event
            kind = self._kind(int(etype))
            if kind is None:
                return event
            tagged = int(q.CGEventGetIntegerValueField(event, q.kCGEventSourceUserData)) == SYNTHETIC_EVENT_TAG
            keycode = int(q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode)) if kind == "key" else None
            dx = dy = 0.0
            if kind == "move":
                dx = float(q.CGEventGetIntegerValueField(event, q.kCGMouseEventDeltaX))
                dy = float(q.CGEventGetIntegerValueField(event, q.kCGMouseEventDeltaY))
            self.callback(InputEvent(kind, tagged, self._now(), keycode, int(q.CGEventGetFlags(event)), dx, dy))
        except Exception:  # noqa: BLE001 - a listen-only tap must never break the event stream
            log.exception("input tap callback failed")
        return event

    def stop(self) -> None:
        if self._loop is not None and self.q is not None:
            try:
                self.q.CFRunLoopStop(self._loop)
            except Exception:  # noqa: BLE001
                pass


# ------------------------------------------------------------------------------------------------------------
# main


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.shell.operator_daemon", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hotkey", default=PAUSE_HOTKEY, help="pause / resume toggle (pynput syntax)")
    ap.add_argument("--no-auto-pause", action="store_true", help="only the hotkey (no pause on real input)")
    ap.add_argument("--session-max-age", type=float, default=SESSION_MAX_AGE_S)
    ap.add_argument("--resume-grace", type=float, default=2.0)
    ap.add_argument("--move-threshold", type=float, default=6.0)
    return ap


@untested("needs macOS Input Monitoring; run inside Terminal")
def main(argv: list[str] | None = None) -> int:  # pragma: no cover - OS listeners
    from .killswitch import PynputHotkeyListener, parse_hotkey

    a = parser().parse_args(argv)
    parse_hotkey(a.hotkey)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    lock = SingleInstance()
    if not lock.acquire():
        print(json.dumps({"ok": False, "error": "the operator daemon is already running", "pid": running_daemon_pid()}))
        return 2
    stop = threading.Event()
    hot = PynputHotkeyListener()
    tap: QuartzInputTap | None = None
    daemon = OperatorDaemon(OperatorPause(), SessionHeartbeat(), notify=osascript_notify, auto_pause=not a.no_auto_pause,
                            session_max_age_s=a.session_max_age, resume_grace_s=a.resume_grace, move_threshold=a.move_threshold)  # fmt: skip
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    try:
        state = daemon.prime()
        hot.start(a.hotkey, daemon.on_hotkey)  # waits until the listener is ready (the kill switch's SIGABRT fix)
        if daemon.auto_pause:
            tap = QuartzInputTap(daemon.on_input)
            tap.start()
        osascript_notify(NOTIFY_TITLE, f"Pause daemon on. Ctrl+Alt+Shift+P pauses / resumes{' (auto-pause on input while the agent runs)' if daemon.auto_pause else ''}. Now: {'PAUSED' if state.paused else 'running'}.")
        print(json.dumps({"ok": True, "pid": os.getpid(), "hotkey": a.hotkey, "auto_pause": daemon.auto_pause, "paused": state.paused}), flush=True)
        while not stop.is_set():
            daemon.poll()
            stop.wait(0.25)
    except NotConfigured as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
        return 3
    finally:
        try:
            hot.stop()
        finally:
            if tap is not None:
                tap.stop()
            lock.release()
    return 0


__all__ = [
    "InputEvent",
    "OperatorDaemon",
    "QuartzInputTap",
    "SingleInstance",
    "applescript_string",
    "main",
    "osascript_notify",
    "running_daemon_pid",
]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
