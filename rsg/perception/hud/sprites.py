"""Sprite sheets, frame sampling and interval matching shared by the HUD and GUI readers.

**Sampling.** HUD and GUI elements are drawn at integer GUI coordinates, so every
sprite texel covers an exact ``scale x scale`` block of screen pixels.
:func:`sample_centres` reads the centre pixel of every block of a GUI-unit rectangle
(exact for sprites and flat item icons); :func:`sample_area` averages each block (used
for 3-D block icons, which are rasterised at screen resolution).

**Interval matching.** A sprite drawn over something we cannot see (the world behind a
translucent hotbar, the scene behind a heart's transparent pixels) does not predict a
single colour. :class:`Interval` carries, per pixel and channel, the range of values
the screen can show: compositing a layer of colour ``c`` and alpha ``a`` over a range
``[lo, hi]`` gives ``[lo (1-a) + c a, hi (1-a) + c a]``. An unknown scene is
``[0, 255]``; an opaque layer collapses the range to its colour. A pixel *agrees* with
a hypothesis when every channel lies inside the range widened by a tolerance, and only
*constrained* pixels (range narrower than half the scale) are counted. This one rule
covers opaque panels, translucent hotbars, sprites with transparent texels and
highlighted (hovered) slots.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Hashable

import cv2
import numpy as np

from .layout import SpriteRef
from .textures import TextureSource, to_rgba

SHEET_UNITS = 256  # vanilla GUI sheets are laid out on a 256 x 256 texel grid


class SpriteSheets:
    """Cached GUI sheets from a :class:`TextureSource`; sprites cut by :class:`SpriteRef`."""

    def __init__(self, textures: TextureSource) -> None:
        self.textures = textures
        self._sheets: dict[str, np.ndarray | None] = {}
        self._cut: dict[SpriteRef, np.ndarray | None] = {}
        self.derived: dict[Hashable, Any] = {}  # products computed from the sheets (composites, intervals)

    def sheet(self, name: str) -> np.ndarray | None:
        if name not in self._sheets:
            tex = self.textures.texture(f"gui/{name}")
            self._sheets[name] = None if tex is None else to_rgba(tex)
        return self._sheets[name]

    def has(self, name: str) -> bool:
        return self.sheet(name) is not None

    def sprite(self, ref: SpriteRef) -> np.ndarray | None:
        """RGBA float32 (h, w, 4) in 0..255 at one texel per GUI unit, or None when the sheet is missing."""
        if ref in self._cut:
            return self._cut[ref]
        sheet = self.sheet(ref.sheet)
        out: np.ndarray | None = None
        if sheet is not None:
            k = max(1, sheet.shape[1] // SHEET_UNITS)  # high-resolution packs: k texels per unit
            crop = sheet[ref.v * k : (ref.v + ref.h) * k, ref.u * k : (ref.u + ref.w) * k]
            if crop.shape[0] == ref.h * k and crop.shape[1] == ref.w * k:
                if k > 1:
                    crop = cv2.resize(crop, (ref.w, ref.h), interpolation=cv2.INTER_AREA)
                out = crop.astype(np.float32)
        self._cut[ref] = out
        return out

    def require(self, ref: SpriteRef) -> np.ndarray:
        s = self.sprite(ref)
        if s is None:
            raise KeyError(f"sprite {ref} unavailable (sheet {ref.sheet!r} missing)")
        return s


# -- sampling --------------------------------------------------------------------------------------------------


def sample_centres(pixels: np.ndarray, x: int, y: int, w: int, h: int, scale: int) -> np.ndarray:
    """RGB float32 (h, w, 3) of the centre pixel of each GUI unit; NaN outside the frame.

    ``pixels`` is the BGR game image; ``(x, y)`` is the rectangle's top-left in GUI units.
    """
    H, W = pixels.shape[:2]
    off = scale // 2
    if x >= 0 and y >= 0 and (y + h - 1) * scale + off < H and (x + w - 1) * scale + off < W:
        # fast path: a strided view of the block centres (no fancy indexing)
        y0, x0 = y * scale + off, x * scale + off
        block = pixels[y0 : y0 + (h - 1) * scale + 1 : scale, x0 : x0 + (w - 1) * scale + 1 : scale]
        return block[..., ::-1].astype(np.float32)
    ys = _clip_partial((y + np.arange(h)) * scale, scale, H)
    xs = _clip_partial((x + np.arange(w)) * scale, scale, W)
    out = np.full((h, w, 3), np.nan, dtype=np.float32)
    vy = (ys >= 0) & (ys < H)
    vx = (xs >= 0) & (xs < W)
    if vy.any() and vx.any():
        block = pixels[np.ix_(ys[vy], xs[vx])]
        out[np.ix_(vy, vx)] = block[..., ::-1].astype(np.float32)
    return out


def _clip_partial(starts: np.ndarray, scale: int, limit: int) -> np.ndarray:
    """Sample positions for blocks starting at ``starts``: the block centre, or, for a block that the
    frame edge cuts (the client's ceil-rounded scaled size puts the last GUI row partly below a window
    whose height is not a multiple of the scale), the visible pixel nearest the centre. Blocks wholly
    outside the frame get an out-of-range position (read as NaN)."""
    centre = starts + scale // 2
    ends = starts + scale  # exclusive
    partial_hi = (centre >= limit) & (starts < limit)
    partial_lo = (centre < 0) & (ends > 0)
    out = np.where(partial_hi, limit - 1, centre)
    return np.where(partial_lo, 0, out)


def sample_area(pixels: np.ndarray, x: int, y: int, w: int, h: int, scale: int) -> np.ndarray:
    """RGB float32 (h, w, 3), each GUI unit averaged over its ``scale x scale`` block; NaN outside."""
    H, W = pixels.shape[:2]
    x0, y0 = x * scale, y * scale
    x1, y1 = x0 + w * scale, y0 + h * scale
    if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
        out = np.full((h, w, 3), np.nan, dtype=np.float32)
        cx0, cy0 = max(0, x0), max(0, y0)
        cx1, cy1 = min(W, x1), min(H, y1)
        if cx1 <= cx0 or cy1 <= cy0:
            return out
        # fall back to centre sampling for partially visible rectangles
        return sample_centres(pixels, x, y, w, h, scale)
    crop = pixels[y0:y1, x0:x1].astype(np.float32)
    if scale > 1:
        crop = crop.reshape(h, scale, w, scale, 3).mean(axis=(1, 3))
    return crop[..., ::-1]


def sample_native(pixels: np.ndarray, x: int, y: int, w: int, h: int, scale: int) -> np.ndarray | None:
    """RGB float32 (h * scale, w * scale, 3): every screen pixel of a GUI rectangle; None when not fully inside."""
    H, W = pixels.shape[:2]
    x0, y0 = x * scale, y * scale
    x1, y1 = x0 + w * scale, y0 + h * scale
    if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
        return None
    return pixels[y0:y1, x0:x1, ::-1].astype(np.float32)


# -- interval model --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Interval:
    """Per-pixel, per-channel range of possible screen values (RGB, 0..255)."""

    lo: np.ndarray  # float32 (h, w, 3)
    hi: np.ndarray  # float32 (h, w, 3)

    @classmethod
    def unknown(cls, h: int, w: int) -> "Interval":
        return cls(np.zeros((h, w, 3), np.float32), np.full((h, w, 3), 255.0, np.float32))

    @classmethod
    def exact(cls, rgb: np.ndarray) -> "Interval":
        rgb = np.asarray(rgb, dtype=np.float32)
        return cls(rgb, rgb)

    @classmethod
    def solid(cls, h: int, w: int, rgb: tuple[int, int, int]) -> "Interval":
        arr = np.broadcast_to(np.asarray(rgb, np.float32), (h, w, 3)).copy()
        return cls(arr, arr)

    @property
    def shape(self) -> tuple[int, int]:
        return self.lo.shape[0], self.lo.shape[1]

    def over(self, layer: np.ndarray, alpha_scale: float = 1.0) -> "Interval":
        """Composite an RGBA layer (0..255, same h x w) on top of this interval."""
        a = (layer[..., 3:4] / 255.0) * alpha_scale
        c = layer[..., :3]
        return Interval(self.lo * (1 - a) + c * a, self.hi * (1 - a) + c * a)

    def fill(self, rgb: tuple[int, int, int], alpha: float) -> "Interval":
        """Composite a uniform colour with the given alpha (e.g. a slot highlight)."""
        c = np.asarray(rgb, np.float32)
        return Interval(self.lo * (1 - alpha) + c * alpha, self.hi * (1 - alpha) + c * alpha)

    def paste(self, other: "Interval", x: int, y: int) -> "Interval":
        """A copy with ``other`` written at (x, y) (clipped)."""
        lo, hi = self.lo.copy(), self.hi.copy()
        h, w = self.shape
        oh, ow = other.shape
        x0, y0, x1, y1 = max(0, x), max(0, y), min(w, x + ow), min(h, y + oh)
        if x1 > x0 and y1 > y0:
            lo[y0:y1, x0:x1] = other.lo[y0 - y : y1 - y, x0 - x : x1 - x]
            hi[y0:y1, x0:x1] = other.hi[y0 - y : y1 - y, x0 - x : x1 - x]
        return Interval(lo, hi)

    def crop(self, x: int, y: int, w: int, h: int) -> "Interval":
        return Interval(self.lo[y : y + h, x : x + w], self.hi[y : y + h, x : x + w])

    def constrained(self, max_width: float = 127.5) -> np.ndarray:
        """Bool (h, w): pixels whose range is narrow enough to be evidence."""
        return (self.hi - self.lo).max(axis=-1) <= max_width

    def agree(self, obs: np.ndarray, tol: float) -> np.ndarray:
        """Bool (h, w): every channel of ``obs`` within the widened range (NaN never agrees)."""
        with np.errstate(invalid="ignore"):
            d = np.maximum(self.lo - obs, obs - self.hi).max(axis=-1)
            return d <= tol  # NaN compares False

    def residual(self, obs: np.ndarray) -> np.ndarray:
        """Float (h, w): largest per-channel distance from ``obs`` to the range (NaN -> inf)."""
        d = np.maximum(self.lo - obs, obs - self.hi)
        d = np.maximum(d, 0.0).max(axis=-1)
        return np.where(np.isnan(d), np.inf, d)


@dataclass(frozen=True)
class MatchScore:
    """Agreement of an observation with one hypothesis."""

    agree: float  # fraction of constrained pixels that agree (0 when none are constrained)
    constrained: int  # number of constrained pixels considered
    agreeing: int

    @property
    def ok(self) -> bool:
        return self.constrained > 0

    @staticmethod
    def none() -> "MatchScore":
        return MatchScore(0.0, 0, 0)


def score(obs: np.ndarray, hyp: Interval, tol: float, mask: np.ndarray | None = None, max_width: float = 127.5) -> MatchScore:
    """Agreement of ``obs`` with ``hyp`` over constrained pixels (and ``mask`` when given)."""
    c = hyp.constrained(max_width)
    if mask is not None:
        c = c & mask
    n = int(c.sum())
    if n == 0:
        return MatchScore.none()
    a = int((hyp.agree(obs, tol) & c).sum())
    return MatchScore(a / n, n, a)


def opaque_mask(rgba: np.ndarray, threshold: float = 127.5) -> np.ndarray:
    return rgba[..., 3] >= threshold


def rgb_of(rgba: np.ndarray) -> np.ndarray:
    return rgba[..., :3]
