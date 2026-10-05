"""Frame-level helpers shared by the classical detectors: informativeness, masks, scaling.

A frame that carries no scene information (black loading screen, a uniform fill, a
frozen white flash) must give UNKNOWN, never "nothing detected". :func:`frame_quality`
measures that cheaply on a subsampled grey image.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import cv2
import numpy as np

from .hints import Rect


@dataclass(frozen=True, slots=True)
class FrameQuality:
    std: float
    dynamic_range: float
    informative: bool
    reason: str | None


def frame_quality(pixels: np.ndarray, *, min_std: float = 2.0, min_range: float = 12.0, step: int = 4) -> FrameQuality:
    """Is there enough contrast in the frame to say anything about the scene?"""
    if pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.size == 0:
        return FrameQuality(0.0, 0.0, False, "not an HxWx3 frame")
    sub = pixels[::step, ::step]
    grey = cv2.cvtColor(np.ascontiguousarray(sub), cv2.COLOR_BGR2GRAY)
    std = float(grey.std())
    lo, hi = np.percentile(grey, (1, 99))
    rng = float(hi - lo)
    if std < min_std or rng < min_range:
        return FrameQuality(std, rng, False, f"blank frame (std {std:.2f}, range {rng:.1f})")
    return FrameQuality(std, rng, True, None)


def exclusion_mask(shape: tuple[int, int], rects: Iterable[Rect], scale: float = 1.0) -> np.ndarray | None:
    """uint8 mask (255 = usable) of an image of ``shape`` (h, w) minus ``rects`` (frame px x ``scale``)."""
    rects = list(rects)
    if not rects:
        return None
    h, w = shape
    m = np.full((h, w), 255, dtype=np.uint8)
    for x, y, rw, rh in rects:
        x0 = max(0, int(np.floor(x * scale)))
        y0 = max(0, int(np.floor(y * scale)))
        x1 = min(w, int(np.ceil((x + rw) * scale)))
        y1 = min(h, int(np.ceil((y + rh) * scale)))
        if x1 > x0 and y1 > y0:
            m[y0:y1, x0:x1] = 0
    return m


def apply_mask(mask: np.ndarray, keep: np.ndarray | None) -> np.ndarray:
    return mask if keep is None else cv2.bitwise_and(mask, keep)


def downscale(pixels: np.ndarray, factor: int) -> np.ndarray:
    """Area-average downscale by an integer factor (colour models run at reduced resolution)."""
    if factor <= 1:
        return pixels
    h, w = pixels.shape[:2]
    return cv2.resize(pixels, (max(1, w // factor), max(1, h // factor)), interpolation=cv2.INTER_AREA)


def center_rect(width: int, height: int, half_size: int) -> Rect:
    """Square rect around the crosshair (used to ignore the crosshair / F3 axis gizmo)."""
    cx, cy = width // 2, height // 2
    return (cx - half_size, cy - half_size, 2 * half_size, 2 * half_size)


@dataclass(frozen=True, slots=True)
class CrosshairGeometry:
    """Where the crosshair and the F3 axis gizmo are drawn (frame pixels).

    The 1.16.1 crosshair is a thin plus (one GUI pixel wide, about 15 GUI pixels across)
    drawn with inverted colours at the viewport centre, so it can look like a short white
    line. With the F3 screen open the client draws the axis gizmo instead: short red,
    green and blue lines radiating from the centre. Neither is scene content.

    Only these thin strokes are masked (never a solid square, which would erase any
    wireframe through the centre): ``arms`` is the plus, ``gizmo`` a disc of
    ``gizmo_radius`` that is applied to the colour-keyed (red / green / blue) masks only
    while the debug screen is (or may be) shown. Sizes scale with the GUI scale and are
    tuning values to confirm on the practice mod.
    """

    cx: int
    cy: int
    half_len: int
    half_width: int
    gizmo_radius: int  # 0: no gizmo masking

    @classmethod
    def for_frame(
        cls,
        width: int,
        height: int,
        gui_scale: int,
        *,
        half_len_per_gui: float = 8.0,
        half_width_per_gui: float = 0.5,
        gizmo_radius_per_gui: float = 11.0,
        gizmo: bool = True,
    ) -> "CrosshairGeometry":
        gs = max(1, int(gui_scale))
        return cls(
            cx=width // 2,
            cy=height // 2,
            half_len=int(np.ceil(half_len_per_gui * gs)),
            half_width=int(np.ceil(half_width_per_gui * gs)) + 1,
            gizmo_radius=int(np.ceil(gizmo_radius_per_gui * gs)) if gizmo else 0,
        )

    def rect(self, margin: int = 0) -> Rect:
        """Bounding rect (x, y, w, h) of the arms and the gizmo disc, plus ``margin``."""
        r = max(self.half_len, self.gizmo_radius) + margin
        return (self.cx - r, self.cy - r, 2 * r + 1, 2 * r + 1)

    def arms(self, shape: tuple[int, int]) -> np.ndarray:
        """bool mask (h, w) of the crosshair plus."""
        h, w = shape
        m = np.zeros((h, w), bool)
        y0, y1 = max(0, self.cy - self.half_width), min(h, self.cy + self.half_width + 1)
        x0, x1 = max(0, self.cx - self.half_len), min(w, self.cx + self.half_len + 1)
        m[y0:y1, x0:x1] = True
        y0, y1 = max(0, self.cy - self.half_len), min(h, self.cy + self.half_len + 1)
        x0, x1 = max(0, self.cx - self.half_width), min(w, self.cx + self.half_width + 1)
        m[y0:y1, x0:x1] = True
        return m

    def disc(self, shape: tuple[int, int]) -> np.ndarray:
        """bool mask (h, w) of the axis-gizmo disc (empty when ``gizmo_radius`` is 0)."""
        h, w = shape
        m = np.zeros((h, w), np.uint8)
        if self.gizmo_radius > 0:
            cv2.circle(m, (self.cx, self.cy), self.gizmo_radius, 255, -1)
        return m > 0
