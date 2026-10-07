"""F3 debug-screen reader and parser -> :class:`rsg.core.observation.F3Readout`.

Reading (:class:`F3Reader`): the 1.16.1 debug screen draws its left and right columns
on the same 9-unit line grid, each non-empty line on a translucent grey box, text
0xE0E0E0 without shadow. Each band is sampled once across the whole width, split into
ink segments, and a segment is attributed to the left column if its first glyph starts
at ``left_x`` and to the right column if its last advance ends exactly
``right_margin`` units before the scaled width. Both anchors are verified on the
decoded text, which is what keeps truncated (partially occluded) lines out.

Parsing (:func:`parse_f3`): lines are recognised by content, not position (the line
count varies with "Waiting for chunk...", shaders, targeted block/fluid/entity). Rules:

* numbers come only from bit-exact, unambiguous lines (calibration ``policy``);
* XYZ fields must carry the format's decimals (a missing trailing digit is a truncated
  read, not a coarser number);
* cross-checks: Block = floor(XYZ) within half a printed digit, and the Chunk line's
  in-chunk offsets and chunk coordinates agree with Block. A disagreeing pair whose
  odd line cannot be identified by a third line is dropped as a whole; a line whose
  right end was not verified (``TextLine.end_verified``: its trailing field may have
  lost glyphs to an occluder) is kept only when a verified line corroborates it.
  Facing must agree with its cardinal and axis text;
* fields at the end of a left line (Block z, Chunk cz, Biome id, the last SC group)
  need a verified line end or corroboration (a Biome id is also accepted when no
  biome id in the language table extends it, so no cut-off read can produce it);
* values outside the plausibility limits, unknown dimensions, non-vanilla ids and (with a
  language table) ids without a language key are UNKNOWN;
* an F3 screen from another game version is refused as a whole.

Field formats parsed (1.16.1): ``XYZ: %.3f / %.5f / %.3f``, ``Block: x y z``,
``Chunk: rx ry rz in cx cy cz``, ``Facing: <dir> (Towards <sign> <axis>) (yaw / pitch)``,
``<dimension id> FC: n``, ``E: a/b, ...``, ``C: .../... (s) D: n, ...``,
``SC: n, M: a, C: b, A: c, W: d, W: e, M: f``, ``Client Light: n (s sky, b block)``,
``Biome: id``, ``Local Difficulty: a // b (Day d)``, ``<n> fps ...``, and on the right
``Targeted Block: x, y, z`` / ``Targeted Fluid: x, y, z`` followed by the id line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Iterable, Sequence

import cv2
import numpy as np

from rsg.core.knowledge import FactBase
from rsg.core.observation import F3Readout, Frame, ObsChannel, Reading
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Cardinal, Dimension, Facing, Vec3, cardinal_from_yaw
from rsg.core.version import GAME_VERSION

from ..calibration.geometry import dim_consistent
from ..calibration.layout import F3Layout, ParserPolicy, PauseDimLayout, PlausibilityLimits
from ..calibration.store import CalibrationRecord, ThresholdLookup, bastion_threshold
from ..text.decode import Decoded, segments
from ..text.ink import GridSample, InkMode, reduce_channels, scaled_size
from ..text.lexicon import LangLexicon
from ..text.reader import LineRead, TextReader
from ..text.render import argb_to_rgba
from .base import OverlayContext, OverlaySource

# -- line model ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextLine:
    """A decoded line as the parser sees it.

    ``end_verified`` says the line's right end was seen to coincide with the end of its
    background box (so a trailing field cannot have been cut off by an occluder).
    """

    text: str
    confidence: float = 1.0
    exact: bool = True
    end_verified: bool = True

    @staticmethod
    def of(item: "TextLine | LineRead | str | None", end_verified: bool = True) -> "TextLine | None":
        if item is None:
            return None
        if isinstance(item, TextLine):
            return item
        if isinstance(item, str):
            return TextLine(item) if item else None
        if item.text is None:
            return None
        return TextLine(item.text, item.confidence, item.exact and not item.alternatives, end_verified)


@dataclass
class F3Lines:
    """Decoded F3 bands: ``left[i]`` / ``right[i]`` are band i's lines (None when empty / unreadable)."""

    left: list[LineRead | None] = field(default_factory=list)
    right: list[LineRead | None] = field(default_factory=list)
    left_end_verified: list[bool] = field(default_factory=list)
    scale: int = 0

    def left_text_lines(self) -> list[TextLine | None]:
        return [TextLine.of(r, v) for r, v in zip(self.left, self.left_end_verified)]

    def right_text_lines(self) -> list[TextLine | None]:
        return [TextLine.of(r) for r in self.right]


# -- reader ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DimEndProof:
    """What proves a left line's end when F3 is read through a menu's dim.

    Under a menu (Esc menu, options, a container) the screen's widgets are drawn *after* the
    dim and are the occluders of F3 lines (the game menu's buttons cut XYZ and Chunk at large
    GUI scales). They are opaque, so their pixels are not consistent with the gradient
    (:func:`~rsg.perception.calibration.geometry.dim_consistent`). A left line whose box
    padding column and the next glyph advance beyond it are ink-free and dim-consistent in the
    captured frame is therefore not cut by a widget. HUD elements drawn over F3 *before* the
    dim are excluded by position: the band must lie above the chat area (``max_y``) and the
    window left of the centred boss bar / title / action bar (``max_x``), both in GUI units.
    This proves an end where the scene beyond the box has the box's own blended colour (the
    statistical edge test then sees no step).
    """

    raw: np.ndarray  # the captured (dimmed) game image, same geometry as the undimmed pixels read
    layout: PauseDimLayout
    max_x: int
    max_y: int




