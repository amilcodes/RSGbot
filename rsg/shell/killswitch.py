"""Operator kill switch: a global hotkey that stops all agent input at once.

When the hotkey (``input.kill_switch_hotkey``, pynput ``GlobalHotKeys`` syntax, default
``<ctrl>+<alt>+<shift>+k``) fires, :meth:`KillSwitch.trigger`:

1. disables the :class:`~rsg.shell.input.InputController` for the rest of the process and
   releases every held key and button (synchronously, from the listener thread, so it works
   even when the event loop is busy or stuck);
2. publishes :class:`~rsg.core.events.OperatorKill` on the event bus;
3. takes an OPERATOR-priority lease on the :class:`~rsg.core.bodylock.BodyLock` (when one is
   bound), which preempts whoever holds the body: their lease is revoked and their next
   body call raises ``BodyLockLost``. The operator lease is kept, so nothing else can
   acquire the body afterwards;
4. runs the registered ``on_kill`` callbacks (the runner stops the run).

The hotkey listener needs the Accessibility permission (macOS); it is a pynput listener and
is marked untested. :meth:`KillSwitch.trigger_threadsafe` is what any listener calls.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from concurrent.futures import Future
from typing import Any, Callable, Protocol, runtime_checkable

from rsg.core.availability import untested
from rsg.core.bodylock import BodyLock, Lease, Priority
from rsg.core.errors import NotConfigured
from rsg.core.events import OperatorKill

from .input import InputController

log = logging.getLogger(__name__)

OPERATOR_OWNER = "operator.kill_switch"

_MODIFIERS = {"<ctrl>", "<alt>", "<shift>", "<cmd>"}


def parse_hotkey(spec: str) -> tuple[frozenset[str], str]:
    """``<ctrl>+<alt>+<shift>+k`` -> ({'<ctrl>', '<alt>', '<shift>'}, 'k'). At least one modifier is required."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"kill-switch hotkey {spec!r} needs at least one modifier and a key")
    mods, key = parts[:-1], parts[-1]
    bad = [m for m in mods if m not in _MODIFIERS]
    if bad:
        raise ValueError(f"kill-switch hotkey {spec!r}: unknown modifiers {bad}")
    if key in _MODIFIERS or not (len(key) == 1 or (key.startswith("<") and key.endswith(">"))):
        raise ValueError(f"kill-switch hotkey {spec!r}: bad key {key!r}")
    return frozenset(mods), key


@runtime_checkable
class HotkeyListener(Protocol):
    def start(self, hotkey: str, callback: Callable[[], None]) -> None: ...

    def stop(self) -> None: ...


@untested("needs the Accessibility permission (pynput global hotkeys)")
class PynputHotkeyListener:
    """pynput ``GlobalHotKeys`` on its own thread."""

    def __init__(self) -> None:
        self._listener: Any = None

    def start(self, hotkey: str, callback: Callable[[], None]) -> None:
        parse_hotkey(hotkey)
        try:
            from pynput import keyboard  # lazy: starts platform event taps
        except ImportError as exc:
            raise NotConfigured("shell.kill_switch", "install pynput for the operator kill switch") from exc
        self._listener = keyboard.GlobalHotKeys({hotkey: callback})
        self._listener.daemon = True
        self._listener.start()
        # Block until the listener thread is ready. On macOS it reads the keyboard layout through the
        # Text Input Sources API (pynput keycode_context) before it marks itself ready, and Quartz
        # CGEventCreateKeyboardEvent calls the same API on the injecting thread: HIToolbox aborts the
        # whole process (SIGABRT, "TIS/TSM API is being called in two threads concurrently") when the
        # first injected key races the listener start-up. Observed live 2026-10-06 (Python crash report).
        wait = getattr(self._listener, "wait", None)
        if callable(wait):
            wait()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


class KillSwitch:
    """Operator kill: release everything, publish, take the body at OPERATOR priority."""

    def __init__(
        self,
        controller: InputController,
        *,
        hotkey: str,
        publish: Callable[[Any], Any] | None = None,
        lock: BodyLock | None = None,
        listener: HotkeyListener | None = None,
    ) -> None:
        parse_hotkey(hotkey)
        self.controller = controller
        self.hotkey = hotkey
        self._publish = publish
        self.lock = lock
        self.listener = listener
        self.operator_lease: Lease | None = None
        self.fired: str | None = None
        self._on_kill: list[Callable[[str], Any]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._mutex = threading.Lock()

    def bind_lock(self, lock: BodyLock) -> None:
        """Bind the run's BodyLock (created by the runner around the body)."""
        self.lock = lock

    def on_kill(self, callback: Callable[[str], Any]) -> None:
        self._on_kill.append(callback)

    @property
    def armed(self) -> bool:
        return self.fired is None

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Start the global hotkey listener (no-op without one)."""
        self._loop = loop or asyncio.get_running_loop()
        if self.listener is not None:
            self.listener.start(self.hotkey, self.trigger_threadsafe)

    def stop(self) -> None:
        if self.listener is not None:
            self.listener.stop()

    def _fire_sync(self, reason: str) -> bool:
        """Kill input immediately; True on the first call only."""
        with self._mutex:
            first = self.fired is None
            if first:
                self.fired = reason
        try:
            self.controller.kill(reason)  # idempotent; releases anything pressed since
        except Exception:  # the kill must still be published and the body taken
            log.exception("kill switch: releasing input failed")
        return first

    @staticmethod
    def _log_failure(fut: "Future[Any]") -> None:
        try:
            exc = fut.exception()
        except BaseException:  # cancelled
            return
        if exc is not None:
            log.error("kill switch: finishing the kill on the event loop failed", exc_info=exc)

    def trigger_threadsafe(self, reason: str = "operator hotkey") -> None:
        """Called from the listener thread: kill input now, then finish on the event loop."""
        if not self._fire_sync(reason):
            return
        loop = self._loop
        if loop is not None and not loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(self._finish(reason), loop)
            fut.add_done_callback(self._log_failure)

    async def trigger(self, reason: str = "operator kill") -> Lease | None:
        """Kill input, publish OperatorKill, preempt the body at OPERATOR priority."""
        if not self._fire_sync(reason):
            return self.operator_lease
        return await self._finish(reason)

    async def _finish(self, reason: str) -> Lease | None:
        if self._publish is not None:
            try:
                self._publish(OperatorKill(reason=reason))
            except Exception:  # a failing sink must not keep the operator from taking the body
                log.exception("kill switch: publishing OperatorKill failed")
        if self.lock is not None and self.operator_lease is None:
            try:
                self.operator_lease = await self.lock.acquire(OPERATOR_OWNER, Priority.OPERATOR)
            except Exception:  # input is already dead; still run the on_kill callbacks (the runner stops)
                log.exception("kill switch: taking the body at OPERATOR priority failed")
        for cb in list(self._on_kill):
            try:
                res = cb(reason)
                if inspect.isawaitable(res):
                    await res
            except Exception:  # a failing callback must not undo the kill
                pass
        return self.operator_lease


__all__ = ["HotkeyListener", "KillSwitch", "OPERATOR_OWNER", "PynputHotkeyListener", "parse_hotkey"]
