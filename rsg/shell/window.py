"""Game-window discovery and geometry (macOS, pyobjc Quartz).

:class:`WindowFinder` lists on-screen windows (through a :class:`WindowLister`) and returns
EXACTLY ONE whose title matches ``input.window_title_regex``. None raises
:class:`~rsg.shell.errors.WindowNotFound`, several raise
:class:`~rsg.shell.errors.AmbiguousWindow`: the shell never guesses which window to drive.
In ruleset runs a window whose title carries a refusal marker (the practice mod appends
``| RSG PRACTICE`` to its title) raises :class:`~rsg.shell.errors.WindowRefused`.

Geometry
    Quartz reports window bounds in POINTS in global display coordinates (origin at the
    top-left of the main display, y down), including the title bar of a windowed client.
    The game draws into the content area below the title bar at the display's backing
    scale (2 on Retina). :func:`content_geometry` derives the content rectangle; frame
    pixels map to screen points through :meth:`WindowGeometry.frame_to_screen`.

    The title-bar height is taken from the profile's declared window size when that is
    consistent with the bounds (``bounds.h - window_height / scale``), otherwise from
    ``title_bar_pt``; a fullscreen client has none.

:class:`GameWindow` caches the located window and re-verifies it (same id, same bounds) on
demand, raising :class:`~rsg.shell.errors.GeometryChanged` when it moved or closed.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace
from typing import Iterable, Protocol, Sequence, runtime_checkable

from rsg.core.availability import untested
from rsg.core.config import ClientSettingsProfile

from .errors import AmbiguousWindow, GeometryChanged, WindowNotFound, WindowRefused
from .macos import appkit, quartz

PRACTICE_TITLE_MARKER = "RSG PRACTICE"
"""Suffix the practice mod appends to the window title (mods/rsg-practice/DESIGN.md, safety boundary)."""

DEFAULT_TITLE_BAR_PT = 28.0
"""Height of a standard macOS titled-window title bar in points (windowed client)."""

MAX_TITLE_BAR_PT = 64.0

Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class WindowInfo:
    """One on-screen window as the window server reports it."""

    window_id: int
    owner_pid: int
    owner_name: str
    title: str
    bounds_pt: Rect  # x, y, w, h in points, global display coordinates, title bar included
    scale: float = 1.0  # backing scale factor of the display that shows the window
    layer: int = 0
    on_screen: bool = True


@dataclass(frozen=True)
class WindowGeometry:
    """Where the game's image is on screen and how frame pixels map to screen points."""

    window: WindowInfo
    content_pt: Rect  # x, y, w, h in points
    scale: float

    @property
    def size_px(self) -> tuple[int, int]:
        """Expected captured frame size in physical pixels (width, height)."""
        _, _, w, h = self.content_pt
        return int(round(w * self.scale)), int(round(h * self.scale))

    def frame_to_screen(self, px: float, py: float) -> tuple[float, float]:
        """Frame pixel (continuous) -> global screen point."""
        x, y, _, _ = self.content_pt
        return x + px / self.scale, y + py / self.scale

    def screen_to_frame(self, sx: float, sy: float) -> tuple[float, float]:
        x, y, _, _ = self.content_pt
        return (sx - x) * self.scale, (sy - y) * self.scale

    def contains_frame_px(self, px: float, py: float) -> bool:
        w, h = self.size_px
        return 0.0 <= px < w and 0.0 <= py < h


def content_geometry(
    window: WindowInfo,
    profile: ClientSettingsProfile | None = None,
    *,
    title_bar_pt: float = DEFAULT_TITLE_BAR_PT,
    fullscreen: bool | None = None,
) -> WindowGeometry:
    """Content rectangle of ``window`` (below the title bar unless fullscreen)."""
    x, y, w, h = window.bounds_pt
    full = profile.fullscreen if (fullscreen is None and profile is not None) else bool(fullscreen)
    bar = 0.0
    if not full:
        bar = title_bar_pt
        if profile is not None and window.scale > 0:
            declared = profile.window_height / window.scale
            gap = h - declared
            if 0.0 <= gap <= MAX_TITLE_BAR_PT:
                bar = gap
        bar = min(bar, max(0.0, h - 1.0))
    return WindowGeometry(window=window, content_pt=(x, y + bar, w, h - bar), scale=window.scale)


@runtime_checkable
class WindowLister(Protocol):
    def list_windows(self) -> list[WindowInfo]: ...


class WindowFinder:
    """Exactly one on-screen window whose title matches ``title_regex``."""

    def __init__(
        self,
        lister: WindowLister,
        title_regex: str,
        *,
        refuse_markers: Sequence[str] = (),
        layer: int | None = 0,
        owner_pid: int | None = None,
    ) -> None:
        self.lister = lister
        self.pattern = re.compile(title_regex)
        self.refuse_markers = tuple(refuse_markers)
        self.layer = layer
        self.owner_pid = owner_pid  # several clients with the same title (practice instances): only this process's window

    def candidates(self) -> list[WindowInfo]:
        out = []
        for w in self.lister.list_windows():
            if not w.on_screen or (self.layer is not None and w.layer != self.layer):
                continue
            if self.owner_pid is not None and w.owner_pid != self.owner_pid:
                continue
            if self.pattern.search(w.title or ""):
                out.append(w)
        return out

    def find(self) -> WindowInfo:
        found = self.candidates()
        if not found:
            raise WindowNotFound(
                f"no on-screen window title matches {self.pattern.pattern!r}; start the 1.16.1 client "
                "(window titles are only visible with the Screen Recording permission)"
            )
        refused = [w for w in found if any(m in w.title for m in self.refuse_markers)]
        if refused:
            raise WindowRefused(f"window {refused[0].title!r} carries a refused marker {self.refuse_markers} (practice mod loaded?)")
        if len(found) > 1:
            titles = ", ".join(f"{w.title!r} (pid {w.owner_pid})" for w in found)
            raise AmbiguousWindow(f"{len(found)} windows match {self.pattern.pattern!r}: {titles}; close all but one client")
        return found[0]


