"""Operator pause: a persistent, cross-process "the operator needs the Mac" flag.

The operator (a human sharing the Mac with a live run) pauses and resumes the agent with the
hotkey Ctrl+Alt+Shift+P (``python -m rsg.shell.operator_daemon``), with ``rsg operator
pause|resume``, or automatically: while an agent session is active, any REAL keyboard or mouse
input pauses it (reason ``user_input``). Everything that drives the game consults this flag.

Files (one directory per user, ``~/.rsg`` unless ``RSG_OPERATOR_DIR`` is set)

    operator_pause.json   ``{"paused": bool, "reason": "hotkey"|"user_input"|"cli", "since": epoch s, "by": str}``
                          written atomically (temp file + rename); a file that cannot be parsed
                          reads as PAUSED (fail closed: ``rsg operator resume`` rewrites it)
    agent_session.json    the session heartbeat (``agent_session.i<N>.json`` for practice instance N >= 2):
                          ``{"pid", "what", "t", "tags_events", "inject_until",
                          "input_path"}``, written (throttled) by every input batch and by running
                          attempts; the daemon auto-pauses only while it is younger than
                          ``SESSION_MAX_AGE_S`` and only sessions whose ``input_path`` is ``"os"``
                          (a background-input session, ``"mod"``, sends no OS events: the
                          operator's own typing elsewhere is not a reason to pause it)
    operator_daemon.pid   the daemon's single-instance lock (flock) and pid

Synthetic input
    Every CGEvent :class:`~rsg.shell.input.QuartzBackend` posts carries
    :data:`SYNTHETIC_EVENT_TAG` in ``kCGEventSourceUserData``, so the daemon's event tap tells
    the agent's own events from the operator's. The pynput backend cannot tag its events: a
    session using it writes ``tags_events: false`` and an ``inject_until`` window, and the
    daemon ignores untagged input inside that window (it cannot tell them apart there).

In-process gate
    :class:`OperatorGate` is what the :class:`~rsg.shell.input.InputController` and the
    PixelBody's captures consult. It is closed while the flag is set or while a coordinator
    holds it (``latch``: after a pause the coordinator re-activates the game, resumes the
    world, re-primes the mouse and re-captures BEFORE it lets the agent act again). Code that
    must act during a pause (the coordinator's own in-game pause press and resume sequence)
    runs inside :meth:`OperatorGate.exempt`, a task-local context.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from .errors import FocusLost

STATE_DIR_ENV = "RSG_OPERATOR_DIR"
PAUSE_FILE = "operator_pause.json"
HEARTBEAT_FILE = "agent_session.json"
DAEMON_LOCK_FILE = "operator_daemon.pid"

REASONS: tuple[str, ...] = ("hotkey", "user_input", "cli")
"""Why the flag was set (``corrupt`` is only ever read, never written)."""

PAUSE_HOTKEY = "<ctrl>+<alt>+<shift>+p"
"""The daemon's pause / resume toggle (pynput GlobalHotKeys syntax). The kill switch is ...+k."""

SYNTHETIC_EVENT_TAG = 0x52534731
"""``kCGEventSourceUserData`` of every CGEvent rsg.shell posts ("RSG1")."""

SESSION_MAX_AGE_S = 5.0
"""A heartbeat younger than this means an agent session is active (auto-pause armed)."""

INJECT_WINDOW_S = 1.0
"""How long after a pynput (untagged) injection the daemon ignores untagged input."""

INPUT_PATHS: tuple[str, ...] = ("os", "mod")
"""How a session's input reaches the game: OS events (the game must be frontmost) or the practice
mod (``rsg.shell.mod_input``, background input; never auto-paused by the operator's own input)."""


def state_dir() -> Path:
    env = os.environ.get(STATE_DIR_ENV)
    return Path(env).expanduser() if env else Path.home() / ".rsg"


def pause_path() -> Path:
    return state_dir() / PAUSE_FILE