def box_ceiling(layout: F3Layout) -> int:
    """Brightest value (any channel) a pixel under the translucent F3 box can have, plus margin."""
    r, g, b, a = argb_to_rgba(layout.box_argb)
    return int(np.ceil(a * max(r, g, b) + (1.0 - a) * 255.0)) + layout.box_margin


def box_floor(layout: F3Layout) -> int:
    """Darkest value (any channel) a pixel under the translucent F3 box can have, minus margin."""
    r, g, b, a = argb_to_rgba(layout.box_argb)
    return int(np.floor(a * min(r, g, b))) - layout.box_margin


def text_band(layout: F3Layout) -> tuple[int, int]:
    """The range (every channel) a pixel of F3 text can have after capture: the text grey +- ``box_margin``."""
    return min(layout.text_rgb) - layout.box_margin, max(layout.text_rgb) + layout.box_margin


class _BandOut:
    """The sensitive "maybe outside every box" test of one band, by font column (indexable like a bool array).

    The box-top row alone (``top_out``: any pixel brighter or darker than a box pixel can be) misses a
    column whose top row happens to fall on mid-tone scenery (a stone face, a tree, a shadow) while its
    lower rows are bright (a snow top, a lit edge): that scenery is "ink" by the fixed threshold, joins
    the line's segment and the line is lost (F3 unreadable on snowy mountains, C1 2026-10-07). So on
    first use the whole band is checked too: inside a box every unit block is either box (the
    translucent grey over any scene) or text (the F3 grey); a block that is neither puts its column
    outside. Computed lazily: only a segment with leftover ink consults it.
    """

    def __init__(self, top_out: np.ndarray, region: np.ndarray, darkest: np.ndarray, y: int, s: int, sw: int, pad: int, ceiling: int, floor: int, text: tuple[int, int]) -> None:
        self._top, self._region, self._darkest = top_out, region, darkest
        self._y, self._s, self._sw, self._pad = y, s, sw, pad
        self._ceiling, self._floor, self._text = ceiling, floor, text
        self._full: np.ndarray | None = None

    def full(self) -> np.ndarray:
        if self._full is None:
            y, s, sw = self._y, self._s, self._sw
            rows = slice(y * s, (y + 8) * s)
            dark = self._darkest[rows]
            bright = reduce_channels(self._region[rows], InkMode.MAX)
            if self._pad > 0:
                bright = np.pad(bright, ((0, 0), (0, self._pad)))
            n = dark.shape[0] // s
            if n == 0:
                self._full = self._top
                return self._full
            dark = dark[: n * s].reshape(n, s, sw, s).mean(axis=(1, 3))
            bright = bright[: n * s].reshape(n, s, sw, s).mean(axis=(1, 3))
            box_like = (bright <= self._ceiling) & (dark >= self._floor)
            text_like = (dark >= self._text[0]) & (bright <= self._text[1])
            self._full = self._top | ~(box_like | text_like).all(axis=0)
        return self._full

    def __getitem__(self, idx: object) -> np.ndarray:
        return self.full()[idx]  # type: ignore[index]


