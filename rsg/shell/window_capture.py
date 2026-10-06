"""Capture of the game WINDOW's own pixels (``CGWindowListCreateImage``), also while it is covered.

:class:`~rsg.shell.capture.MssGrabber` grabs a region of the SCREEN: when another application
covers the game window, that region shows the other application (the operator's own work),
and those pixels would go to perception and the models. :class:`WindowImageGrabber` asks the
window server for the image of exactly one window (``kCGWindowListOptionIncludingWindow`` with
the located window's id), so a frame only ever contains Minecraft's pixels, covered or not.
It is the grabber of the background-input mode (``build_pixel_body(..., input_path="mod")``),
which refuses ``MssGrabber``.

Limits (the window server's): a minimized window, a window on another Space or in its own
fullscreen Space is not "on screen"; :class:`~rsg.shell.window.GameWindow` then reports it
gone and the capture fails (it never returns foreign pixels).

STALE WHEN FULLY COVERED (measured live 2026-10-06 16:25, macOS 15.3): with the game window
100 % covered by other windows, the client kept rendering at 58 fps and the camera turned, yet
every grab was byte-identical (the window server stops refreshing a fully occluded window's
image). Callers that act on frames must detect this (``rsg.policy_vpt.tick_loop`` aborts a
trial as ``stale_capture``); keep part of the game window visible, or read the framebuffer
inside the client: :class:`rsg.shell.mod_frames.ModFrameGrabber` (the practice mod's
``frame_export``), which background sessions select automatically when it is enabled.

The image includes the title bar (``kCGWindowImageBoundsIgnoreFraming`` drops only the shadow);
:func:`crop_window_image` cuts the content rectangle out of it at the image's own scale.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from rsg.core.availability import untested

from .errors import GeometryChanged
from .macos import quartz
from .window import GameWindow

COMPONENT = "shell.window_capture"

Rect = tuple[float, float, float, float]


def crop_window_image(img: np.ndarray, window_bounds_pt: Rect, region_pt: Rect) -> np.ndarray:
    """Cut ``region_pt`` (global points) out of a window image covering ``window_bounds_pt``.

    The image's pixel scale is taken from its own width (Retina: 2 px per point). Returns a
    contiguous H x W x 3 array (same channel order as ``img``). Raises ``GeometryChanged`` when
    the region is not inside the window image (the window moved or resized meanwhile).
    """
    if img.ndim != 3 or img.shape[2] < 3:
        raise ValueError(f"window image has shape {img.shape}; expected H x W x 3/4")
    wx, wy, ww, wh = window_bounds_pt
    rx, ry, rw, rh = region_pt
    if ww <= 0 or wh <= 0:
        raise GeometryChanged("the game window has no size")
    sx = img.shape[1] / ww
    sy = img.shape[0] / wh
    x0 = int(round((rx - wx) * sx))
    y0 = int(round((ry - wy) * sy))
    x1 = x0 + int(round(rw * sx))
    y1 = y0 + int(round(rh * sy))
    if x0 < 0 or y0 < 0 or x1 > img.shape[1] or y1 > img.shape[0] or x1 <= x0 or y1 <= y0:
        raise GeometryChanged(f"content region {region_pt} is not inside the window image {window_bounds_pt} ({img.shape[1]}x{img.shape[0]} px)")
    return np.ascontiguousarray(img[y0:y1, x0:x1, :3])


def cgimage_to_bgr(q: Any, image: Any) -> np.ndarray:
    """A 32-bit BGRA (little-endian premultiplied-first, what the window server returns) CGImage as BGR."""
    w = int(q.CGImageGetWidth(image))
    h = int(q.CGImageGetHeight(image))
    bpr = int(q.CGImageGetBytesPerRow(image))
    bpp = int(q.CGImageGetBitsPerPixel(image))
    if bpp != 32:
        raise ValueError(f"window image has {bpp} bits per pixel; expected 32")
    data = q.CGDataProviderCopyData(q.CGImageGetDataProvider(image))
    buf = np.frombuffer(bytes(data), dtype=np.uint8)
    rows = buf[: bpr * h].reshape(h, bpr // 4, 4)[:, :w, :]
    return np.ascontiguousarray(rows[:, :, :3])


@untested("needs macOS with the Screen Recording permission and the game window on the active Space")
class WindowImageGrabber:
    """:class:`~rsg.shell.capture.Grabber` over one window's own image (see the module docstring)."""

    covered_safe = True
    """Frames never contain another application's pixels (the background-input mode requires this)."""

    def __init__(self, window: GameWindow, *, best_resolution: bool = True) -> None:
        self.window = window
        self.best_resolution = best_resolution
        self.q: Any = None

    def _quartz(self) -> Any:
        if self.q is None:
            self.q = quartz(COMPONENT)
        return self.q

    def grab(self, region_pt: Rect) -> np.ndarray:
        q = self._quartz()
        geo = self.window.geometry()
        wid = geo.window.window_id
        opts = int(q.kCGWindowImageBoundsIgnoreFraming)
        if self.best_resolution:
            opts |= int(q.kCGWindowImageBestResolution)
        image = q.CGWindowListCreateImage(q.CGRectNull, q.kCGWindowListOptionIncludingWindow, wid, opts)
        if image is None or int(q.CGImageGetWidth(image)) == 0:
            raise GeometryChanged(f"the window server returned no image for game window {wid} (minimized, closed or on another Space?)")
        bgr = cgimage_to_bgr(q, image)
        # The image is the window wherever it is now; the region and the bounds both come from the
        # cached geometry, so their offset (title bar) is right even if the operator moved the
        # window. A resize changes the image size: ScreenCapture's periodic verify raises then.
        return crop_window_image(bgr, geo.window.bounds_pt, region_pt)

    def close(self) -> None:
        self.q = None


__all__ = ["WindowImageGrabber", "cgimage_to_bgr", "crop_window_image"]
