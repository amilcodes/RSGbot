"""Where the game image sits inside a captured frame, and how to see through the pause dim.

Live captures differ from the synthetic screens in three ways this module handles:

* **Window chrome.** A capture of a windowed macOS client includes the title bar: 28 pt,
  i.e. 56 pixels on a Retina (backing scale 2) display, 28 on a non-Retina one (22 / 44
  on older macOS). The game image starts below it, so GUI-unit coordinates must be taken
  relative to that origin: 56 px is not a multiple of most GUI scales and an unaligned
  grid reads nothing. :func:`detect_title_bar` finds the bar from its pixels.
* **GUI scale.** "Auto" picks the largest scale that keeps 320 x 240 GUI units, which on a
  Retina window is far above the 2-4 the synthetic tests use (7 for a 2992 x 1800 game
  image). The scale must come from the content size, not the captured frame size.
* **The pause / menu dim.** Every 1.16.1 menu screen over a world (the Esc game menu,
  options, advancements, ...) first draws ``fillGradient(0, 0, w, h, 0xC0101010,
  0xD0101010)`` over the whole HUD, F3 and chat included. That is an affine map per row
  (``p' = (1 - a) p + a * 16`` with ``a`` going from 0xC0 / 255 at the top to 0xD0 / 255 at
  the bottom), so :func:`undim` inverts it exactly up to 8-bit rounding (about +-3 levels
  after inversion), which keeps the F3 / chat ink thresholds valid.
"""

from __future__ import annotations

import numpy as np

from ..text.render import argb_to_rgba
from .layout import PauseDimLayout

TITLE_BAR_CANDIDATES_PX: tuple[int, ...] = (56, 44, 28, 22)
"""macOS title-bar heights in pixels: 28 pt and 22 pt (pre-Big Sur) at backing scales 2 and 1."""


def _row_uniform(rows: np.ndarray, tol: int, frac: float) -> np.ndarray:
    """Per row: True when at least ``frac`` of its pixels lie within ``tol`` of the row median (grey)."""
    med = np.median(rows, axis=1, keepdims=True)
    close = (np.abs(rows.astype(np.int16) - med.astype(np.int16)) <= tol).all(axis=2)
    grey = (np.ptp(med[:, 0, :], axis=1) <= 8)
    return (close.mean(axis=1) >= frac) & grey


