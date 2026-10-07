"""Bitmap-font model built from an :class:`~rsg.core.assets.AssetSource` font page.

The 1.16.1 client renders HUD text with the bitmap font page
``assets/minecraft/textures/font/ascii.png`` (a 16 x 16 grid of 8 x 8 cells). Text is
drawn at integer GUI-scaled coordinates, so every glyph pixel becomes an exact
``scale x scale`` block on screen. That makes OCR a lookup problem instead of a
learning problem: we sample the screen back down to font resolution and match glyph
*columns* exactly.

Representation used everywhere in :mod:`rsg.perception.text`:

* one text line is a sequence of **column codes** (``uint8``); bit ``r`` of a code is
  font row ``r`` (row 0 = top of the glyph cell);
* a glyph is the column codes of its cell from column 0 up to its advance (ink
  columns followed by the blank spacing column(s)); the advance comes from
  :meth:`AssetSource.glyph_advances` exactly as the game measures it;
* the space character advances :data:`rsg.core.assets.SPACE_ADVANCE` blank columns.

Nothing here contains Mojang data: at run time the page comes from the user's jar
(:class:`~rsg.core.assets.JarAssetSource`), in tests from
:class:`~rsg.core.assets.SyntheticAssetSource`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable, Sequence

import cv2
import numpy as np

from rsg.core.assets import GLYPH_GRID, SPACE_ADVANCE, AssetSource

FONT_ROWS = 8
"""Rows of one glyph cell at font resolution (bits of a column code)."""

PRINTABLE_ASCII = "".join(chr(c) for c in range(33, 127))
"""Printable ASCII without the space; the characters the ascii.png page carries."""

DIGITS = "0123456789"


@dataclass(frozen=True, slots=True)
class Glyph:
    """One glyph of the font page at font resolution."""

    char: str
    bitmap: np.ndarray  # bool (FONT_ROWS, ink_width); column 0 is the cell's left edge
    advance: int  # columns the pen moves (ink width + spacing), from AssetSource.glyph_advances
    columns: bytes  # column codes over the full advance (ink columns, then blank spacing)

    @property
    def ink_width(self) -> int:
        return int(self.bitmap.shape[1])

    @property
    def leading_blank(self) -> int:
        """Blank columns before the first ink column (0 for most glyphs)."""
        for i, c in enumerate(self.columns):
            if c:
                return i
        return len(self.columns)

    @property
    def ink(self) -> int:
        return int(self.bitmap.sum())


def _cell_bits(page: np.ndarray, code: int) -> np.ndarray:
    """Bool (FONT_ROWS, FONT_ROWS) ink mask of one cell, resampled to 8 x 8 if needed."""
    h, w = page.shape[:2]
    cw, ch = w // GLYPH_GRID, h // GLYPH_GRID
    cx, cy = (code % GLYPH_GRID) * cw, (code // GLYPH_GRID) * ch
    alpha = page[cy : cy + ch, cx : cx + cw, 3]
    if (cw, ch) != (FONT_ROWS, FONT_ROWS):
        alpha = cv2.resize(alpha, (FONT_ROWS, FONT_ROWS), interpolation=cv2.INTER_AREA)
    return alpha > 0


def pack_columns(bits: np.ndarray) -> np.ndarray:
    """Pack a bool (rows, cols) array (rows <= 8) into uint8 column codes (bit r = row r)."""
    if bits.shape[0] > FONT_ROWS:
        raise ValueError("at most 8 font rows fit in a column code")
    if bits.shape[0] < FONT_ROWS:
        pad = np.zeros((FONT_ROWS - bits.shape[0], bits.shape[1]), dtype=bool)
        bits = np.vstack([bits, pad])
    return np.packbits(bits.astype(np.uint8), axis=0, bitorder="little")[0]


def unpack_columns(codes: np.ndarray | bytes) -> np.ndarray:
    """Inverse of :func:`pack_columns`: bool (FONT_ROWS, n)."""
    arr = np.frombuffer(codes, dtype=np.uint8) if isinstance(codes, (bytes, bytearray)) else np.asarray(codes, dtype=np.uint8)
    return np.unpackbits(arr[None, :], axis=0, bitorder="little").astype(bool)


class BitmapFont:
    """Glyph table for the printable ASCII range of a font page.

    Parameters
    ----------
    page:
        RGBA uint8 font page (16 x 16 cells).
    advances:
        256 per-code advances in font pixels (``AssetSource.glyph_advances``).
    source:
        Description of where the page came from (for logs and calibration records).
    """

    def __init__(self, page: np.ndarray, advances: Sequence[int], *, source: str = "unknown") -> None:
        if page.ndim != 3 or page.shape[2] != 4:
            raise ValueError("font page must be RGBA (H, W, 4)")
        if len(advances) < 128:
            raise ValueError("need at least 128 glyph advances")
        self.source = source
        self.space_advance = int(advances[32]) if advances[32] > 0 else SPACE_ADVANCE
        self._glyphs: dict[str, Glyph] = {}
        for code in range(33, 127):
            adv = int(advances[code])
            bits = _cell_bits(page, code)
            if adv <= 0 or not bits.any():
                continue
            cols = np.where(bits.any(axis=0))[0]
            ink_width = int(cols.max()) + 1
            bitmap = bits[:, :ink_width]
            codes = pack_columns(bitmap).tobytes()
            if adv < ink_width:  # advance shorter than ink: keep the ink, overlap the next glyph
                codes = codes[:adv]
            columns = codes + bytes(max(0, adv - len(codes)))
            self._glyphs[chr(code)] = Glyph(chr(code), bitmap, adv, columns)
        self._fingerprint = hashlib.sha256(np.ascontiguousarray(page[..., 3]).tobytes()).hexdigest()[:16]

    @classmethod
    def from_assets(cls, assets: AssetSource) -> "BitmapFont":
        """Build from an asset source (jar at run time, synthetic in tests)."""
        return cls(assets.font_page(), assets.glyph_advances(), source=assets.describe())

    # -- queries -------------------------------------------------------------------------------------------
    @property
    def fingerprint(self) -> str:
        """Short hash of the font page alpha (identifies the font in calibration records)."""
        return self._fingerprint

    def chars(self) -> str:
        """Every renderable non-space character, in code-point order."""
        return "".join(self._glyphs)

    def glyph(self, ch: str) -> Glyph | None:
        return self._glyphs.get(ch)

    def glyphs(self, charset: Iterable[str] | None = None) -> list[Glyph]:
        """Glyphs restricted to ``charset`` (all glyphs when None). Unknown characters are skipped."""
        if charset is None:
            return list(self._glyphs.values())
        return [g for ch in dict.fromkeys(charset) if ch != " " and (g := self._glyphs.get(ch)) is not None]

    def bold_glyphs(self, charset: Iterable[str] | None = None) -> list[Glyph]:
        """Bold variants: the client draws a bold glyph twice, one GUI unit apart, and
        advances one unit further (``Glyph.getBoldOffset() == 1`` for bitmap fonts)."""
        out = []
        for g in self.glyphs(charset):
            ink = np.frombuffer(g.columns, dtype=np.uint8)[: g.ink_width]
            bold = np.zeros(len(ink) + 1, dtype=np.uint8)
            bold[:-1] |= ink
            bold[1:] |= ink
            adv = g.advance + 1
            codes = bold.tobytes()[:adv]
            cols = codes + bytes(max(0, adv - len(codes)))
            out.append(Glyph(g.char, unpack_columns(bold).astype(bool), adv, cols))
        return out

    def supports(self, text: str) -> bool:
        return all(ch == " " or ch in self._glyphs for ch in text)

    def advance(self, ch: str) -> int:
        if ch == " ":
            return self.space_advance
        g = self._glyphs.get(ch)
        if g is None:
            raise KeyError(f"character {ch!r} is not in the font")
        return g.advance

    def text_width(self, text: str) -> int:
        """Width as the game's ``TextRenderer.getWidth`` reports it: the sum of advances."""
        return sum(self.advance(ch) for ch in text)

    def column_codes(self, text: str, *, bold: bool = False) -> bytes:
        """Column codes of ``text`` as rendered (no shadow) at font resolution.

        ``bold`` renders every glyph bold (drawn twice one unit apart, one unit wider; a
        bold space is one unit wider too).
        """
        out = bytearray()
        table = self._bold_table() if bold else self._glyphs
        for ch in text:
            if ch == " ":
                out += bytes(self.space_advance + (1 if bold else 0))
            else:
                g = table.get(ch)
                if g is None:
                    raise KeyError(f"character {ch!r} is not in the font")
                out += g.columns
        return bytes(out)

    def _bold_table(self) -> dict[str, Glyph]:
        tab = getattr(self, "_bold", None)
        if tab is None:
            tab = {g.char: g for g in self.bold_glyphs()}
            self._bold = tab
        return tab

    def text_bitmap(self, text: str, *, bold: bool = False) -> np.ndarray:
        """Bool (FONT_ROWS, text_width) ink mask of ``text`` at font resolution."""
        return unpack_columns(self.column_codes(text, bold=bold))
