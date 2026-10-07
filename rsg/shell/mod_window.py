"""The game window of a background session, described by the practice mod instead of the window server.

A background session (mod input, mod frames; TRAINING / VALIDATION only) never activates, clicks
or captures the OS window, yet :class:`~rsg.shell.window.GameWindow` made it FIND one: exactly one
on-screen window titled ``Minecraft* 1.16.1`` on the current Space. That is wrong twice over (live
2026-10-07 15:35: an attempt refused because the user had moved the game to another desktop; and
with two practice instances there are two such windows, so the finder raises ``AmbiguousWindow``).

:class:`ModGameWindow` has the same interface (``locate / geometry / verify / current / relocated /
invalidate / located``), with the geometry taken from the mod's frame header (PROTOCOL.md section
15): ``fb`` (framebuffer pixels), ``window`` (content points) and ``content_scale``. The content
rectangle sits at a virtual origin (0, 0): in a background session nothing converts to global
screen points except the mod's own cursor coordinates (``ModInputBackend.to_window_points``
subtracts the same origin) and the mod frame grabber's region mapping (likewise), so the mapping
frame px <-> window points is exact without knowing where the OS draws the window, or on which
Space. ``owner_pid`` is the instance's java process (the process listening on its oracle port), so
any remaining OS lookup (``rsg.live.macos.find_game_window(pid=...)``) selects by pid, never by
title.

The header comes from a callable (the mod frame grabber's latest frame, else a one-pixel
``frame.get``): see :func:`header_source`.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping

from .errors import GeometryChanged, WindowNotFound
from .window import WindowGeometry, WindowInfo

HeaderSource = Callable[[], Mapping[str, Any] | None]

VIRTUAL_WINDOW_ID = 0
"""A ModGameWindow is not a window-server window; its id is 0 (never a real CGWindowID)."""


def geometry_from_header(header: Mapping[str, Any], *, pid: int = 0, title: str = "rsg-practice (mod frames)") -> WindowGeometry:
    """The content geometry a frame header describes (origin (0, 0), points = fb / content_scale)."""
    fb = header.get("fb")
    if not (isinstance(fb, (list, tuple)) and len(fb) == 2 and all(isinstance(v, (int, float)) and v > 0 for v in fb)):
        raise WindowNotFound(f"the practice mod's frame header has no framebuffer size (fb={fb!r})")
    fw, fh = float(fb[0]), float(fb[1])
    scale = header.get("content_scale")
    win = header.get("window")
    if not (isinstance(scale, (int, float)) and scale > 0):
        if isinstance(win, (list, tuple)) and len(win) == 2 and win[0]:
            scale = fw / float(win[0])
        else:
            scale = 1.0
    w_pt, h_pt = fw / float(scale), fh / float(scale)
    info = WindowInfo(window_id=VIRTUAL_WINDOW_ID, owner_pid=int(pid or 0), owner_name="java", title=title, bounds_pt=(0.0, 0.0, w_pt, h_pt), scale=float(scale), layer=0, on_screen=True)
    return WindowGeometry(window=info, content_pt=(0.0, 0.0, w_pt, h_pt), scale=float(scale))


class ModGameWindow:
    """A :class:`~rsg.shell.window.GameWindow` stand-in fed by the mod's frame headers."""

    def __init__(self, header: HeaderSource, *, pid: int | Callable[[], int | None] | None = None, label: str = "") -> None:
        self._header = header
        self._pid = pid
        self.label = label
        self._geometry: WindowGeometry | None = None
        self._lock = threading.Lock()
        self.size_changes = 0

    # -- what GameWindow offers ---------------------------------------------------------------------------
    @property
    def located(self) -> bool:
        return self._geometry is not None

    def _pid_now(self) -> int:
        p = self._pid() if callable(self._pid) else self._pid
        return int(p or 0)

    def _read(self) -> WindowGeometry:
        h = self._header()
        if not h:
            raise WindowNotFound("the practice mod sent no frame header (frame export off, or the game is not running)")
        title = f"rsg-practice {self.label} (mod frames)".replace("  ", " ")
        return geometry_from_header(h, pid=self._pid_now(), title=title)

    def locate(self) -> WindowGeometry:
        geo = self._read()
        with self._lock:
            self._geometry = geo
        return geo

    def geometry(self) -> WindowGeometry:
        g = self._geometry
        return g if g is not None else self.locate()

    def current(self) -> WindowInfo | None:
        """The window as the mod describes it now (None when no header can be read)."""
        try:
            return self._read().window
        except Exception:  # noqa: BLE001 - "gone" for the callers (guard, capture)
            return None

    def verify(self) -> WindowGeometry:
        """The cached geometry, as long as the framebuffer keeps its size (a resize changes what the
        calibration was keyed by: ``GeometryChanged``, like the window-server version)."""
        g = self.geometry()
        try:
            now = self._read()
        except WindowNotFound as exc:
            raise GeometryChanged(f"the practice mod's frame header is gone: {exc}") from exc
        if now.size_px != g.size_px or abs(now.scale - g.scale) > 1e-6:
            self.size_changes += 1
            raise GeometryChanged(f"framebuffer size changed {g.size_px} -> {now.size_px} (scale {g.scale} -> {now.scale}); calibration is keyed by size")
        return g

    def relocated(self, window: WindowInfo) -> WindowGeometry:
        """Nothing to adopt: the virtual origin never moves. A different size is refused."""
        g = self.geometry()
        geo = WindowGeometry(window=window, content_pt=(0.0, 0.0, window.bounds_pt[2], window.bounds_pt[3]), scale=window.scale)
        if geo.size_px != g.size_px:
            raise GeometryChanged(f"window size changed {g.size_px} -> {geo.size_px}; calibration is keyed by size")
        return g

    def invalidate(self) -> None:
        with self._lock:
            self._geometry = None


def header_source(grabber: Any, *, probe_timeout_ms: int = 3000) -> HeaderSource:
    """Frame headers from a :class:`~rsg.shell.mod_frames.ModFrameGrabber`: its latest frame's header
    when it has one, else a one-pixel ``frame.get`` (any age) through its client."""

    def read() -> Mapping[str, Any] | None:
        last = getattr(grabber, "last", None)
        h = getattr(last, "header", None) if last is not None else None
        if h and h.get("fb"):
            return h
        client = getattr(grabber, "client", None)
        if client is None:
            return None
        if not getattr(client, "connected", False):
            client.connect()
        f = client.get(region=[0, 0, 2, 2], scale=1, fmt="gray", max_age_ms=-1, timeout_ms=int(probe_timeout_ms))
        return getattr(f, "header", None)

    return read


__all__ = ["ModGameWindow", "VIRTUAL_WINDOW_ID", "geometry_from_header", "header_source"]