def detect_title_bar(pixels: np.ndarray, candidates: tuple[int, ...] = TITLE_BAR_CANDIDATES_PX) -> int:
    """Height in pixels of a window title bar at the top of ``pixels`` (0 when there is none).

    A title bar is a band of grey rows that are uniform apart from the title text and the
    window buttons (we ask for 80 % of each row near the row's median and grey), that ends
    in a separator row (a step of at least 10 levels within its last 3 rows after a flat
    stretch), and below which the game image starts with a visible change. The tallest
    candidate that fits wins.
    """
    if pixels.ndim != 3 or pixels.shape[0] < 2 * max(candidates):
        return 0
    w = pixels.shape[1]
    # ignore the rounded window corners
    margin = min(32, w // 16)
    for bar in sorted(candidates, reverse=True):
        band = pixels[: bar + 1, margin : w - margin]
        uni = _row_uniform(band[:bar], tol=4, frac=0.8)
        if uni.mean() < 0.9 or not uni[-4:].all():
            continue
        # the bar ends in a separator: one of its last rows steps away from the bar colour
        # (a fog-grey sky is row-uniform too, but changes smoothly)
        meds = np.median(band[bar - 8 : bar], axis=1).astype(np.int16)
        body = meds[0]
        if np.abs(meds[-3:] - body).max() < 10 or np.abs(meds[:-3] - body).max() > 3:
            continue
        last = np.median(band[bar - 1], axis=0)
        below = band[bar].astype(np.int16)
        # the first game row must differ from the bar's last row somewhere
        if np.abs(below - last.astype(np.int16)).max() < 12 and _row_uniform(band[bar : bar + 1], tol=4, frac=0.98).all():
            continue
        return bar
    return 0


def dim_alpha(height: int, layout: PauseDimLayout | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Per-row ``(alpha, colour)`` of the menu gradient over a game image ``height`` pixels tall.

    ``colour`` is (H, 3) BGR. The gradient is interpolated at pixel centres.
    """
    lay = layout or PauseDimLayout()
    r0, g0, b0, a0 = argb_to_rgba(lay.top_argb)
    r1, g1, b1, a1 = argb_to_rgba(lay.bottom_argb)
    t = (np.arange(height, dtype=np.float32) + 0.5) / max(1, height)
    alpha = a0 + (a1 - a0) * t
    top = np.array([b0, g0, r0], dtype=np.float32)
    bot = np.array([b1, g1, r1], dtype=np.float32)
    colour = top[None, :] + (bot - top)[None, :] * t[:, None]
    return alpha.astype(np.float32), colour


def undim(pixels: np.ndarray, layout: PauseDimLayout | None = None, *, full_height: int | None = None, row0: int = 0) -> np.ndarray:
    """Invert the menu gradient over a game image (BGR uint8).

    ``pixels`` is the game image, or a horizontal band of it starting at game-image row
    ``row0``, in which case ``full_height`` is the whole game image's height (the gradient
    spans it).
    """
    h = pixels.shape[0]
    alpha, colour = dim_alpha(full_height or (row0 + h), layout)
    alpha, colour = alpha[row0 : row0 + h], colour[row0 : row0 + h]
    gain = (1.0 / (1.0 - alpha))[:, None, None]
    offset = (alpha[:, None] * colour)[:, None, :] * gain - 0.5  # + 0.5 rounds on the uint8 cast
    out = pixels.astype(np.float32)
    out *= gain
    out -= offset
    np.clip(out, 0, 255, out=out)
    return out.astype(np.uint8)


def dim_pixels(pixels: np.ndarray, layout: PauseDimLayout | None = None) -> np.ndarray:
    """Apply the menu gradient (synthetic screens and tests)."""
    h = pixels.shape[0]
    alpha, colour = dim_alpha(h, layout)
    a = alpha[:, None, None]
    out = pixels.astype(np.float32) * (1.0 - a) + a * colour[:, None, :]
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


def dim_consistent(pixels: np.ndarray, layout: PauseDimLayout | None = None, *, full_height: int, row0: int = 0) -> np.ndarray:
    """Per pixel of a band (starting at game-image row ``row0``): True when the pixel can be
    a scene under the menu gradient (each channel within ``[a*C, a*C + (1-a)*255]`` +- margin).

    Anything drawn after the gradient (the screen's buttons, title, tooltips, toasts) is opaque
    and almost never inside those bounds: a False pixel is a widget, a True band is not covered
    by one.
    """
    lay = layout or PauseDimLayout()
    h = pixels.shape[0]
    alpha, colour = dim_alpha(full_height, lay)
    a = alpha[row0 : row0 + h][:, None, None]
    lo = a * colour[row0 : row0 + h][:, None, :] - lay.margin
    hi = lo + (1.0 - a) * 255.0 + 2 * lay.margin
    px = pixels.astype(np.float32)
    return ((px >= lo) & (px <= hi)).all(axis=2)


def dim_present(pixels: np.ndarray, layout: PauseDimLayout | None = None, *, stride: int = 8) -> bool:
    """True when every sampled pixel is consistent with the menu gradient over some scene.

    Under the gradient each channel lies in ``[a * c, a * c + (1 - a) * 255]``; a frame
    with brighter pixels anywhere outside widgets cannot be dimmed. Widgets drawn on top
    (buttons, title text) break this, so the test only rejects: it uses the left and right
    fifths of the image, where the game menu draws nothing.
    """
    lay = layout or PauseDimLayout()
    h, w = pixels.shape[:2]
    if h == 0 or w == 0:
        return False
    alpha, colour = dim_alpha(h, lay)
    cols = np.r_[0 : w // 5 : stride, w - w // 5 : w : stride]
    rows = np.arange(0, h, stride)
    sample = pixels[np.ix_(rows, cols)].astype(np.float32)
    a = alpha[rows][:, None, None]
    lo = a * colour[rows][:, None, :] - lay.margin
    hi = lo + (1.0 - a) * 255.0 + 2 * lay.margin
    inside = ((sample >= lo) & (sample <= hi)).all(axis=2)
    return bool(inside.mean() >= lay.present_min)