class GameWindow:
    """The located game window, its content geometry and re-verification."""

    def __init__(
        self,
        finder: WindowFinder,
        profile: ClientSettingsProfile | None = None,
        *,
        title_bar_pt: float = DEFAULT_TITLE_BAR_PT,
        bounds_tolerance_pt: float = 0.5,
    ) -> None:
        self.finder = finder
        self.profile = profile
        self.title_bar_pt = title_bar_pt
        self.bounds_tolerance_pt = bounds_tolerance_pt
        self._geometry: WindowGeometry | None = None
        self._lock = threading.Lock()

    @property
    def located(self) -> bool:
        return self._geometry is not None

    def locate(self) -> WindowGeometry:
        """Find the window (exactly one) and cache its geometry."""
        win = self.finder.find()
        geo = content_geometry(win, self.profile, title_bar_pt=self.title_bar_pt)
        with self._lock:
            self._geometry = geo
        return geo

    def geometry(self) -> WindowGeometry:
        g = self._geometry
        return g if g is not None else self.locate()

    def current(self) -> WindowInfo | None:
        """The cached window as the window server reports it now (None when it is gone)."""
        g = self._geometry
        if g is None:
            return None
        for w in self.finder.lister.list_windows():
            if w.window_id == g.window.window_id:
                return w
        return None

    def verify(self) -> WindowGeometry:
        """Re-list windows: the cached one must still exist with the same bounds and scale."""
        g = self.geometry()
        now = self.current()
        if now is None or not now.on_screen:
            raise GeometryChanged(f"game window {g.window.window_id} ({g.window.title!r}) is gone")
        if now.scale != g.window.scale or any(abs(a - b) > self.bounds_tolerance_pt for a, b in zip(now.bounds_pt, g.window.bounds_pt)):
            raise GeometryChanged(f"game window moved or resized: {g.window.bounds_pt} -> {now.bounds_pt}")
        return g

    def invalidate(self) -> None:
        with self._lock:
            self._geometry = None

    def relocated(self, window: WindowInfo) -> WindowGeometry:
        """Adopt a new position of the same window (an operator moved it); the frame size must not change."""
        g = self.geometry()
        if window.window_id != g.window.window_id:
            raise GeometryChanged("a different window was offered as the game window")
        geo = content_geometry(window, self.profile, title_bar_pt=self.title_bar_pt)
        if geo.size_px != g.size_px:
            raise GeometryChanged(f"window size changed {g.size_px} -> {geo.size_px}; calibration is keyed by size")
        with self._lock:
            self._geometry = replace(geo)
        return geo


# ----------------------------------------------------------------------------------------------------------------
# macOS implementation


def _display_scales(ak: object) -> list[tuple[Rect, float]]:
    """(frame in CG global points, backing scale) of every display."""
    screens = list(ak.NSScreen.screens())  # type: ignore[attr-defined]
    if not screens:
        return []
    main_h = float(screens[0].frame().size.height)
    out: list[tuple[Rect, float]] = []
    for s in screens:
        f = s.frame()
        x, y, w, h = float(f.origin.x), float(f.origin.y), float(f.size.width), float(f.size.height)
        out.append(((x, main_h - (y + h), w, h), float(s.backingScaleFactor())))
    return out


def scale_for_rect(rect: Rect, displays: Iterable[tuple[Rect, float]], default: float = 1.0) -> float:
    """Backing scale of the display containing the centre of ``rect``."""
    cx, cy = rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0
    for (x, y, w, h), s in displays:
        if x <= cx < x + w and y <= cy < y + h:
            return s
    return default


@untested("needs macOS with the Screen Recording permission (window titles) and a running client")
class QuartzWindowLister:
    """``CGWindowListCopyWindowInfo`` over on-screen windows, front to back."""

    def list_windows(self) -> list[WindowInfo]:
        q = quartz("shell.window")
        ak = appkit("shell.window")
        opts = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        infos = q.CGWindowListCopyWindowInfo(opts, q.kCGNullWindowID) or []
        displays = _display_scales(ak)
        out: list[WindowInfo] = []
        for d in infos:
            b = d.get(q.kCGWindowBounds) or {}
            rect = (float(b.get("X", 0.0)), float(b.get("Y", 0.0)), float(b.get("Width", 0.0)), float(b.get("Height", 0.0)))
            out.append(
                WindowInfo(
                    window_id=int(d.get(q.kCGWindowNumber, 0)),
                    owner_pid=int(d.get(q.kCGWindowOwnerPID, 0)),
                    owner_name=str(d.get(q.kCGWindowOwnerName, "") or ""),
                    title=str(d.get(q.kCGWindowName, "") or ""),
                    bounds_pt=rect,
                    scale=scale_for_rect(rect, displays),
                    layer=int(d.get(q.kCGWindowLayer, 0)),
                    on_screen=bool(d.get(q.kCGWindowIsOnscreen, True)),
                )
            )
        return out


__all__ = [
    "DEFAULT_TITLE_BAR_PT",
    "GameWindow",
    "PRACTICE_TITLE_MARKER",
    "QuartzWindowLister",
    "WindowFinder",
    "WindowGeometry",
    "WindowInfo",
    "WindowLister",
    "content_geometry",
    "scale_for_rect",
]
