"""Bitmap-font renderer: draws text and translucent boxes the way the 1.16.1 HUD does.

Used to build synthetic test screens, by calibration self-checks (render the expected
string, compare with the captured band) and by the overlay layout probe. Pixels are
BGR uint8 (OpenCV order, as :class:`rsg.core.observation.Frame`); colours passed in
are RGB tuples or Minecraft ``0xAARRGGBB`` integers. Coordinates are GUI-scaled units
unless a function says pixels; ``scale`` is screen pixels per GUI unit.

Rendering rules mirrored from the client (layout constants live in
``rsg.perception.overlay.layout``):

* a glyph pixel at GUI ``(x, y)`` fills the pixel block ``[x*s, (x+1)*s)``;
* a shadow is the same glyph one GUI unit right and down, in the text colour with each
  channel ``(c & 0xFC) >> 2`` (a quarter, low bits dropped), drawn first;
* ``fill`` blends an ``0xAARRGGBB`` colour over the frame with alpha ``AA / 255``.
"""

from __future__ import annotations

import numpy as np

from .font import BitmapFont

RGB = tuple[int, int, int]


def argb_to_rgba(argb: int) -> tuple[int, int, int, float]:
    """Split a Minecraft ``0xAARRGGBB`` int into ``(r, g, b, alpha 0..1)``."""
    argb &= 0xFFFFFFFF
    return (argb >> 16) & 0xFF, (argb >> 8) & 0xFF, argb & 0xFF, ((argb >> 24) & 0xFF) / 255.0


def shadow_rgb(rgb: RGB) -> RGB:
    """Shadow colour the client derives from a text colour."""
    r, g, b = rgb
    return (r & 0xFC) >> 2, (g & 0xFC) >> 2, (b & 0xFC) >> 2


def fill(pixels: np.ndarray, x0: int, y0: int, x1: int, y1: int, rgb: RGB, alpha: float = 1.0, *, scale: int = 1) -> None:
    """Blend a rectangle ``[x0, x1) x [y0, y1)`` (GUI units) over ``pixels`` in place."""
    h, w = pixels.shape[:2]
    px0, py0 = max(0, x0 * scale), max(0, y0 * scale)
    px1, py1 = min(w, x1 * scale), min(h, y1 * scale)
    if px1 <= px0 or py1 <= py0:
        return
    bgr = np.array(rgb[::-1], dtype=np.float32)
    region = pixels[py0:py1, px0:px1].astype(np.float32)
    pixels[py0:py1, px0:px1] = np.clip(region * (1.0 - alpha) + bgr * alpha + 0.5, 0, 255).astype(np.uint8)


def fill_argb(pixels: np.ndarray, x0: int, y0: int, x1: int, y1: int, argb: int, *, scale: int = 1) -> None:
    r, g, b, a = argb_to_rgba(argb)
    fill(pixels, x0, y0, x1, y1, (r, g, b), a, scale=scale)


def _paint_mask(pixels: np.ndarray, mask: np.ndarray, px: int, py: int, rgb: RGB, alpha: float) -> None:
    h, w = pixels.shape[:2]
    mh, mw = mask.shape
    x0, y0 = max(0, px), max(0, py)
    x1, y1 = min(w, px + mw), min(h, py + mh)
    if x1 <= x0 or y1 <= y0:
        return
    m = mask[y0 - py : y1 - py, x0 - px : x1 - px]
    if not m.any():
        return
    region = pixels[y0:y1, x0:x1]
    bgr = np.array(rgb[::-1], dtype=np.float32)
    if alpha >= 1.0:
        region[m] = bgr.astype(np.uint8)
    else:
        sel = region[m].astype(np.float32)
        region[m] = np.clip(sel * (1.0 - alpha) + bgr * alpha + 0.5, 0, 255).astype(np.uint8)


def draw_text(
    pixels: np.ndarray,
    font: BitmapFont,
    text: str,
    x: int,
    y: int,
    *,
    scale: int,
    rgb: RGB = (255, 255, 255),
    shadow: bool = False,
    alpha: float = 1.0,
    origin_px: tuple[int, int] = (0, 0),
    bold: bool = False,
) -> int:
    """Draw ``text`` with its top-left at GUI ``(x, y)``; returns the advance width in GUI units.

    ``origin_px`` shifts everything by whole pixels (window-chrome offsets in calibration tests).
    ``bold`` draws the client's bold style (each glyph twice, one unit apart, one unit wider).
    """
    bitmap = font.text_bitmap(text, bold=bold)
    width = int(bitmap.shape[1])
    if not text.strip():
        return width
    mask = np.kron(bitmap, np.ones((scale, scale), dtype=bool)) if scale > 1 else bitmap
    ox, oy = origin_px
    if shadow:
        _paint_mask(pixels, mask, (x + 1) * scale + ox, (y + 1) * scale + oy, shadow_rgb(rgb), alpha)
    _paint_mask(pixels, mask, x * scale + ox, y * scale + oy, rgb, alpha)
    return width