class F3Reader:
    """Finds and decodes the F3 left / right columns in a frame.

    Per band: one ink sampling across the whole width; columns whose box-top row
    (the unit row above the text, which inside a box holds only box pixels) is
    brighter or darker than any box pixel can be are outside every box, so their "ink"
    is scene and is discarded. This keeps bright scenery next to the text from
    corrupting lines, and proves where a box (hence a line) ends.
    """

    def __init__(self, reader: TextReader, layout: F3Layout) -> None:
        self.reader = reader
        self.layout = layout
        self.band_above: np.ndarray | None = None  # colour rows of the current band's box-top unit row
        self.dim_proof: DimEndProof | None = None  # set by read() while reading through a menu's dim
        if layout.ink_threshold <= box_ceiling(layout):
            raise ValueError("F3 ink threshold must be above the box ceiling")

    def _left(self, sample: GridSample, maybe_out: "_BandOut | np.ndarray", out_col: np.ndarray, seg_end: int, sw: int, right_start: int | None = None) -> tuple[LineRead | None, bool]:
        """Left-column line pinned at ``left_x``; returns the line and whether its end was verified.

        ``right_start`` is the first column of this band's right-column line when that line
        decoded exactly against its anchor: its ink is accounted for, so a left line that
        ends a few blank columns before it (no scene visible between the boxes) is still
        read, as a prefix with an unverified end.
        """
        lay = self.layout
        dec = self.reader.decoder(None)
        x = lay.left_x
        c1 = min(sw, seg_end + dec.max_advance)
        line = self.reader.decode_span(sample, x, c1, mode=InkMode.MIN, starts=[x], approximate=False, stats=False)
        if line.text is not None and line.start_col == x:
            # the box ends one unit after the text's advance: that padding column's top row
            # must look like box and the column beyond it like scene (an occluder that
            # covers the box edge as well as the text proves nothing)
            e = line.end_col
            if not (e + 1 < sw and not bool(out_col[e])):
                return line, False
            if self.dim_proof is not None:
                # through a menu's dim the screen's widgets are the occluders, and an undimmed widget
                # looks like "outside every box": no end proof counts unless no widget is there
                if not self.widget_free(sample, e):
                    return line, False
                return line, bool(out_col[e + 1]) or self.box_edge_fits(sample, e) or self.end_clear_under_dim(sample, e)
            return line, bool(out_col[e + 1]) or self.box_edge_fits(sample, e)
        # bright scenery right after the box: longest exact prefix whose leftover ink is outside any box
        sub = sample.codes[x:c1]
        found: list[tuple[str, int, int]] = []
        dec.exact(sub, [0], prefixes=found)
        ink_idx = np.flatnonzero(sub)
        by_end: dict[int, set[str]] = {}
        for text, _, end in found:
            by_end.setdefault(end, set()).add(text)
        for end in sorted(by_end, reverse=True):
            if end < len(sub) and sub[end]:
                continue  # the box column right after the text must be blank
            rest = ink_idx[ink_idx > end]
            if right_start is not None and x + end + 2 <= right_start:
                # the right line's ink is explained; the left box ends one unit after the left
                # text and the right box starts one unit before its text: two blank columns
                rest = rest[x + rest < right_start]
            if rest.size and not maybe_out[x + rest].all():
                continue
            texts = sorted(by_end[end])
            decoded = Decoded(text=texts[0], confidence=1.0 if len(texts) == 1 else 0.5, exact=True, alternatives=tuple(texts[1:]), start=0, end=end, ink_bits=int(np.count_nonzero(sub[:end])))
            return self.reader.to_line(sample, decoded, InkMode.MIN, offset_col=x, stats=False), False
        return None, False

    def box_edge_fits(self, sample: GridSample, e: int) -> bool:
        """Statistical box-end proof for a left line whose padding column is ``e``.

        The strict test needs the column after the box to be brighter or darker than any
        box pixel can be, which a mid-tone scene (a wall, a path) never is. Here the whole
        line-height column pair is compared: column ``e`` (box padding, no text) must be the
        box blended over the scene seen in column ``e + 1`` (``in = a * box + (1 - a) * out``
        per channel, within ``edge_fit_tolerance``), and clearly different from it (at least
        ``edge_min_step``). An occluder that hides trailing text and happens to continue the
        box this way would need the scene's own colour and to start exactly at a glyph edge.
        """
        lay = self.layout
        crop = sample.crop
        s = sample.scale
        if crop.ndim != 3 or self.band_above is None:
            return False
        # rows: the box's top unit row (above the text) and the 8 text rows
        band = np.concatenate([self.band_above, crop], axis=0)
        c0, c1, c2 = e * s, (e + 1) * s, (e + 2) * s
        if c2 > band.shape[1]:
            return False
        inside = band[:, c0:c1].reshape(-1, 3).astype(np.float32).mean(axis=0)
        outside = band[:, c1:c2].reshape(-1, 3).astype(np.float32).mean(axis=0)
        r, g, b, a = argb_to_rgba(lay.box_argb)
        box_bgr = np.array([b, g, r], dtype=np.float32)
        predicted = a * box_bgr + (1.0 - a) * outside
        fit = float(np.abs(inside - predicted).max())
        step = float(np.abs(inside - outside).max())
        return fit <= lay.edge_fit_tolerance and step >= lay.edge_min_step and step >= fit + lay.edge_min_step

    def _dim_window(self, sample: GridSample, e: int) -> tuple[int, int, int] | None:
        """``(y, c1, k)``: band row, end column (exclusive) and width of the window after padding column ``e``."""
        s = sample.scale
        y = sample.y0 // s
        k = self.reader.decoder(None).max_advance
        c1 = e + 1 + k
        return (y, c1, k) if y >= 1 else None

    def widget_free(self, sample: GridSample, e: int) -> bool:
        """Under a menu's dim: the box padding column ``e`` and one glyph advance beyond it are not
        covered by anything drawn after the dim (a widget), judged on the captured pixels."""
        proof = self.dim_proof
        win = self._dim_window(sample, e)
        if proof is None or win is None:
            return False
        y, c1, _ = win
        s = sample.scale
        y0, y1 = (y - 1) * s, (y + 8) * s
        x0, x1 = e * s, min(c1 * s, proof.raw.shape[1])
        band = proof.raw[y0:y1, x0:x1]
        if band.shape[0] != y1 - y0 or band.shape[1] < 2 * s:
            return False
        ok = dim_consistent(band, proof.layout, full_height=proof.raw.shape[0], row0=y0)
        return bool(ok.mean() >= proof.layout.present_min)

    def end_clear_under_dim(self, sample: GridSample, e: int) -> bool:
        """End proof under a menu's dim (:class:`DimEndProof`) for a left line whose padding column is
        ``e`` when the scene beyond the box shows no edge: one glyph advance beyond the box is ink-free
        and widget-free (checked by the caller), and lies where no HUD element can cover F3."""
        proof = self.dim_proof
        win = self._dim_window(sample, e)
        if proof is None or win is None:
            return False
        y, c1, _ = win
        if c1 > proof.max_x or y + 8 > proof.max_y or c1 > len(sample.codes):
            return False
        return not sample.codes[e + 1 : c1].any()

    def _right(self, sample: GridSample, maybe_out: "_BandOut | np.ndarray", seg_start: int, right_end: int) -> LineRead | None:
        """Right-column line whose last advance ends exactly at ``right_end``.

        When the segment also holds other ink (bright scenery left of the box, or the band's
        left-column line a few blank columns away), every word start whose suffix decodes
        exactly to ``right_end`` is a candidate if the ink before it is excused: outside any
        box, or exactly one left-column line anchored at ``left_x`` whose box ends before
        this line's box starts. Several candidates are reported as alternatives (not exact
        enough for numbers).
        """
        dec = self.reader.decoder(None)
        c0 = max(0, seg_start - dec.max_leading_blank)
        line = self.reader.decode_span(sample, c0, right_end + 1, mode=InkMode.MIN, approximate=False, stats=False)
        if line.text is not None and line.end_col == right_end:
            return line
        sub = sample.codes[c0 : right_end + 1]
        ink_idx = np.flatnonzero(sub)
        x = self.layout.left_x
        cands: list[tuple[str, int, int]] = []
        for st in range(1, len(sub)):
            if sub[st - 1] != 0 or (sub[st] == 0 and dec.max_leading_blank == 0):
                continue
            before = ink_idx[ink_idx < st - 1]
            if before.size and not maybe_out[c0 + before].all():
                # a left-column line just before this box: all its ink decodes from left_x
                a = c0 + st  # absolute start of the candidate
                if c0 + int(before[0]) < x or a - 2 <= x:
                    continue
                left = dec.exact(sample.codes[x : a - 1], [0])
                if not left or any(x + e > a - 2 for _, _, e in left):
                    continue
            found = dec.exact(sub[st:], [0])
            if len(found) >= 1 and found[0][2] == len(sub) - st - 1 and found[0][1] == 0:
                texts = [t for t, _, e in found if e == found[0][2]]
                cands.extend((t, st, found[0][2]) for t in texts)
        if not cands:
            return None
        texts = sorted({t for t, _, _ in cands})
        _, st, e = cands[0]
        decoded = Decoded(text=cands[0][0], confidence=1.0 if len(texts) == 1 else 0.5, exact=True, alternatives=tuple(t for t in texts if t != cands[0][0]), start=0, end=e)
        return self.reader.to_line(sample, decoded, InkMode.MIN, offset_col=c0 + st, stats=False)

    def read(self, pixels: np.ndarray, scale: int, *, approximate: bool = False, dim_proof: DimEndProof | None = None) -> F3Lines:
        """Decode the F3 bands of ``pixels`` (the game image) at ``scale``.

        ``dim_proof`` (reading an undimmed menu frame) enables :meth:`end_clear_under_dim`.
        """
        self.dim_proof = dim_proof
        try:
            return self._read(pixels, scale)
        finally:
            self.dim_proof = None

    def _read(self, pixels: np.ndarray, scale: int) -> F3Lines:
        lay = self.layout
        h, w = pixels.shape[:2]
        sw, _ = scaled_size(w, h, scale)
        s = scale
        n_bands = 0
        while n_bands < lay.max_lines and (lay.top_y + n_bands * lay.line_pitch + 8) * s <= h:
            n_bands += 1
        out = F3Lines(scale=scale)
        if n_bands == 0:
            return out
        y_end = (lay.top_y + (n_bands - 1) * lay.line_pitch + 8) * s
        region = pixels[:y_end, : sw * s]
        # one MIN reduction serves the ink test and the box-floor test; MAX is needed only on
        # each band's box-top row. A partial last GUI column is padded on the reduced planes
        # (black: "outside any box"), not on the colour image (large Retina frames).
        darkest = reduce_channels(region, InkMode.MIN)
        pad = sw * s - region.shape[1]
        if pad > 0:
            darkest = np.pad(darkest, ((0, 0), (0, pad)))
        ink = darkest >= lay.ink_threshold
        # ink pixels per GUI block for every band at once (one box filter, sampled on the block grid)
        if s > 1:
            box = cv2.boxFilter(ink.view(np.uint8), cv2.CV_16U, (s, s), anchor=(0, 0), normalize=False, borderType=cv2.BORDER_CONSTANT)
            counts = box[::s, ::s][:, :sw]
        else:
            counts = ink.view(np.uint8)
        ceiling = box_ceiling(lay)
        floor = box_floor(lay)
        dec = self.reader.decoder(None)
        lead, tol = dec.max_leading_blank, lay.anchor_tolerance
        right_end = sw - lay.right_margin  # x + width of every right line
        need = max(1, int(np.ceil(0.5 * s * s)))
        full_cols = w // s
        blank = 0
        for i in range(n_bands):
            y = lay.top_y + i * lay.line_pitch
            rows = ink[y * s : (y + 8) * s]
            bits = counts[y : y + 8] >= need
            top = reduce_channels(region[max(0, (y - 1) * s) : y * s], InkMode.MAX)
            if pad > 0:
                top = np.pad(top, ((0, 0), (0, pad)))
            top_dark = darkest[max(0, (y - 1) * s) : y * s]
            # mean over the block: robust to capture noise on box pixels near the ceiling / floor
            if top.shape[0]:
                out_col = (top.reshape(top.shape[0], sw, s).mean(axis=(0, 2)) > ceiling) | (top_dark.reshape(top.shape[0], sw, s).mean(axis=(0, 2)) < floor)
            else:
                out_col = np.zeros(sw, dtype=bool)
            codes = np.packbits(bits.astype(np.uint8), axis=0, bitorder="little")[0]
            out_col[full_cols:] = True  # a partially visible last column never carries F3 text
            codes[out_col] = 0
            # crop: the unpadded colour band (ink statistics, which F3 reads skip, and the box-edge fit)
            sample = GridSample(codes, 0, y * s, s, lay.ink_threshold, rows, region[y * s : (y + 8) * s])
            self.band_above = region[max(0, (y - 1) * s) : y * s] if y >= 1 else None
            # sensitive "maybe outside a box" test (any pixel above the ceiling), used only to
            # excuse leftover ink when a line is cut short of adjacent scenery
            if top.shape[0]:
                top_out = (top.reshape(top.shape[0], sw, s).max(axis=(0, 2)) > ceiling) | (top_dark.reshape(top.shape[0], sw, s).min(axis=(0, 2)) < floor)
            else:
                top_out = np.zeros(sw, dtype=bool)
            maybe_out = _BandOut(top_out, region, darkest, y, s, sw, pad, ceiling, floor, text_band(lay))
            segs = segments(codes, lay.segment_gap)
            left: LineRead | None = None
            right: LineRead | None = None
            verified = False
            for s0, e0 in segs:
                if right is None and right_end - 1 - tol <= e0:  # scenery may touch the box's right edge
                    right = self._right(sample, maybe_out, s0, right_end)
            for s0, e0 in segs:
                if left is None and s0 <= lay.left_x + lead + tol and e0 > lay.left_x:  # scenery may touch the box's left edge
                    rs = right.start_col if right is not None and right.exact and not right.alternatives and right.start_col > s0 else None
                    left, verified = self._left(sample, maybe_out, out_col, e0, sw, rs)
            out.left.append(left)
            out.left_end_verified.append(verified)
            out.right.append(right)
            if not segs:
                blank += 1
                if blank >= lay.stop_after_blank_bands and i > 0:
                    break
            else:
                blank = 0
        return out