def heartbeat_path(instance: int | None = None) -> Path:
    """The session heartbeat file. Instance 1 (and a session that names no instance) keeps
    ``agent_session.json``, the file the daemon reads; practice instance N >= 2 beats into
    ``agent_session.i<N>.json`` so two background sessions do not overwrite each other's record.
    The pause flag stays ONE file: the operator pause stops every instance."""
    if instance is None or int(instance) == 1:
        return state_dir() / HEARTBEAT_FILE
    return state_dir() / f"agent_session.i{int(instance)}.json"


def heartbeat_paths() -> list[Path]:
    """Every session heartbeat file present (instance 1's first)."""
    d = state_dir()
    extra = sorted(d.glob("agent_session.i*.json")) if d.is_dir() else []
    return [d / HEARTBEAT_FILE, *extra]


def daemon_lock_path() -> Path:
    return state_dir() / DAEMON_LOCK_FILE


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
            f.flush()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _who(by: str | None) -> str:
    return by or f"pid {os.getpid()}"


# ------------------------------------------------------------------------------------------------------------
# the flag


@dataclass(frozen=True)
class PauseState:
    paused: bool
    reason: str | None = None
    since: float | None = None  # epoch seconds (time.time) of the last change
    by: str | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class OperatorPause:
    """The persistent pause flag (one JSON file). Reads are cached on the file's stat."""

    def __init__(self, path: Path | None = None, *, now: Callable[[], float] = time.time) -> None:
        self.path = Path(path) if path is not None else pause_path()
        self._now = now
        self._cache: tuple[tuple[int, int, int], PauseState] | None = None
        self._lock = threading.Lock()

    def read(self) -> PauseState:
        """The current state. A missing file is "not paused"; an unparsable one is "paused" (fail closed)."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return PauseState(False)
        except OSError as exc:
            return PauseState(True, "corrupt", None, None, f"cannot stat {self.path}: {exc}")
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        cached = self._cache
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(d, dict) or not isinstance(d.get("paused"), bool):
                raise ValueError("no boolean 'paused'")
            since = d.get("since")
            state = PauseState(d["paused"], d.get("reason"), float(since) if isinstance(since, (int, float)) else None, d.get("by"), str(d.get("detail") or ""))
        except FileNotFoundError:
            return PauseState(False)
        except (OSError, ValueError, TypeError) as exc:
            return PauseState(True, "corrupt", None, None, f"unreadable {self.path}: {exc}")
        self._cache = (key, state)
        return state

    def is_paused(self) -> bool:
        return self.read().paused

    def _write(self, state: PauseState) -> PauseState:
        with self._lock:
            _atomic_write_json(self.path, state.as_dict())
            self._cache = None
        return state

    def set_paused(self, reason: str, *, by: str | None = None, detail: str = "") -> PauseState:
        """Pause (or re-label a pause with ``reason``; the original ``since`` is kept)."""
        if reason not in REASONS:
            raise ValueError(f"operator pause reason must be one of {REASONS}, not {reason!r}")
        cur = self.read()
        since = cur.since if cur.paused and cur.since is not None else self._now()
        return self._write(PauseState(True, reason, since, _who(by), detail))

    def clear(self, *, by: str | None = None, detail: str = "") -> PauseState:
        """Resume."""
        return self._write(PauseState(False, None, self._now(), _who(by), detail))

    def toggle(self, reason: str, *, by: str | None = None) -> PauseState:
        return self.clear(by=by) if self.is_paused() else self.set_paused(reason, by=by)

    def wait_until_resumed(self, poll_s: float = 0.25, cancel: Callable[[], bool] | None = None, *, sleep: Callable[[float], Any] = time.sleep) -> bool:
        """Block while paused. True when resumed, False when ``cancel()`` said stop."""
        while self.is_paused():
            if cancel is not None and cancel():
                return False
            sleep(poll_s)
        return True

    async def await_resumed(self, poll_s: float = 0.25, cancel: Callable[[], bool] | None = None, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> bool:
        """``wait_until_resumed`` for the event loop (also cancellable by cancelling the task)."""
        while self.is_paused():
            if cancel is not None and cancel():
                return False
            await sleep(poll_s)
        return True


def is_paused() -> bool:
    return OperatorPause().is_paused()


def read_state() -> PauseState:
    return OperatorPause().read()


def set_paused(reason: str, *, by: str | None = None, detail: str = "") -> PauseState:
    return OperatorPause().set_paused(reason, by=by, detail=detail)


def clear(*, by: str | None = None, detail: str = "") -> PauseState:
    return OperatorPause().clear(by=by, detail=detail)


def wait_until_resumed(poll_s: float = 0.25, cancel: Callable[[], bool] | None = None) -> bool:
    return OperatorPause().wait_until_resumed(poll_s, cancel)


# ------------------------------------------------------------------------------------------------------------
# the session heartbeat


class SessionHeartbeat:
    """``agent_session.json``: an agent session is active (auto-pause armed). Never raises on write."""

    def __init__(self, path: Path | None = None, *, now: Callable[[], float] = time.time, min_interval_s: float = 1.0, what: str = "rsg", input_path: str = "os") -> None:
        if input_path not in INPUT_PATHS:
            raise ValueError(f"input_path must be one of {INPUT_PATHS}, not {input_path!r}")
        self.input_path = input_path
        self.path = Path(path) if path is not None else heartbeat_path()
        self._now = now
        self.min_interval_s = min_interval_s
        self.what = what
        self._last_write: float | None = None
        self._inject_until = 0.0
        self._tags_events: bool | None = None
        self._lock = threading.Lock()
        self.writes = 0

    def beat(self, what: str | None = None, *, tags_events: bool | None = None, injecting: bool = False, force: bool = False) -> bool:
        """Record that the session is alive (throttled to ``min_interval_s``). ``injecting`` with
        ``tags_events=False`` opens (or extends) the untagged-injection window."""
        now = self._now()
        with self._lock:
            if tags_events is not None:
                force = force or tags_events != self._tags_events
                self._tags_events = tags_events
            if injecting and self._tags_events is False and self._inject_until < now + INJECT_WINDOW_S / 2:
                self._inject_until = now + INJECT_WINDOW_S
                force = True
            if not force and self._last_write is not None and now - self._last_write < self.min_interval_s:
                return False
            if what is not None:
                self.what = what
            rec = {"pid": os.getpid(), "what": self.what, "t": now, "tags_events": self._tags_events, "inject_until": self._inject_until, "input_path": self.input_path}
            try:
                _atomic_write_json(self.path, rec)
            except OSError:
                return False
            self._last_write = now
            self.writes += 1
            return True

    def read(self) -> dict[str, Any] | None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return d if isinstance(d, dict) else None

    def active(self, max_age_s: float = SESSION_MAX_AGE_S, *, now: float | None = None) -> bool:
        d = self.read()
        t = d.get("t") if d else None
        return isinstance(t, (int, float)) and (self._now() if now is None else now) - float(t) <= max_age_s


# ------------------------------------------------------------------------------------------------------------
# the in-process gate


class OperatorPaused(FocusLost):
    """The operator pause began while a batch was running: every key was released, the batch aborted.

    A :class:`~rsg.shell.errors.FocusLost`, so every caller already handles it (``pixel.focus_lost``)."""


_EXEMPT: contextvars.ContextVar[tuple[str, bool] | None] = contextvars.ContextVar("rsg_operator_exempt", default=None)  # (why, passes while flagged)


class OperatorGate:
    """Closed while the operator pause flag is set or a coordinator holds it (see the module docstring)."""

    def __init__(
        self,
        flag: Any,
        heartbeat: SessionHeartbeat | None = None,
        *,
        poll_s: float = 0.1,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        wall: Callable[[], float] = time.monotonic,
    ) -> None:
        self.flag = flag
        self.heartbeat = heartbeat
        self.poll_s = poll_s
        self._sleep = sleep
        self._wall = wall
        self._latched: str | None = None
        self.blocks = 0
        self.blocked_s = 0.0

    @classmethod
    def default(cls) -> "OperatorGate":
        """The per-user flag and heartbeat files (live runs and the ops tools)."""
        return cls(OperatorPause(), SessionHeartbeat())

    # -- state ------------------------------------------------------------------------------------------
    def flag_state(self) -> PauseState:
        try:
            st = self.flag.read() if hasattr(self.flag, "read") else PauseState(bool(self.flag.is_paused()))
        except Exception as exc:  # noqa: BLE001 - fail closed
            return PauseState(True, "corrupt", None, None, f"flag unreadable: {type(exc).__name__}: {exc}")
        return st

    def flag_paused(self) -> bool:
        return self.flag_state().paused

    @property
    def latched(self) -> str | None:
        return self._latched

    def latch(self, reason: str) -> None:
        """Keep the gate closed until :meth:`unlatch` (the coordinator's resume sequence)."""
        self._latched = reason or "latched"

    def unlatch(self) -> None:
        self._latched = None

    @staticmethod
    def exempt_active() -> str | None:
        ex = _EXEMPT.get()
        return None if ex is None else ex[0]

    @contextmanager
    def exempt(self, why: str, *, while_flagged: bool = True) -> Iterator[None]:
        """Input and captures in this task context pass the gate (the coordinator's own actions).

        ``while_flagged=True`` (the in-game pause press) passes even while the flag is set.
        ``while_flagged=False`` (the resume sequence) bypasses only the coordinator's latch: a
        pause that begins again meanwhile closes the gate, and the exempt code aborts with
        :class:`OperatorPaused` (it never waits, and never acts behind a fresh pause)."""
        token = _EXEMPT.set((why, while_flagged))
        try:
            yield
        finally:
            _EXEMPT.reset(token)

    def closed(self) -> bool:
        """True when the agent must not send input or capture now (inside :meth:`exempt`: only
        a flag set while a ``while_flagged=False`` exemption runs closes it)."""
        ex = _EXEMPT.get()
        if ex is not None:
            return (not ex[1]) and self.flag_paused()
        return self._latched is not None or self.flag_paused()

    async def wait_open(self, *, on_block: Callable[[], Any] | None = None, cancel: Callable[[], bool] | None = None) -> float:
        """Wait until the gate opens (or ``cancel()`` says stop; the task can also be cancelled);
        returns the seconds waited."""
        if not self.closed():
            return 0.0
        t0 = self._wall()
        self.blocks += 1
        if on_block is not None:
            on_block()
        try:
            while self.closed():
                if cancel is not None and cancel():
                    break
                await self._sleep(self.poll_s)
        finally:
            self.blocked_s += self._wall() - t0
        return self._wall() - t0

    # -- heartbeat ----------------------------------------------------------------------------------------
    def beat(self, what: str | None = None) -> None:
        if self.heartbeat is not None:
            try:
                self.heartbeat.beat(what)
            except Exception:  # noqa: BLE001 - the heartbeat never breaks a run
                pass

    def note_injection(self, *, tags_events: bool) -> None:
        if self.heartbeat is not None:
            try:
                self.heartbeat.beat(tags_events=tags_events, injecting=True)
            except Exception:  # noqa: BLE001
                pass


__all__ = [
    "DAEMON_LOCK_FILE",
    "HEARTBEAT_FILE",
    "INJECT_WINDOW_S",
    "INPUT_PATHS",
    "OperatorGate",
    "OperatorPause",
    "OperatorPaused",
    "PAUSE_FILE",
    "PAUSE_HOTKEY",
    "PauseState",
    "REASONS",
    "SESSION_MAX_AGE_S",
    "STATE_DIR_ENV",
    "SYNTHETIC_EVENT_TAG",
    "SessionHeartbeat",
    "clear",
    "daemon_lock_path",
    "heartbeat_path",
    "heartbeat_paths",
    "is_paused",
    "pause_path",
    "read_state",
    "set_paused",
    "state_dir",
    "wait_until_resumed",
]
