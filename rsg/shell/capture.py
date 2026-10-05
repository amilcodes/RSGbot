"""Screen capture of the game window: an mss region grab producing BGR :class:`Frame`s.

:class:`ScreenCapture` is the PixelBody's :class:`~rsg.core.body.FrameSource`. Each
``grab()``:

1. resolves the window geometry (:class:`~rsg.shell.window.GameWindow`, located once and
   re-verified every ``verify_every`` grabs),
2. grabs the content rectangle through a :class:`Grabber` on a worker thread (the event
   loop never blocks on the window server),
3. stamps the frame with a monotonically increasing id, the monotonic wall time, the IGT
   tick estimate from the clock, the window rectangle and the GUI scale,
4. records the capture time in :data:`~rsg.core.latency.Layer.SHELL_CAPTURE` and in
   ``frame.meta["shell.capture_ms"]``,
5. merges ``frame.meta`` entries from the registered meta providers (the PixelBody adds
   the cursor position and the ``perception.*`` view hints).

mss grabs at the display's backing resolution, so a Retina frame is twice the size in
points. A frame whose size differs from the geometry's expected pixel size is flagged
``meta["shell.size_mismatch"] = True`` (perception calibration is keyed by size).

``frame_source_from_settings(settings)`` is the factory the hybrid body (M08) loads for
its mirror client. It raises ``NotConfigured`` off macOS or without the Screen Recording
permission.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

import numpy as np

from rsg.core.availability import untested
from rsg.core.clock import GameClock
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.observation import Frame
from rsg.core.ruleset import Ruleset

from .errors import GeometryChanged
from .macos import is_macos, screen_capture_preflight
from .window import PRACTICE_TITLE_MARKER, GameWindow, QuartzWindowLister, WindowFinder, WindowLister

COMPONENT = "shell.capture"

MetaProvider = Callable[[], Mapping[str, Any]]


@runtime_checkable
class Grabber(Protocol):
    """Grabs a region given in global screen POINTS; returns BGR uint8 pixels (H x W x 3)."""

    def grab(self, region_pt: tuple[float, float, float, float]) -> np.ndarray: ...

    def close(self) -> None: ...


@untested("needs macOS with the Screen Recording permission and a visible game window")
class MssGrabber:
    """python-mss region grab. One mss instance per worker thread (mss handles are not shared)."""

    def __init__(self) -> None:
        self._local = threading.local()

    def _sct(self) -> Any:
        sct = getattr(self._local, "sct", None)
        if sct is None:
            import mss  # lazy: platform screen APIs load on first use

            sct = mss.mss()
            self._local.sct = sct
        return sct

    def grab(self, region_pt: tuple[float, float, float, float]) -> np.ndarray:
        x, y, w, h = region_pt
        shot = self._sct().grab({"left": int(round(x)), "top": int(round(y)), "width": int(round(w)), "height": int(round(h))})
        raw = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return np.ascontiguousarray(raw[:, :, :3])

    def close(self) -> None:
        sct = getattr(self._local, "sct", None)
        if sct is not None:
            sct.close()
            self._local.sct = None


@dataclass(frozen=True)
class CaptureStats:
    frames: int
    last_ms: float | None
    mean_ms: float | None
    fps: float | None  # over the last ``window`` grabs


class ScreenCapture:
    """FrameSource over the game window."""

    def __init__(
        self,
        window: GameWindow,
        grabber: Grabber,
        *,
        clock: GameClock | None = None,
        latency: LatencyMonitor | None = None,
        gui_scale: int | None = None,
        wall: Callable[[], float] = time.monotonic,
        meta_providers: Sequence[MetaProvider] = (),
        use_thread: bool = True,
        verify_every: int = 20,
        stats_window: int = 60,
    ) -> None:
        self.window = window
        self.grabber = grabber
        self.clock = clock
        self.latency = latency
        self.gui_scale = gui_scale
        self._wall = wall
        self._meta: list[MetaProvider] = list(meta_providers)
        self._use_thread = use_thread
        self._verify_every = max(1, verify_every)
        self._ids = itertools.count(1)
        self._count = 0
        self._total_ms = 0.0
        self._last_ms: float | None = None
        self._recent: list[float] = []
        self._stats_window = max(2, stats_window)
        self._lock = threading.Lock()
        self._relocated = False

    def add_meta_provider(self, provider: MetaProvider) -> None:
        self._meta.append(provider)

    def _geometry(self) -> Any:
        """Cached geometry, re-verified every ``verify_every`` grabs.

        A window the operator merely MOVED (same id, same pixel size) is adopted and the frame
        flagged ``shell.relocated``; anything else (closed, resized, another window) raises
        ``GeometryChanged``.
        """
        if self._count % self._verify_every != 0:
            return self.window.geometry()
        try:
            return self.window.verify()
        except GeometryChanged:
            now = self.window.current()
            if now is None or not now.on_screen:
                raise
            geo = self.window.relocated(now)
            self._relocated = True
            return geo

    def _grab_pixels(self) -> tuple[np.ndarray, float, Any]:
        geo = self._geometry()
        t0 = self._wall()
        px = self.grabber.grab(geo.content_pt)
        t1 = self._wall()
        return px, (t1 - t0) * 1000.0, geo

    async def grab(self) -> Frame:
        if self._use_thread:
            px, ms, geo = await asyncio.to_thread(self._grab_pixels)
        else:
            px, ms, geo = self._grab_pixels()
        return self._frame(px, ms, geo)

    def grab_sync(self) -> Frame:
        px, ms, geo = self._grab_pixels()
        return self._frame(px, ms, geo)

    def _frame(self, px: np.ndarray, ms: float, geo: Any) -> Frame:
        if px.ndim != 3 or px.shape[2] != 3 or px.dtype != np.uint8:
            raise ValueError(f"grabber returned {px.shape} {px.dtype}; expected H x W x 3 uint8 BGR")
        now = self._wall()
        with self._lock:
            fid = next(self._ids)
            self._count += 1
            self._total_ms += ms
            self._last_ms = ms
            self._recent.append(now)
            if len(self._recent) > self._stats_window:
                self._recent.pop(0)
        if self.latency is not None:
            self.latency.record(Layer.SHELL_CAPTURE, ms)
        h, w = px.shape[:2]
        meta: dict[str, Any] = {
            "shell.capture_ms": ms,
            "shell.window_id": geo.window.window_id,
            "shell.scale": geo.scale,
            "shell.size_mismatch": (w, h) != geo.size_px,
        }
        if self._relocated:
            meta["shell.relocated"] = True
            self._relocated = False
        for provider in self._meta:
            meta.update(provider())
        x, y, cw, ch = geo.content_pt
        tick = self.clock.igt_ticks() if (self.clock is not None and self.clock.started) else None
        return Frame(
            frame_id=fid,
            pixels=px,
            wall=now,
            tick_est=tick,
            window=(int(round(x)), int(round(y)), int(round(cw)), int(round(ch))),
            gui_scale=self.gui_scale,
            source="shell.capture",
            meta=meta,
        )

    def stats(self) -> CaptureStats:
        with self._lock:
            n = self._count
            mean = self._total_ms / n if n else None
            fps = None
            if len(self._recent) >= 2 and self._recent[-1] > self._recent[0]:
                fps = (len(self._recent) - 1) / (self._recent[-1] - self._recent[0])
            return CaptureStats(frames=n, last_ms=self._last_ms, mean_ms=mean, fps=fps)

    def close(self) -> None:
        self.grabber.close()


def require_screen_recording(component: str = COMPONENT) -> None:
    """Raise NotConfigured unless this is macOS with the Screen Recording permission."""
    if not is_macos():
        raise NotConfigured(component, "screen capture of the game window needs macOS (Quartz / mss)", doc="docs/ENABLING.md#os-permissions")
    if screen_capture_preflight() is False:
        raise NotConfigured(
            "shell.os_permissions",
            "grant Screen Recording to the terminal / python running rsg (System Settings > Privacy & Security > Screen Recording), then restart it",
            doc="docs/ENABLING.md#os-permissions",
        )


def game_window_from_settings(
    settings: Settings,
    *,
    ruleset: Ruleset | None = None,
    lister: WindowLister | None = None,
) -> GameWindow:
    """The game window finder for ``settings`` (refusing the practice mod's window in ruleset runs)."""
    markers = (PRACTICE_TITLE_MARKER,) if (ruleset is not None and ruleset.mode.is_ruleset) else ()
    finder = WindowFinder(lister or QuartzWindowLister(), settings.input.window_title_regex, refuse_markers=markers)
    return GameWindow(finder, settings.client)


def frame_source_from_settings(
    settings: Settings,
    *,
    ruleset: Ruleset | None = None,
    lister: WindowLister | None = None,
    grabber: Grabber | None = None,
    window: GameWindow | None = None,
    clock: GameClock | None = None,
    latency: LatencyMonitor | None = None,
) -> ScreenCapture:
    """A ScreenCapture of the configured game window. Raises NotConfigured off macOS / without permission.

    The window itself is located lazily on the first grab (``WindowNotFound`` is an
    ``Unavailable`` error: the game may simply not be running yet).
    """
    if grabber is None or (window is None and lister is None):
        require_screen_recording()
    win = window or game_window_from_settings(settings, ruleset=ruleset, lister=lister)
    gui_scale = settings.client.gui_scale if settings.client.gui_scale > 0 else None
    return ScreenCapture(win, grabber or MssGrabber(), clock=clock, latency=latency, gui_scale=gui_scale)


__all__ = [
    "CaptureStats",
    "Grabber",
    "MetaProvider",
    "MssGrabber",
    "ScreenCapture",
    "frame_source_from_settings",
    "game_window_from_settings",
    "require_screen_recording",
]