# -- parser ----------------------------------------------------------------------------------------------------

_NUM = r"-?\d+"
RE_VERSION = re.compile(r"^Minecraft (\S+)(?: .*)?$")
RE_FPS = re.compile(r"^(\d+) fps\b")
RE_C = re.compile(r"^C: \d+/\d+ (?:\(s\) )?D: (\d+),")
RE_E = re.compile(r"^E: (\d+)/(\d+), B: \d+")
RE_DIM = re.compile(r"^([a-z0-9_.-]+:[a-z0-9_./-]+) FC: \d+$")
RE_XYZ = re.compile(rf"^XYZ: ({_NUM}\.\d+) / ({_NUM}\.\d+) / ({_NUM}\.\d+)$")
RE_BLOCK = re.compile(rf"^Block: ({_NUM}) ({_NUM}) ({_NUM})$")
RE_CHUNK = re.compile(rf"^Chunk: (\d+) (\d+) (\d+) in ({_NUM}) ({_NUM}) ({_NUM})$")
RE_FACING = re.compile(rf"^Facing: (north|south|east|west) \(Towards (positive|negative) ([XZ])\) \(({_NUM}\.\d+) / ({_NUM}\.\d+)\)$")
RE_LIGHT = re.compile(r"^Client Light: (\d+) \((\d+) sky, (\d+) block\)$")
RE_BIOME = re.compile(r"^Biome: ([a-z0-9_.-]+):([a-z0-9_./-]+)$")
RE_DIFF = re.compile(r"^Local Difficulty: (\d+\.\d+) // (\d+\.\d+) \(Day (\d+)\)$")
RE_SC = re.compile(r"^SC: (\d+), (.+)$")
RE_SC_GROUP = re.compile(r"^([A-Z]): (\d+)$")
RE_TARGET = re.compile(rf"^Targeted (Block|Fluid): ({_NUM}), ({_NUM}), ({_NUM})$")
RE_ID = re.compile(r"^([a-z0-9_.-]+):([a-z0-9_./-]+)$")

