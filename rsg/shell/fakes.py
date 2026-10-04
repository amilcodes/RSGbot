"""Test doubles for the shell (no window server, no event injection). Never used at run time.

    RecordingBackend     InputBackend that records every event and tracks what the OS would hold
    StaticWindowLister   WindowLister over a settable list of windows
    StaticFocusProbe     FocusProbe with a settable frontmost process / window
    CallableGrabber      Grabber that renders pixels through a callback (or returns a fixed array)
    ManualHotkeyListener HotkeyListener whose hotkey a test fires by hand
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from .window import WindowInfo


@dataclass
class RecordingBackend:
    """Records ``(kind, args)`` events; ``down`` is the set of keys / buttons the OS would hold."""

    name: str = "recording"
    supports_relative_motion: bool = True
    target_pid: int | None = None  # set by the PixelBody from the located window (CGEventPostToPid)
    events: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)
    down: set[str] = field(default_factory=set)
    target_releases: list[str] = field(default_factory=list)
    supports_target: bool = True
    listener: Callable[[str, tuple[object, ...]], None] | None = None
    fail_on: set[str] = field(default_factory=set)

    def _rec(self, kind: str, *args: object) -> None:
        if kind in self.fail_on:
            raise RuntimeError(f"injected failure on {kind}")
        self.events.append((kind, args))
        if self.listener is not None:
            self.listener(kind, args)

    def key_down(self, key: str) -> None:
        self._rec("key_down", key)
        self.down.add(key)

    def key_up(self, key: str) -> None:
        self._rec("key_up", key)
        self.down.discard(key)

    def mouse_down(self, button: str) -> None:
        self._rec("mouse_down", button)
        self.down.add(button)

    def mouse_up(self, button: str) -> None:
        self._rec("mouse_up", button)
        self.down.discard(button)

    def move_relative(self, dx: int, dy: int) -> None:
        self._rec("move_relative", dx, dy)

    def move_to(self, x_pt: float, y_pt: float) -> None:
        self._rec("move_to", x_pt, y_pt)

    def release_to_target(self, keys: list[str]) -> bool:
        if not self.supports_target:
            return False
        self.target_releases.extend(keys)
        for k in keys:
            self.down.discard(k)
        return True

    def kinds(self) -> list[str]:
        return [e[0] for e in self.events]

    def pressed(self) -> list[str]:
        """Keys and buttons pressed, in order."""
        return [str(e[1][0]) for e in self.events if e[0] in ("key_down", "mouse_down")]

    def relative_total(self) -> tuple[int, int]:
        dx = sum(int(e[1][0]) for e in self.events if e[0] == "move_relative")  # type: ignore[call-overload]
        dy = sum(int(e[1][1]) for e in self.events if e[0] == "move_relative")  # type: ignore[call-overload]
        return dx, dy

    def clear(self) -> None:
        self.events.clear()


@dataclass
class StaticWindowLister:
    windows: list[WindowInfo] = field(default_factory=list)

    def list_windows(self) -> list[WindowInfo]:
        return list(self.windows)


@dataclass
class StaticFocusProbe:
    pid: int | None = None
    window_id: int | None = None

    def frontmost_pid(self) -> int | None:
        return self.pid

    def front_window_id(self, pid: int) -> int | None:
        return self.window_id if pid == self.pid else None

    def focus(self, window: WindowInfo) -> None:
        self.pid, self.window_id = window.owner_pid, window.window_id

    def blur(self, other_pid: int = 999_999) -> None:
        self.pid, self.window_id = other_pid, None


class CallableGrabber:
    """Grabber whose pixels come from ``render(region_pt)`` or a fixed array."""

    def __init__(self, render: Callable[[tuple[float, float, float, float]], np.ndarray] | np.ndarray) -> None:
        self._render = render
        self.calls = 0
        self.closed = False

    def grab(self, region_pt: tuple[float, float, float, float]) -> np.ndarray:
        self.calls += 1
        if isinstance(self._render, np.ndarray):
            return self._render.copy()
        return self._render(region_pt)

    def close(self) -> None:
        self.closed = True


class ManualHotkeyListener:
    def __init__(self) -> None:
        self.hotkey: str | None = None
        self._cb: Callable[[], None] | None = None
        self.stopped = False

    def start(self, hotkey: str, callback: Callable[[], None]) -> None:
        self.hotkey = hotkey
        self._cb = callback

    def stop(self) -> None:
        self.stopped = True

    def fire(self) -> None:
        if self._cb is None:
            raise RuntimeError("listener not started")
        self._cb()


def game_window(
    *,
    window_id: int = 42,
    pid: int = 4242,
    title: str = "Minecraft 1.16.1",
    origin_pt: tuple[float, float] = (100.0, 50.0),
    content_px: tuple[int, int] = (1280, 720),
    scale: float = 2.0,
    title_bar_pt: float = 28.0,
) -> WindowInfo:
    """A windowed-client WindowInfo whose content area is ``content_px`` at ``scale``."""
    w = content_px[0] / scale
    h = content_px[1] / scale + title_bar_pt
    return WindowInfo(window_id=window_id, owner_pid=pid, owner_name="java", title=title, bounds_pt=(origin_pt[0], origin_pt[1], w, h), scale=scale)


__all__ = [
    "CallableGrabber",
    "ManualHotkeyListener",
    "RecordingBackend",
    "StaticFocusProbe",
    "StaticWindowLister",
    "game_window",
]
