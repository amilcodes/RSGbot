"""Ink extraction: from screen pixels back to font-resolution column codes.

Text in the 1.16.1 HUD is drawn at integer GUI-scaled coordinates, so a font pixel
covers an exact ``scale x scale`` pixel block whose top-left corner sits on the grid
``(origin + k * scale)``. :func:`sample_grid` crops a band, reduces the colour
channels (:class:`InkMode`), thresholds it (a fixed level or Otsu with clamps) and
votes each block into one bit. The result is a row of uint8 column codes ready for
:mod:`rsg.perception.text.decode`.

Ink models per overlay (see ``rsg.perception.overlay.layout``):

* F3 text is light grey without shadow over a translucent grey box: ``MIN`` channel
  against a fixed threshold above the brightest possible box pixel.
* Chat and death-screen text is white with a dark shadow: ``MIN`` channel, Otsu with a
  floor above the shadow and the translucent background.
* Subtitles fade from white to grey with age: ``MAX`` channel, Otsu clamped between the
  box level and the dimmest subtitle grey.
* Profiler (pie chart) entries are coloured: ``MAX`` channel, Otsu with a floor.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import cv2
import numpy as np

from .font import FONT_ROWS, pack_columns


class InkMode(StrEnum):
    MIN = "min"  # min over B, G, R: white / grey text against coloured or dim backgrounds
    MAX = "max"  # max over B, G, R: coloured text against dark backgrounds


@dataclass(frozen=True, slots=True)
class InkSpec:
    """How to turn pixels into ink.

    threshold
        Fixed level on the reduced channel (ink if ``>=``); ``None`` selects Otsu over
        the sampled band, clamped to ``[otsu_floor, otsu_ceiling]``.
    block_fraction
        Fraction of a ``scale x scale`` block that must be ink for the font pixel to
        count (0.5 = majority vote; robust to capture noise and slight blur).
    """

    mode: InkMode = InkMode.MIN
    threshold: int | None = None
    otsu_floor: int = 0
    otsu_ceiling: int = 255
    block_fraction: float = 0.5


def reduce_channels(pixels: np.ndarray, mode: InkMode) -> np.ndarray:
    """uint8 2-D image of the reduced channel (``pixels`` is H x W x 3 BGR or already 2-D)."""
    if pixels.ndim == 2:
        return pixels
    if pixels.shape[2] == 1:
        return pixels[..., 0]
    op = np.minimum if mode is InkMode.MIN else np.maximum
    # element-wise chains are ~10x faster than a strided reduce over the channel axis
    return op(op(pixels[..., 0], pixels[..., 1]), pixels[..., 2])


def resolve_threshold(reduced: np.ndarray, spec: InkSpec) -> int:
    """The ink level for this band: fixed, or Otsu clamped to the spec's range."""
    if spec.threshold is not None:
        return int(spec.threshold)
    if reduced.size == 0:
        return int(spec.otsu_floor)
    flat = np.ascontiguousarray(reduced.reshape(1, -1))
    t, _ = cv2.threshold(flat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # cv2 marks ink as > t; we use >=, so move one level up.
    return int(min(max(int(t) + 1, spec.otsu_floor), spec.otsu_ceiling))


@dataclass(frozen=True, slots=True)
class GridSample:
    """A band of the screen sampled at font resolution."""

    codes: np.ndarray  # uint8 (n_cols,): one column code per font column
    x0: int  # pixel x of font column 0
    y0: int  # pixel y of font row 0
    scale: int  # screen pixels per font pixel
    threshold: int  # ink level used
    pixel_ink: np.ndarray  # bool (rows*scale, n_cols*scale) pixel ink mask of the band
    crop: np.ndarray  # the BGR (or 2-D) pixels of the band (view; do not mutate)

    @property
    def n_cols(self) -> int:
        return int(self.codes.shape[0])

    def ink_columns(self) -> np.ndarray:
        """Indices of font columns that carry ink."""
        return np.flatnonzero(self.codes)

    def col_to_px(self, col: int) -> int:
        return self.x0 + col * self.scale

    def ink_colour_rgb(self, c0: int = 0, c1: int | None = None) -> tuple[int, int, int] | None:
        """Median RGB of the ink pixels between font columns ``c0`` and ``c1``."""
        if self.crop.ndim != 3:
            return None
        s = self.scale
        sl = slice(c0 * s, None if c1 is None else c1 * s)
        mask = self.pixel_ink[:, sl]
        if not mask.any():
            return None
        px = self.crop[:, sl][mask]
        b, g, r = (int(v) for v in np.median(px, axis=0))
        return (r, g, b)

    def ink_level(self, mode: InkMode, c0: int = 0, c1: int | None = None) -> float | None:
        """Median reduced-channel value of the ink pixels (text brightness)."""
        s = self.scale
        sl = slice(c0 * s, None if c1 is None else c1 * s)
        mask = self.pixel_ink[:, sl]
        if not mask.any():
            return None
        red = reduce_channels(self.crop[:, sl], mode)
        return float(np.median(red[mask]))


def sample_grid(
    pixels: np.ndarray,
    x0: int,
    y0: int,
    n_cols: int,
    scale: int,
    spec: InkSpec,
    *,
    rows: int = FONT_ROWS,
    threshold: int | None = None,
) -> GridSample:
    """Sample ``rows x n_cols`` font pixels whose top-left pixel is ``(x0, y0)``.

    Parts of the band outside the frame read as blank (no ink). ``threshold``
    overrides the spec's level (used when one level is shared by several bands).
    """
    if scale < 1:
        raise ValueError("scale must be >= 1")
    h, w = pixels.shape[:2]
    bh, bw = rows * scale, max(0, n_cols) * scale
    # Clip to the frame, then pad back so the block grid stays aligned.
    cx0, cy0 = max(0, x0), max(0, y0)
    cx1, cy1 = min(w, x0 + bw), min(h, y0 + bh)
    if cx1 <= cx0 or cy1 <= cy0:
        empty = np.zeros((bh, bw), dtype=bool)
        crop = np.zeros((bh, bw, 3) if pixels.ndim == 3 else (bh, bw), dtype=np.uint8)
        return GridSample(np.zeros(max(0, n_cols), dtype=np.uint8), x0, y0, scale, int(spec.threshold or 0), empty, crop)
    crop = pixels[cy0:cy1, cx0:cx1]
    reduced = reduce_channels(crop, spec.mode)
    level = int(threshold) if threshold is not None else resolve_threshold(reduced, spec)
    ink = reduced >= level
    if (cx0, cy0, cx1, cy1) != (x0, y0, x0 + bw, y0 + bh):
        full = np.zeros((bh, bw), dtype=bool)
        full[cy0 - y0 : cy1 - y0, cx0 - x0 : cx1 - x0] = ink
        ink = full
        pad_shape = (bh, bw, 3) if crop.ndim == 3 else (bh, bw)
        padded = np.zeros(pad_shape, dtype=np.uint8)
        padded[cy0 - y0 : cy1 - y0, cx0 - x0 : cx1 - x0] = crop
        crop = padded
    if scale == 1:
        bits = ink
    else:
        votes = ink.reshape(rows, scale, n_cols, scale).sum(axis=(1, 3), dtype=np.int32)
        bits = votes >= max(1, int(np.ceil(spec.block_fraction * scale * scale)))
    codes = pack_columns(bits) if rows <= FONT_ROWS else pack_columns(bits[:FONT_ROWS])
    return GridSample(codes, x0, y0, scale, level, ink, crop)


def scaled_size(width_px: int, height_px: int, scale: int) -> tuple[int, int]:
    """GUI-scaled window size as the 1.16.1 client computes it (ceiling division)."""
    return -(-width_px // scale), -(-height_px // scale)


def auto_gui_scale(width_px: int, height_px: int, *, min_width: int = 320, min_height: int = 240, limit: int = 0) -> int:
    """The scale the "Auto" GUI-scale option picks: largest s with W/s >= 320 and H/s >= 240."""
    s = 1
    while (limit == 0 or s < limit) and width_px // (s + 1) >= min_width and height_px // (s + 1) >= min_height:
        s += 1
    return s