_SC_SEQUENCES: dict[str, tuple[str, ...]] = {
    "MCAWWM": ("monster", "creature", "ambient", "water_creature", "water_ambient", "misc"),
    "MCAWM": ("monster", "creature", "ambient", "water_creature", "misc"),
}

_CARDINAL_AXIS = {  # F3 "Towards ..." text implied by each horizontal facing (rsg.core.units convention)
    Cardinal.NORTH: ("negative", "Z"),
    Cardinal.SOUTH: ("positive", "Z"),
    Cardinal.WEST: ("negative", "X"),
    Cardinal.EAST: ("positive", "X"),
}

VANILLA_NAMESPACE = "minecraft"


@dataclass(frozen=True)
class F3Parse:
    """Parser output: the readout plus what was rejected and why."""

    readout: F3Readout
    visible: bool  # an F3 screen was recognised at all
    confidence: float
    game_version: str | None = None
    problems: tuple[str, ...] = ()
    position_corroborated: bool = False
    dimmed: bool = False  # read through a menu's dim (the world is paused or a screen is open)

    @property
    def refused(self) -> bool:
        return self.game_version is not None and self.game_version != GAME_VERSION


def _numeric(line: TextLine, policy: ParserPolicy) -> bool:
    if policy.numeric_requires_exact:
        return line.exact and line.confidence >= 1.0
    return line.confidence >= policy.min_line_confidence


def _decimals(s: str) -> int:
    return len(s.split(".", 1)[1]) if "." in s else 0


def _block_consistent(xyz_text: tuple[str, str, str], block: BlockPos) -> bool:
    """Block = floor(XYZ), allowing for the printed rounding: the block's unit interval
    must overlap ``[printed - half ulp, printed + half ulp]`` (exact decimal arithmetic)."""
    for t, b in zip(xyz_text, (block.x, block.y, block.z)):
        p = Decimal(t)
        half = Decimal(1).scaleb(-_decimals(t)) / 2
        if not (b <= p + half and b + 1 > p - half):
            return False
    return True


def _chunk_consistent(block: BlockPos, rel: tuple[int, int, int], chunk: tuple[int, int, int]) -> bool:
    return rel == (block.x & 15, block.y & 15, block.z & 15) and chunk == (block.x >> 4, block.y >> 4, block.z >> 4)


