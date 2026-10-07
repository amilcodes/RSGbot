"""TextReader: read bitmap-font text lines from frames.

Two entry points:

* fixed-layout reads (:meth:`TextReader.read_line`, :meth:`TextReader.read_segments`)
  used by the overlay parsers, which know where the game draws each line; and
* :meth:`TextReader.read_lines` ``(frame, region) -> list[(text, confidence)]``, a
  layout-free reader that finds text lines inside a pixel region by itself (used by
  M04 for labels and digits, by calibration probes and for diagnostics).

Every result carries a confidence in [0, 1]: 1.0 means every font pixel matched a
unique glyph sequence; ambiguous or damaged lines score lower, and lines that do not
decode at all return ``text=None``. Callers that turn text into numbers should require
``exact`` (see :mod:`rsg.perception.overlay.f3`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

import numpy as np

from rsg.core.observation import Frame, ScreenRect

from .decode import Decoded, LineDecoder, segments
from .font import FONT_ROWS, BitmapFont
from .ink import GridSample, InkMode, InkSpec, reduce_channels, resolve_threshold, sample_grid


@dataclass(frozen=True, slots=True)
class LineRead:
    """One decoded line (or segment) with where it was found and how it looked."""

    text: str | None
    confidence: float
    exact: bool
    alternatives: tuple[str, ...]
    x_px: int  # pixel x of the first glyph cell
    y_px: int  # pixel y of font row 0
    scale: int
    start_col: int  # font column (relative to the sampled band) of the first glyph
    end_col: int  # font column just past the last advance
    cost: int = 0
    rgb: tuple[int, int, int] | None = None  # median ink colour (RGB)
    level: float | None = None  # median reduced-channel value of the ink (brightness)

    @property
    def ok(self) -> bool:
        return self.text is not None

    def as_pair(self) -> tuple[str, float]:
        return (self.text or "", self.confidence)


def _pixels(frame: Frame | np.ndarray) -> np.ndarray:
    return frame.pixels if isinstance(frame, Frame) else frame


def _rect(region: ScreenRect | tuple[int, int, int, int] | None, w: int, h: int) -> tuple[int, int, int, int]:
    if region is None:
        return 0, 0, w, h
    if isinstance(region, ScreenRect):
        x, y, rw, rh = region.x, region.y, region.w, region.h
    else:
        x, y, rw, rh = region
    x0, y0 = max(0, int(x)), max(0, int(y))
    return x0, y0, max(0, min(w, int(x) + int(rw)) - x0), max(0, min(h, int(y) + int(rh)) - y0)


class TextReader:
    """Reads text drawn with one bitmap font. Decoders are cached per charset."""

    def __init__(self, font: BitmapFont, *, max_alternatives: int = 4) -> None:
        self.font = font
        self.max_alternatives = max_alternatives
        self._decoders: dict[tuple[str | None, bool], LineDecoder] = {}

    def decoder(self, charset: Iterable[str] | None = None, *, bold: bool = False) -> LineDecoder:
        """Cached decoder for ``charset``; ``bold`` adds bold glyph variants (chat formatting)."""
        cs = None if charset is None else "".join(sorted(set(charset)))
        key = (cs, bold)
        dec = self._decoders.get(key)
        if dec is None:
            dec = LineDecoder(self.font, cs, max_alternatives=self.max_alternatives, bold=bold)
            self._decoders[key] = dec
        return dec

    # -- low level ----------------------------------------------------------------------------------------
    def to_line(self, sample: GridSample, decoded: Decoded, mode: InkMode, offset_col: int = 0, *, stats: bool = True) -> LineRead:
        """Wrap a decode of ``sample`` columns (shifted by ``offset_col``) into a :class:`LineRead`.

        ``stats`` computes the ink colour and level (skip it when only the text matters).
        """
        s0, e0 = decoded.start + offset_col, decoded.end + offset_col
        want = stats and decoded.text is not None
        rgb = sample.ink_colour_rgb(s0, e0) if want else None
        level = sample.ink_level(mode, s0, e0) if want else None
        return LineRead(
            text=decoded.text,
            confidence=decoded.confidence,
            exact=decoded.exact,
            alternatives=decoded.alternatives,
            x_px=sample.col_to_px(s0),
            y_px=sample.y0,
            scale=sample.scale,
            start_col=s0,
            end_col=e0,
            cost=decoded.cost,
            rgb=rgb,
            level=level,
        )

    def decode_span(
        self,
        sample: GridSample,
        c0: int,
        c1: int,
        *,
        mode: InkMode,
        starts: Sequence[int] | None = None,
        charset: Iterable[str] | None = None,
        approximate: bool = True,
        free_gaps: bool = False,
        stats: bool = True,
        bold: bool = False,
    ) -> LineRead:
        """Decode columns ``[c0, c1)`` of a sampled band (``starts`` are absolute columns)."""
        dec = self.decoder(charset, bold=bold)
        codes = sample.codes[c0:c1]
        rel = None if starts is None else [s - c0 for s in starts]
        decoded = dec.decode(codes, rel, approximate=approximate, free_gaps=free_gaps)
        return self.to_line(sample, decoded, mode, offset_col=c0, stats=stats)

    # -- fixed layout --------------------------------------------------------------------------------------
    def read_line(
        self,
        frame: Frame | np.ndarray,
        x_px: int,
        y_px: int,
        scale: int,
        *,
        n_cols: int | None = None,
        ink: InkSpec = InkSpec(),
        charset: Iterable[str] | None = None,
        exact_start: bool = True,
        approximate: bool = True,
        free_gaps: bool = False,
    ) -> LineRead:
        """Read one line whose first glyph cell starts at pixel ``(x_px, y_px)``.

        ``exact_start`` pins the first glyph to ``x_px`` (left-aligned HUD text). When
        the pinned start does not decode exactly, a free start is tried as well.
        """
        px = _pixels(frame)
        w = px.shape[1]
        n = n_cols if n_cols is not None else max(0, (w - x_px) // scale)
        sample = sample_grid(px, x_px, y_px, n, scale, ink)
        dec = self.decoder(charset)
        first = dec.decode(sample.codes, [0] if exact_start else None, approximate=False, free_gaps=free_gaps)
        if first.text is None and exact_start:
            first = dec.decode(sample.codes, None, approximate=False, free_gaps=free_gaps)
        if first.text is None and approximate:
            first = dec.decode(sample.codes, [0] if exact_start else None, approximate=True, free_gaps=free_gaps)
        return self.to_line(sample, first, ink.mode)

    def read_segments(
        self,
        frame: Frame | np.ndarray,
        y_px: int,
        scale: int,
        *,
        x_px: int = 0,
        n_cols: int | None = None,
        ink: InkSpec = InkSpec(),
        min_gap: int = 13,
        charset: Iterable[str] | None = None,
        approximate: bool = True,
        free_gaps: bool = False,
        threshold: int | None = None,
    ) -> list[LineRead]:
        """Read every text segment of one band (segments are split by >= ``min_gap`` blank columns)."""
        px = _pixels(frame)
        w = px.shape[1]
        n = n_cols if n_cols is not None else max(0, (w - x_px) // scale)
        sample = sample_grid(px, x_px, y_px, n, scale, ink, threshold=threshold)
        return self.segments_of(sample, ink.mode, min_gap=min_gap, charset=charset, approximate=approximate, free_gaps=free_gaps)

    def segments_of(
        self,
        sample: GridSample,
        mode: InkMode,
        *,
        min_gap: int,
        charset: Iterable[str] | None = None,
        approximate: bool = True,
        free_gaps: bool = False,
        keep: Sequence[tuple[int, int]] | None = None,
    ) -> list[LineRead]:
        """Decode the ink segments of an already sampled band (optionally only ``keep`` spans)."""
        out: list[LineRead] = []
        dec = self.decoder(charset)
        lead = dec.max_leading_blank
        for s, e in keep if keep is not None else segments(sample.codes, min_gap):
            c0 = max(0, s - lead)
            c1 = min(sample.n_cols, e + dec.max_advance)
            out.append(self.decode_span(sample, c0, c1, mode=mode, charset=charset, approximate=approximate, free_gaps=free_gaps))
        return out

    # -- layout free -------------------------------------------------------------------------------------
    def read_lines(
        self,
        frame: Frame | np.ndarray,
        region: ScreenRect | tuple[int, int, int, int] | None = None,
        *,
        scale: int | None = None,
        ink: InkSpec | None = None,
        charset: Iterable[str] | None = None,
        min_gap: int | None = None,
        approximate: bool = True,
        free_gaps: bool = True,
    ) -> list[tuple[str, float]]:
        """Find and read every text line inside ``region`` (pixels; whole frame when None).

        Lines must be separated by at least one blank pixel row (true for every HUD
        text with a 9-unit line pitch). The scale comes from ``scale``, else the
        frame's ``gui_scale``, else it is searched (1-4). Returns ``(text, confidence)``
        top to bottom, left to right; undecodable bands are omitted.
        """
        return [r.as_pair() for r in self.find_lines(frame, region, scale=scale, ink=ink, charset=charset, min_gap=min_gap, approximate=approximate, free_gaps=free_gaps)]

    def find_lines(
        self,
        frame: Frame | np.ndarray,
        region: ScreenRect | tuple[int, int, int, int] | None = None,
        *,
        scale: int | None = None,
        ink: InkSpec | None = None,
        charset: Iterable[str] | None = None,
        min_gap: int | None = None,
        approximate: bool = True,
        free_gaps: bool = True,
    ) -> list[LineRead]:
        """Like :meth:`read_lines` but returns full :class:`LineRead` records."""
        px = _pixels(frame)
        h, w = px.shape[:2]
        x0, y0, rw, rh = _rect(region, w, h)
        if rw == 0 or rh == 0:
            return []
        spec = ink or InkSpec(mode=InkMode.MIN, threshold=None, otsu_floor=96)
        crop = px[y0 : y0 + rh, x0 : x0 + rw]
        reduced = reduce_channels(crop, spec.mode)
        level = resolve_threshold(reduced, spec)
        mask = reduced >= level
        rows = np.flatnonzero(mask.any(axis=1))
        if rows.size == 0:
            return []
        fixed = InkSpec(mode=spec.mode, threshold=level, block_fraction=spec.block_fraction)
        scales = [scale] if scale else ([frame.gui_scale] if isinstance(frame, Frame) and frame.gui_scale else [1, 2, 3, 4])
        runs = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
        out: list[LineRead] = []
        for run in runs:
            r0, r1 = int(run[0]), int(run[-1]) + 1
            cols = np.flatnonzero(mask[r0:r1].any(axis=0))
            c_first = int(cols[0])
            best: list[LineRead] | None = None
            best_key: tuple[float, int] | None = None
            for s in scales:
                if r1 - r0 > FONT_ROWS * s:
                    continue
                for k in range(FONT_ROWS):
                    top = r0 - k * s
                    if top + FONT_ROWS * s < r1:
                        continue
                    if (r0 - top) % s:
                        continue
                    lead = self.decoder(charset).max_leading_blank
                    n_cols = (rw - c_first) // s + lead
                    sample = sample_grid(px, x0 + c_first - lead * s, y0 + top, n_cols, s, fixed)
                    if not sample.codes.any():
                        continue
                    gap = min_gap if min_gap is not None else 3 * self.font.space_advance + 1
                    reads = self.segments_of(sample, spec.mode, min_gap=gap, charset=charset, approximate=approximate, free_gaps=free_gaps)
                    reads = [r for r in reads if r.text]
                    if not reads:
                        continue
                    score = (sum(r.confidence for r in reads) / len(reads), -sum(r.cost for r in reads))
                    if best_key is None or score > best_key:
                        best, best_key = reads, score
                    if score[0] >= 1.0:
                        break
                if best_key is not None and best_key[0] >= 1.0:
                    break
            if best:
                out.extend(best)
        return out
