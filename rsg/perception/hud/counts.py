"""Stack counts: right-aligned digits with a drop shadow at the bottom right of a slot.

``ItemRenderer.renderGuiItemOverlay`` (1.16.1) draws the count of a stack larger than
one in white with the font's drop shadow, right-aligned so that the string's advance
ends at ``x + 17`` and with its top at ``y + 9`` (``(x, y)`` = the item's top-left in
GUI units). The digits are drawn on top of the icon, so they are pixel exact: every
ink pixel is white and every shadow pixel not covered by ink is the shadow grey
(each channel ``(255 & 0xFC) >> 2``).

:class:`CountReader` verifies candidate strings right to left (last digit, then an
optional leading digit) against that exact pattern, using the font's own glyphs. A
count is only ever reported when the full ink-and-shadow pattern matches; the
caller decides that "no count" means 1 only if the item icon explains the whole
count area (see :class:`rsg.perception.hud.slots.SlotReader`).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from rsg.core.knowledge import FactBase

from ..text.font import DIGITS, BitmapFont
from .sprites import sample_centres

WHITE, SHADOW, OTHER = 1, 2, 0
SHADOW_GREY = (255 & 0xFC) >> 2  # the font shadow of white text
RIGHT_EDGE = 17  # advance ends at x + 17
TOP = 9  # text top at y + 9
REGION_X0 = -4  # sampled columns relative to the item x
REGION_W = 23
REGION_ROWS = 10

MAX_STACK_FACT_ID = "item.max_stack_size"
"""FactBase id of the largest stack size (1.16.1: 64). Not in the core fact base yet (core change
request in docs/modules/perception_hud_gui.md); :data:`FALLBACK_MAX_STACK` is used until it is."""
FALLBACK_MAX_STACK = 64
"""Documented fallback for :data:`MAX_STACK_FACT_ID` when no fact base (or no such fact) is given."""


def max_stack_from_facts(facts: FactBase | None) -> int:
    """The largest stack count the client can draw, from the fact base when it carries it."""
    if facts is not None and MAX_STACK_FACT_ID in facts:
        try:
            return int(facts.num(MAX_STACK_FACT_ID))
        except (TypeError, ValueError, LookupError):
            pass
    return FALLBACK_MAX_STACK


@dataclass(frozen=True)
class CountRead:
    """Result of reading the count area of one slot."""

    count: int | None  # the verified count, or None when no count string is drawn / readable
    text: str | None
    mask: np.ndarray  # bool (16, 16): item-area pixels covered by the verified digits and shadow
    suspicious: bool  # count-like ink present that no candidate explains
    candidate: str | None = None  # a verified string with white ink to its left (a damaged leading digit, or icon pixels)
    candidate_mask: np.ndarray | None = None  # item-area pixels of the candidate's digits and shadow
    residue: np.ndarray | None = None  # item-area white pixels left of the candidate

    @staticmethod
    def blank() -> "CountRead":
        return CountRead(None, None, np.zeros((16, 16), bool), False)

    def confirmed(self) -> "CountRead":
        """The candidate accepted as the count (the caller showed the residue is icon, not digit, ink)."""
        assert self.candidate is not None and self.candidate_mask is not None
        return CountRead(int(self.candidate), self.candidate, self.candidate_mask, False)


class CountReader:
    """Reads stack counts with exact glyph verification (digits only)."""

    def __init__(self, font: BitmapFont, *, ink_min: int = 215, shadow_tol: int = 40, max_count: int | None = None, facts: FactBase | None = None) -> None:
        self.font = font
        self.ink_min = ink_min
        self.shadow_tol = shadow_tol
        self.max_count = max_count if max_count is not None else max_stack_from_facts(facts)
        self._glyphs: dict[str, np.ndarray] = {}
        for d in DIGITS:
            g = font.glyph(d)
            if g is not None:
                self._glyphs[d] = np.asarray(font.text_bitmap(d), dtype=bool)

    def classify(self, pixels: np.ndarray, x: int, y: int, scale: int, highlight: float = 0.0) -> np.ndarray:
        """Int grid (REGION_ROWS, REGION_W) of WHITE / SHADOW / OTHER around the count area."""
        rgb = sample_centres(pixels, x + REGION_X0, y + TOP, REGION_W, REGION_ROWS, scale)
        # the hover highlight covers only the 16 x 16 item area; the shadow overhangs it by a unit
        shadow = np.full((REGION_ROWS, REGION_W, 1), float(SHADOW_GREY), np.float32)
        if highlight > 0:
            shadow[: 16 - TOP, -REGION_X0 : -REGION_X0 + 16] = SHADOW_GREY + (255.0 - SHADOW_GREY) * highlight
        with np.errstate(invalid="ignore"):
            white = (rgb >= self.ink_min).all(axis=-1)
            shad = (np.abs(rgb - shadow) <= self.shadow_tol).all(axis=-1) & ~white
        out = np.full(white.shape, OTHER, np.int8)
        out[white] = WHITE
        out[shad] = SHADOW
        return out

    def _fits(self, grid: np.ndarray, text: str) -> tuple[bool, np.ndarray, np.ndarray]:
        """Does ``text`` drawn right-aligned explain its pixels? Returns (ok, ink, shadow) masks on the grid."""
        bitmap = self.font.text_bitmap(text).astype(bool)
        width = bitmap.shape[1]
        x0 = RIGHT_EDGE - width - REGION_X0  # grid column of the string's first column
        ink = np.zeros(grid.shape, bool)
        if x0 < 0 or x0 + width + 1 > grid.shape[1]:
            return False, ink, ink
        rows = min(bitmap.shape[0], grid.shape[0] - 1)
        ink[0:rows, x0 : x0 + width] = bitmap[:rows]
        sh = np.zeros(grid.shape, bool)
        sh[1 : rows + 1, x0 + 1 : x0 + width + 1] = bitmap[:rows]
        sh &= ~ink
        if not ink.any():
            return False, ink, sh
        ok = bool((grid[ink] == WHITE).all() and (grid[sh] == SHADOW).all())
        return ok, ink, sh

    def read(self, pixels: np.ndarray, x: int, y: int, scale: int, *, highlight: float = 0.0) -> CountRead:
        grid = self.classify(pixels, x, y, scale, highlight)
        found: list[tuple[str, np.ndarray, np.ndarray]] = []
        for last in DIGITS:
            if last not in self._glyphs:
                continue
            ok, ink, sh = self._fits(grid, last)
            if not ok:
                continue
            longer = []
            for first in DIGITS[1:]:
                text = first + last
                if int(text) > self.max_count:
                    continue
                ok2, ink2, sh2 = self._fits(grid, text)
                if ok2:
                    longer.append((text, ink2, sh2))
            found.extend(longer if longer else [(last, ink, sh)])
        if found:
            top = max(len(f[0]) for f in found)
            best = [f for f in found if len(f[0]) == top]
            if len({f[0] for f in best}) > 1:
                # a glyph whose strokes are a subset of another's ("3" inside "8", "13" inside "18") also
                # fits: the candidate whose ink covers every other candidate's ink explains the most
                sup = [f for f in best if all(not (o[1] & ~f[1]).any() for o in best)]
                if len({f[0] for f in sup}) != 1:
                    return CountRead(None, None, np.zeros((16, 16), bool), True)  # ambiguous glyph sequence
                best = sup
            text, ink, sh = best[0]
            residue = self._residue_left_of(grid, text)
            if residue.any():
                # white ink left of the string: a damaged leading digit (never a shorter count) unless the
                # slot reader shows the icon explains those pixels (light icon pixels over a dark slot)
                cand = text if int(text) >= 2 else None
                return CountRead(None, None, np.zeros((16, 16), bool), True, cand,
                                 self._to_item_mask(ink | sh) if cand else None, self._to_item_mask(residue))
            if int(text) >= 2:
                return CountRead(int(text), text, self._to_item_mask(ink | sh), False)
        # suspicious: white pixels with a shadow partner one unit down-right
        w = grid == WHITE
        partner = np.zeros_like(w)
        partner[:-1, :-1] = grid[1:, 1:] == SHADOW
        # only inside the item area (neighbouring frames and selection borders are not digits)
        area = np.zeros_like(w)
        area[: 16 - TOP, -REGION_X0 : -REGION_X0 + 16] = True
        ink = w & partner & area
        suspicious = int(ink.sum()) >= 3
        if not suspicious:
            return CountRead(None, None, np.zeros((16, 16), bool), False)
        # the ink, for the slot reader to test against the recognised icon (white icon pixels next to
        # grey ones, e.g. a feather or string, look like a digit fragment)
        return CountRead(None, None, np.zeros((16, 16), bool), True, residue=self._to_item_mask(ink))

    def _residue_left_of(self, grid: np.ndarray, text: str) -> np.ndarray:
        """White ink with a shadow partner (one unit down-right) in the columns left of ``text``.

        Only the area a further digit would occupy is searched (inside the 16 x 16 item area:
        glyph rows ``0 .. 16 - TOP - 1``), so a white icon pixel elsewhere, or the slot frame's
        light edge just below the item area, does not veto a count.
        """
        width = int(self.font.text_bitmap(text).shape[1])
        x0 = RIGHT_EDGE - width - REGION_X0
        lo = max(-REGION_X0, x0 - self.font.text_width("0") - 1)
        w = grid == WHITE
        if x0 <= lo:
            return np.zeros_like(w)
        partner = np.zeros_like(w)
        partner[:-1, :-1] = grid[1:, 1:] == SHADOW
        region = np.zeros_like(w)
        region[0 : 16 - TOP, lo:x0] = True
        return w & partner & region

    @staticmethod
    def _to_item_mask(grid_mask: np.ndarray) -> np.ndarray:
        """Project a grid mask onto the 16 x 16 item area (grid row 0 = item row TOP)."""
        out = np.zeros((16, 16), bool)
        rows = 16 - TOP
        cols = slice(-REGION_X0, -REGION_X0 + 16)
        out[TOP:16] = grid_mask[:rows, cols]
        return out