def parse_f3(
    left: Sequence[TextLine | LineRead | str | None],
    right: Sequence[TextLine | LineRead | str | None] = (),
    *,
    limits: PlausibilityLimits | None = None,
    policy: ParserPolicy | None = None,
    layout: F3Layout | None = None,
    lexicon: LangLexicon | None = None,
) -> F3Parse:
    """Parse decoded F3 lines into a cross-checked :class:`F3Readout`."""
    limits = limits or PlausibilityLimits()
    policy = policy or ParserPolicy()
    layout = layout or F3Layout()
    L = [TextLine.of(x) for x in left]
    R = [TextLine.of(x) for x in right]
    problems: list[str] = []
    f: dict[str, object] = {}
    recognised = 0
    version: str | None = None

    xyz_txt: tuple[str, str, str] | None = None
    block: BlockPos | None = None
    block_verified = False
    chunk_rel: tuple[int, int, int] | None = None
    chunk: tuple[int, int, int] | None = None
    chunk_verified = False

    def coord_ok(x: float, y: float, z: float) -> bool:
        return abs(x) <= limits.coord_abs_max and abs(z) <= limits.coord_abs_max and limits.y_min <= y <= limits.y_max

    for ln in L:
        if ln is None:
            continue
        t = ln.text
        num = _numeric(ln, policy)
        if (m := RE_VERSION.match(t)) is not None:
            recognised += 1
            version = m.group(1)
        elif (m := RE_XYZ.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("xyz: line not exact")
                continue
            parts = (m.group(1), m.group(2), m.group(3))
            if tuple(_decimals(p) for p in parts) != tuple(layout.xyz_decimals):
                problems.append("xyz: unexpected decimals (truncated read)")
                continue
            x, y, z = (float(p) for p in parts)
            if not coord_ok(x, y, z):
                problems.append("xyz: implausible")
                continue
            xyz_txt = parts
        elif (m := RE_BLOCK.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("block: line not exact")
                continue
            bx, by, bz = (int(m.group(i)) for i in (1, 2, 3))
            if not coord_ok(bx, by, bz):
                problems.append("block: implausible")
                continue
            block = BlockPos(bx, by, bz)
            block_verified = ln.end_verified
        elif (m := RE_CHUNK.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("chunk: line not exact")
                continue
            rel = tuple(int(m.group(i)) for i in (1, 2, 3))
            ch = tuple(int(m.group(i)) for i in (4, 5, 6))
            if any(not 0 <= r <= 15 for r in rel):
                problems.append("chunk: implausible in-chunk offset")
                continue
            chunk_rel, chunk = rel, ch  # type: ignore[assignment]
            chunk_verified = ln.end_verified
        elif (m := RE_FACING.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("facing: line not exact")
                continue
            card = Cardinal(m.group(1))
            yaw_s, pitch_s = m.group(4), m.group(5)
            if _decimals(yaw_s) != layout.facing_decimals or _decimals(pitch_s) != layout.facing_decimals:
                problems.append("facing: unexpected decimals")
                continue
            yaw, pitch = float(yaw_s), float(pitch_s)
            half = 0.5 * 10.0 ** (-layout.facing_decimals)
            if not (-180.0 - half <= yaw <= 180.0 + half and -90.0 <= pitch <= 90.0):
                problems.append("facing: implausible angles")
                continue
            if card not in {cardinal_from_yaw(yaw - half), cardinal_from_yaw(yaw), cardinal_from_yaw(yaw + half)}:
                problems.append("facing: cardinal disagrees with yaw")
                continue
            if _CARDINAL_AXIS[card] != (m.group(2), m.group(3)):
                problems.append("facing: axis text disagrees with cardinal")
                continue
            f["facing"] = Facing(yaw, pitch)
            f["facing_cardinal"] = card
        elif (m := RE_DIM.match(t)) is not None:
            recognised += 1
            try:
                f["dimension"] = Dimension(m.group(1))
            except ValueError:
                problems.append(f"dimension: unknown id {m.group(1)!r}")
        elif (m := RE_E.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("entities: line not exact")
                continue
            a, b = int(m.group(1)), int(m.group(2))
            if a > b or b > limits.entities_max:
                problems.append("entities: implausible")
                continue
            f["entities_rendered"], f["entities_loaded"] = a, b
        elif (m := RE_C.match(t)) is not None:
            recognised += 1
            if not num:
                continue
            rd = int(m.group(1))
            if limits.render_distance_min <= rd <= limits.render_distance_max:
                f["render_distance"] = rd
            else:
                problems.append("render distance: implausible")
        elif (m := RE_SC.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("spawn counts: line not exact")
                continue
            groups = [RE_SC_GROUP.match(g.strip()) for g in m.group(2).split(",")]
            if any(g is None for g in groups):
                problems.append("spawn counts: unparsable group")
                continue
            letters = "".join(g.group(1) for g in groups if g)
            names = _SC_SEQUENCES.get(letters)
            if names is None:
                problems.append(f"spawn counts: unexpected groups {letters!r}")
                continue
            counts = {n: int(g.group(2)) for n, g in zip(names, groups) if g}
            if not ln.end_verified:
                counts.pop(names[-1], None)  # the trailing group could have lost digits to an occluder
            if any(v > limits.entities_max for v in counts.values()):
                problems.append("spawn counts: implausible")
                continue
            counts["water"] = counts.get("water_creature", 0) + counts.get("water_ambient", 0)
            f["mob_counts"] = counts
            f["spawn_chunks"] = int(m.group(1))
        elif (m := RE_LIGHT.match(t)) is not None:
            recognised += 1
            if not num:
                continue
            vals = [int(m.group(i)) for i in (1, 2, 3)]
            if all(0 <= v <= limits.light_max for v in vals):
                f["light_client"], f["light_sky"], f["light_block"] = vals
            else:
                problems.append("light: implausible")
        elif (m := RE_BIOME.match(t)) is not None:
            recognised += 1
            ns, path = m.group(1), m.group(2)
            if not ln.end_verified and (lexicon is None or not len(lexicon) or lexicon.has_extension(f"biome.{ns}.{path}")):
                # a cut-off id can still be a valid id ("desert_hills" -> "desert"); an
                # unverified end is accepted only when no valid id extends the text read
                problems.append("biome: line end not verified (possibly truncated)")
            elif ns != VANILLA_NAMESPACE:
                problems.append("biome: non-vanilla namespace")
            elif lexicon is not None and len(lexicon) and lexicon.get(f"biome.{ns}.{path}") is None:
                problems.append(f"biome: {ns}:{path} has no language key (misread)")
            else:
                f["biome"] = f"{ns}:{path}"
        elif (m := RE_DIFF.match(t)) is not None:
            recognised += 1
            if not num:
                continue
            ld, day = float(m.group(1)), int(m.group(3))
            if 0.0 <= ld <= limits.local_difficulty_max and 0 <= day <= limits.day_max:
                f["local_difficulty"], f["day"] = ld, day
            else:
                problems.append("local difficulty: implausible")
        elif (m := RE_FPS.match(t)) is not None:
            recognised += 1
            if num and int(m.group(1)) <= limits.fps_max:
                f["fps"] = int(m.group(1))

    # cross-checks over XYZ / Block / Chunk. XYZ is self-verifying (its decimals are
    # enforced above); Block and Chunk end in a number that an occluder can shorten, so
    # an unverified one needs a verified partner that agrees with it.
    xyz: Vec3 | None = None
    if xyz_txt is not None:
        xyz = Vec3(*(float(p) for p in xyz_txt))
    xb = xyz_txt is not None and block is not None and _block_consistent(xyz_txt, block)
    bc = block is not None and chunk_rel is not None and chunk is not None and _chunk_consistent(block, chunk_rel, chunk)
    if xyz_txt is not None and block is not None and not xb:
        if bc and (block_verified or chunk_verified):
            problems.append("xyz disagrees with block and chunk; xyz dropped")
            xyz = None
        else:
            problems.append("xyz disagrees with block; both dropped")
            xyz, block = None, None
    if block is not None and chunk_rel is not None and not bc:
        if xb:
            problems.append("chunk line disagrees with block and xyz; chunk dropped")
            chunk_rel, chunk = None, None
        else:
            # one pair, no third line: either could be the misread one
            problems.append("block and chunk disagree; both dropped")
            block, chunk_rel, chunk = None, None, None
    if block is not None and not block_verified and not (xb or (bc and chunk_verified)):
        problems.append("block: line end not verified and not corroborated; dropped")
        block = None
    if block is None and chunk_rel is not None:
        problems.append("chunk line without a usable block line; chunk dropped")
        chunk_rel, chunk = None, None
    if chunk_rel is not None and not chunk_verified and not bc:
        problems.append("chunk: line end not verified and not corroborated; dropped")
        chunk_rel, chunk = None, None
    corroborated = (xyz is not None and block is not None) or (block is not None and chunk is not None)
    f["xyz"], f["block"], f["chunk_relative"], f["chunk"] = xyz, block, chunk_rel, chunk

    # right column: targeted block / fluid and their id lines
    for i, ln in enumerate(R):
        if ln is None or (m := RE_TARGET.match(ln.text)) is None:
            continue
        recognised += 1
        kind = m.group(1).lower()
        nxt = R[i + 1] if i + 1 < len(R) else None
        if not _numeric(ln, policy):
            problems.append(f"targeted {kind}: line not exact")
            continue
        pos = BlockPos(*(int(m.group(j)) for j in (2, 3, 4)))
        if not (abs(pos.x) <= limits.coord_abs_max and abs(pos.z) <= limits.coord_abs_max and limits.y_min <= pos.y <= limits.y_max):
            problems.append(f"targeted {kind}: implausible position")
            continue
        ident: str | None = None
        if nxt is not None and (mi := RE_ID.match(nxt.text)) is not None and nxt.exact:
            if mi.group(1) != VANILLA_NAMESPACE:
                problems.append(f"targeted {kind}: non-vanilla id")
            elif kind == "block" and lexicon is not None and len(lexicon) and lexicon.get(f"block.{mi.group(1)}.{mi.group(2)}") is None:
                problems.append(f"targeted block: {nxt.text} has no language key (misread)")
            else:
                ident = nxt.text
        f[f"targeted_{kind}"] = pos
        f[f"targeted_{kind}_id"] = ident

    raw = tuple(x.text for x in L if x is not None) + tuple(x.text for x in R if x is not None)
    visible = recognised > 0
    if version is not None and version != GAME_VERSION:
        problems.append(f"F3 shows game version {version!r}, expected {GAME_VERSION}")
        return F3Parse(F3Readout(raw_lines=raw), visible=visible, confidence=0.0, game_version=version, problems=tuple(problems))

    readout = F3Readout(raw_lines=raw, **{k: v for k, v in f.items() if v is not None})
    if not visible:
        conf = 0.0
    else:
        has_pos = readout.xyz is not None or readout.block is not None
        conf = 1.0 if corroborated else (0.85 if has_pos else 0.5)
        if readout.facing is None:
            conf *= 0.9
        if any("disagrees" in p for p in problems):
            conf *= 0.8
    return F3Parse(readout, visible=visible, confidence=conf, game_version=version, problems=tuple(problems), position_corroborated=corroborated)


# -- bastion entity-counter test -----------------------------------------------------------------------------


PARTIAL_FLOOR_FACT = "bastion.entity_counter_partial_floor"  # requested core fact (see module notes)


@dataclass(frozen=True)
class BastionCheck:
    """``b - (M + C)`` against the V09-validated calibration threshold or the fact base.

    ``validated`` is True only for a threshold that a validation run (V09) produced
    (calibration with ``validation_ref``) or a fact whose status is validated; an
    unvalidated calibration value is never used below the fact's conservative value.
    ``partial`` marks the research's "partial or false" band ``[partial_floor,
    threshold)``: re-test after moving a few chunks (``retest_advised``).
    """

    signal: int | None
    threshold: int | None
    threshold_source: str | None
    used_conservative: bool
    above_threshold: bool | None  # None: signal or threshold unknown
    partial: bool | None  # in [partial_floor, threshold); None when no floor is known
    validated: bool = False
    partial_floor: int | None = None

    @property
    def indicates_bastion(self) -> bool:
        return bool(self.above_threshold)

    @property
    def retest_advised(self) -> bool:
        """The signal is in the partial band: move 3-4 chunks and read F3 again."""
        return bool(self.partial)


def _partial_floor(calibration: CalibrationRecord, facts: FactBase | None) -> int | None:
    if calibration.bastion.partial_floor is not None:
        return int(calibration.bastion.partial_floor)
    if facts is not None and PARTIAL_FLOOR_FACT in facts:
        return int(facts.num(PARTIAL_FLOOR_FACT))
    return None


def bastion_check(readout: F3Readout, calibration: CalibrationRecord, facts: FactBase | None) -> BastionCheck:
    """Evaluate the entity-counter bastion signal of one F3 readout."""
    sig = readout.bastion_signal()
    th: ThresholdLookup | None = bastion_threshold(calibration, facts)
    if th is None:
        return BastionCheck(sig, None, None, False, None, None)
    t = int(th.value)
    above = None if sig is None else sig >= t
    floor = _partial_floor(calibration, facts)
    partial = None if (sig is None or floor is None) else (floor <= sig < t)
    return BastionCheck(sig, t, th.source, th.used_conservative, above, partial, th.validated, floor)


# -- source ------------------------------------------------------------------------------------------------------


class F3Source(OverlaySource):
    """ObservationSource for the F3 channel."""

    channel = ObsChannel.F3
    source_id = "perception.overlay.f3"

    def __init__(self, ctx: OverlayContext) -> None:
        super().__init__(ctx)
        self.f3_reader = F3Reader(ctx.reader, ctx.layout.f3)
        self.last_lines: F3Lines | None = None  # the bands decoded by the last parse (diagnostics)

    def _parse_pixels(self, px: np.ndarray, scale: int, dim_proof: DimEndProof | None = None) -> F3Parse:
        lines = self.f3_reader.read(px, scale, dim_proof=dim_proof)
        self.last_lines = lines
        cal = self.ctx.calibration
        return parse_f3(lines.left_text_lines(), lines.right_text_lines(), limits=cal.limits, policy=cal.policy, layout=cal.layout.f3, lexicon=self.ctx.lexicon)

    def parse_frame(self, frame: Frame | np.ndarray) -> F3Parse:
        """Parse one frame. When nothing is recognised: re-measure the geometry (the GUI scale
        may have changed) and, if a menu's dim covers the screen, read through it."""
        geo = self.ctx.geometry_for(frame)
        px = self.ctx.game_pixels(frame)
        res = self._parse_pixels(px, geo.scale)
        if res.visible:
            return res
        new = self.ctx.reprobe(frame)
        if new is not None:
            geo, px = new, self.ctx.game_pixels(frame)
            res = self._parse_pixels(px, geo.scale)
            if res.visible:
                return res
        und = self.ctx.undimmed_pixels(frame) if self.ctx.is_dimmed(frame) else None
        if und is not None:
            dimmed = self._parse_pixels(und, geo.scale, self._dim_proof(frame, geo.scale))
            if dimmed.visible:
                return replace(dimmed, dimmed=True, problems=dimmed.problems + ("read through the menu dim (game paused or a screen is open)",))
        return res

    def _dim_proof(self, frame: Frame | np.ndarray, scale: int) -> DimEndProof:
        raw = self.ctx.game_pixels(frame)
        lay = self.ctx.layout
        sw, sh = scaled_size(raw.shape[1], raw.shape[0], scale)
        chat_top = sh - lay.chat.bottom - (lay.chat.max_lines - 1) * lay.chat.line_pitch - 1
        return DimEndProof(raw, lay.pause_dim, max_x=sw // 2 - lay.bossbar.bar_width // 2, max_y=chat_top)

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[F3Readout]:
        res = self.parse_frame(frame)
        if res.refused:
            return self.unknown(stamp, "; ".join(res.problems))
        if not res.visible:
            return self.unknown(stamp, "F3 overlay not visible")
        detail = "; ".join(res.problems) if res.problems else None
        return self.ok(res.readout, stamp, res.confidence, detail)


def lines_from_strings(lines: Iterable[str]) -> list[TextLine | None]:
    """Convenience for tests and tools: exact TextLines from plain strings ('' = empty band)."""
    return [TextLine(s) if s else None for s in lines]
