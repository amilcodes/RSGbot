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
points. (mss >= 9 defaults to ``kCGWindowImageNominalResolution`` on macOS, i.e. POINT
resolution: a 2880x1744 Retina content area came back as 1440x872 and every pixel reader
failed. :class:`MssGrabber` clears that option; see :func:`backing_resolution_options`.) A frame whose size differs from the geometry's expected pixel size is flagged
``meta["shell.size_mismatch"] = True`` (perception calibration is keyed by size).

``frame_source_from_settings(settings)`` is the factory the hybrid body (M08) loads for
its mirror client. It raises ``NotConfigured`` off macOS or without the Screen Recording
permission.
"""

from __future__ import annotations

import asyncio
import dataclasses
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


_NOMINAL_RESOLUTION = 1 << 4  # kCGWindowImageNominalResolution (CGWindow.h)


def backing_resolution_options(darwin_mod: Any) -> int:
    """Clear ``kCGWindowImageNominalResolution`` from mss's macOS ``IMAGE_OPTIONS`` (in place).

    python-mss >= 9 grabs at nominal (point) resolution on macOS unless the module-level
    ``mss.darwin.IMAGE_OPTIONS`` drops that bit; the profile and every perception layout
    are keyed by the backing (Retina) pixel size. Returns the new options value.
    """
    nominal = int(getattr(darwin_mod, "kCGWindowImageNominalResolution", _NOMINAL_RESOLUTION))
    opts = int(getattr(darwin_mod, "IMAGE_OPTIONS", 0)) & ~nominal
    darwin_mod.IMAGE_OPTIONS = opts
    return opts


@untested("needs macOS with the Screen Recording permission and a visible game window")
class MssGrabber:
    """python-mss region grab. One mss instance per worker thread (mss handles are not shared)."""

    def __init__(self) -> None:
        self._local = threading.local()

    def _sct(self) -> Any:
        sct = getattr(self._local, "sct", None)
        if sct is None:
            import mss  # lazy: platform screen APIs load on first use

            if is_macos():
                import mss.darwin

                backing_resolution_options(mss.darwin)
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
        self._os_window_note: str | None = None  # mod frames: the OS window changed (informational only)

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
            geo = self.window.verify()
            self._os_window_note = None
            return geo
        except GeometryChanged as exc:
            if getattr(self.grabber, "capture_path", None) == "mod":
                # The practice mod copies the game's own framebuffer: what the window server says
                # about the OS window (the user minimized, shrank, moved or covered it) does not
                # change the frames. Keep the geometry the session started with; the frame size
                # check (``shell.size_mismatch``) still catches a real framebuffer change (live W1
                # 2026-10-06: two trials died "window size changed (1708, 960) -> (410, 188)").
                self._os_window_note = str(exc)
                return self.window.geometry()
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

    def frames_not_before(self, wall_ms: float) -> None:
        """Later grabs return frames captured at or after ``wall_ms`` (wall clock, ms), from a grabber that
        knows when its frames were captured (the practice mod); a no-op for other grabbers."""
        if hasattr(self.grabber, "not_before_ms"):
            self.grabber.not_before_ms = float(wall_ms)

    async def grab_after(self, min_wall_ms: float) -> Frame:
        """A full frame captured at or after ``min_wall_ms`` (wall clock, ms) from a grabber that
        can say when its frames were captured (the practice mod: ``ModFrameGrabber.grab_after``).
        NotConfigured for other grabbers (a window image carries no capture time)."""
        fn = getattr(self.grabber, "grab_after", None)
        if fn is None:
            raise NotConfigured("shell.capture", "grab_after needs the practice mod's frames (capture_path mod)")

        def work() -> tuple[np.ndarray, float, Any]:
            geo = self._geometry()
            t0 = self._wall()
            px = fn(geo.content_pt, float(min_wall_ms))
            return px, (self._wall() - t0) * 1000.0, geo

        px, ms, geo = await asyncio.to_thread(work) if self._use_thread else work()
        return self._frame(px, ms, geo)

    def grab_sync(self) -> Frame:
        px, ms, geo = self._grab_pixels()
        return self._frame(px, ms, geo)

    def _grab_motor_pixels(self, scale: int, origin: tuple[int, int], size: tuple[int, int] | None, full: bool) -> tuple[np.ndarray | None, np.ndarray, float, Any]:
        from rsg.perception.fast import gui_grid

        geo = self._geometry()
        t0 = self._wall()
        gui_fn = getattr(self.grabber, "grab_gui", None)
        if not full and gui_fn is not None and tuple(origin) == (0, 0) and size is None:
            gui = gui_fn(int(scale))  # the grabber reduces at the source (the practice mod: block centres)
            return None, gui, (self._wall() - t0) * 1000.0, geo
        px = self.grabber.grab(geo.content_pt)
        ms = (self._wall() - t0) * 1000.0
        return px, gui_grid(px, int(scale), origin=origin, size=size), ms, geo

    async def grab_motor(self, scale: int, *, origin: tuple[int, int] = (0, 0), size: tuple[int, int] | None = None, full: bool = False) -> tuple[Frame | None, Frame]:
        """One capture for the motor fast path: ``(full_frame, gui_frame)``.

        ``gui_frame`` holds the game image at GUI resolution for GUI scale ``scale`` (the game image
        at ``origin`` / ``size`` inside the frame; :func:`rsg.perception.fast.gui_grid`), ``gui_scale``
        1, ``meta["shell.gui_reduced"] = scale``. With ``full`` (or a grabber that cannot reduce at
        the source) the full frame is grabbed too and returned as ``full_frame`` (same frame id and
        wall), else ``full_frame`` is None: a grabber with ``grab_gui`` (the practice mod) then sends
        only the GUI-resolution picture."""
        if self._use_thread:
            px, gui, ms, geo = await asyncio.to_thread(self._grab_motor_pixels, scale, origin, size, full)
        else:
            px, gui, ms, geo = self._grab_motor_pixels(scale, origin, size, full)
        if px is not None:
            fr = self._frame(px, ms, geo)
            meta = dict(fr.meta)
            meta["shell.gui_reduced"] = int(scale)
            return fr, Frame(frame_id=fr.frame_id, pixels=gui, wall=fr.wall, tick_est=fr.tick_est, window=fr.window, gui_scale=1, source="shell.capture.gui", meta=meta)
        g = self._frame(gui, ms, geo, check_size=False)
        meta = dict(g.meta)
        meta["shell.gui_reduced"] = int(scale)
        return None, dataclasses.replace(g, gui_scale=1, source="shell.capture.gui", meta=meta)

    def _frame(self, px: np.ndarray, ms: float, geo: Any, *, check_size: bool = True) -> Frame:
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
            "shell.size_mismatch": (w, h) != geo.size_px if check_size else False,
        }
        if self._relocated:
            meta["shell.relocated"] = True
            self._relocated = False
        if self._os_window_note is not None:
            meta["shell.os_window_changed"] = self._os_window_note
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


def default_grabber(window: GameWindow) -> Grabber:
    """The grabber every body uses unless one is injected: the game WINDOW's own image.

    :class:`MssGrabber` grabs a screen region, so whenever another window covers the game (the
    operator switched apps, a notification banner slid in) its frames carry the operator's own
    screen, and those frames reach perception, the evidence folder and the models (live finding
    2026-10-06: S1 attempt 092104 saved desktop screenshots with private messages). The window
    image only ever holds Minecraft's pixels (about 13 ms slower per grab on the M4: p50 38 ms vs
    25 ms). Tools that really want a region grab inject ``MssGrabber`` explicitly."""
    from .window_capture import WindowImageGrabber  # lazy: window_capture imports this package's window module

    return WindowImageGrabber(window)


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
    return ScreenCapture(win, grabber or default_grabber(win), clock=clock, latency=latency, gui_scale=gui_scale)


__all__ = [
    "CaptureStats",
    "Grabber",
    "MetaProvider",
    "MssGrabber",
    "ScreenCapture",
    "backing_resolution_options",
    "default_grabber",
    "frame_source_from_settings",
    "game_window_from_settings",
    "require_screen_recording",
]
