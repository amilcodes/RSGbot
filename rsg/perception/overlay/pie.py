"""Shift+F3 profiler pie chart legend -> :class:`rsg.core.observation.PieChart`.

The profiler chart is drawn bottom right at framebuffer resolution: a header line
``[0] root.tick.level...`` with the section's total percentage, the pie disc, and below
it one legend line per child section: ``[n] name`` (``n`` is the digit key that
descends into it, ``[?]`` for "unspecified"), the percentage of the parent and the
percentage of the total, each in the section's colour, with shadow. Lines are read at
their fixed positions; percentages are right-aligned and verified at their anchors.

:func:`spawner_signal` implements the pie-ray test (validation fact V10): inside the
``blockEntities`` section, a legend entry naming the mob spawner block entity signals
a spawner's chunk in range. Until V10 is validated it is a tie-breaker only
(``pie_chart.spawner_signal`` conservative value); a calibrated minimum percentage
upgrades it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ObsChannel, PieChart, PieEntry, Reading
from rsg.core.stamp import Stamp

from ..calibration.layout import PieLayout
from ..calibration.store import CalibrationRecord, ThresholdLookup, pie_spawner_policy
from ..text.decode import segments
from ..text.font import FONT_ROWS, pack_columns
from ..text.ink import GridSample, InkMode, InkSpec, sample_grid
from ..text.reader import LineRead, TextReader
from .base import OverlayContext, OverlaySource

RE_HEADER = re.compile(r"^(?:\[0\] )?(.+?)\s*$")
RE_LABEL = re.compile(r"^\[(\d+|\?)\] (\S.*?)\s*$")
RE_PCT = re.compile(r"^(\d+)[.,](\d\d)%$")


@dataclass
class PieLegend:
    """Raw legend lines as read."""

    header: LineRead | None = None
    header_total: LineRead | None = None
    rows: list[tuple[LineRead, LineRead | None, LineRead | None]] = field(default_factory=list)


def shadow_keyed_band(pixels: np.ndarray, x0: int, y0: int, n: int, *, rows: int = FONT_ROWS, tol: int = 3) -> GridSample | None:
    """A legend line's ink by colour, whatever lies behind it (font scale 1).

    1.16.1 draws the chart's background quad with alpha 0 (``color(200, 0, 0, 0)``), so the legend sits straight on the
    world (live 2026-10-15: over daylight stone the max-channel threshold read nothing). Every text pixel has its shadow
    one pixel down-right at a quarter of its value (``(c & 0xFCFCFC) >> 2``); the commonest colour with such a shadow is
    the line's colour, and the ink is every pixel of that colour. None when no pixel has a matching shadow."""
    if pixels.ndim != 3:
        return None
    h, w = pixels.shape[:2]
    if x0 < 0 or y0 < 0 or x0 + n + 1 > w or y0 + rows + 1 > h:
        return None
    crop = pixels[y0 : y0 + rows, x0 : x0 + n].astype(np.int16)
    shadow = pixels[y0 + 1 : y0 + rows + 1, x0 + 1 : x0 + n + 1].astype(np.int16)
    bright = crop.max(axis=2) >= 0x40
    shadowed = bright & (np.abs(shadow - (crop >> 2)).max(axis=2) <= 2)
    if shadowed.sum() < 3:
        return None
    cols = crop[shadowed]
    keys, counts = np.unique(cols, axis=0, return_counts=True)
    colour = keys[int(np.argmax(counts))]
    # a pixel of the line's colour is ink when the diagonal down-right from it runs through that colour into its shadow
    # (the glyph is drawn over its own shadow, one pixel down-right); background that happens to match never ends in one
    reach = 9
    region = np.zeros((rows + reach, n + reach, 3), dtype=np.int16)
    sub = pixels[y0 : min(h, y0 + rows + reach), x0 : min(w, x0 + n + reach)].astype(np.int16)
    region[: sub.shape[0], : sub.shape[1]] = sub
    same = np.abs(region - colour).max(axis=2) <= tol
    shade = np.abs(region - (colour >> 2)).max(axis=2) <= 2
    alive = same[:rows, :n].copy()
    ink = np.zeros((rows, n), dtype=bool)
    for k in range(1, reach):
        ink |= alive & shade[k : k + rows, k : k + n]
        alive &= same[k : k + rows, k : k + n]
    codes = pack_columns(ink)
    return GridSample(codes, x0, y0, 1, 0, ink, pixels[y0 : y0 + rows, x0 : x0 + n])


class PieReader:
    """Reads the profiler legend at its fixed framebuffer layout."""

    def __init__(self, reader: TextReader, layout: PieLayout) -> None:
        self.reader = reader
        self.layout = layout

    def _band(self, pixels: np.ndarray, x0: int, y: int, n: int) -> GridSample:
        lay = self.layout
        if lay.font_scale == 1:
            keyed = shadow_keyed_band(pixels, x0, y, n)
            if keyed is not None:
                return keyed
        spec = InkSpec(mode=InkMode.MAX, threshold=None, otsu_floor=lay.ink_floor, otsu_ceiling=lay.ink_ceiling)
        return sample_grid(pixels, x0 * lay.font_scale, y * lay.font_scale, n, lay.font_scale, spec)


    def _right_aligned(self, sample: GridSample, segs: list[tuple[int, int]], end: int) -> LineRead | None:
        """The segment whose last advance ends exactly at column ``end`` (relative to the band)."""
        dec = self.reader.decoder(None)
        for s0, e0 in segs:
            if end - 2 - 1 <= e0 <= end:
                line = self.reader.decode_span(sample, max(0, s0 - dec.max_leading_blank), min(sample.n_cols, end + 1), mode=InkMode.MAX, approximate=False)
                if line.text is not None and line.end_col == end:
                    return line
        return None

    def read(self, pixels: np.ndarray) -> PieLegend:
        lay = self.layout
        h, w = pixels.shape[:2]
        fw, fh = w // lay.font_scale, h // lay.font_scale
        j, k = fw - lay.centre_right, fh - lay.centre_bottom
        x0 = j + lay.label_dx
        n = lay.total_pct_right - lay.label_dx + 2
        legend = PieLegend()
        if x0 < 0 or k + lay.header_dy < 0:
            return legend
        gap = 3 * self.reader.font.space_advance + 1
        hs = self._band(pixels, x0, k + lay.header_dy, n)
        hsegs = segments(hs.codes, gap)
        if hsegs and hsegs[0][0] <= self.reader.decoder(None).max_leading_blank:
            head = self.reader.decode_span(hs, 0, min(n, hsegs[0][1] + self.reader.decoder(None).max_advance), mode=InkMode.MAX, starts=[0], approximate=False)
            legend.header = head if head.text is not None else None
            legend.header_total = self._right_aligned(hs, hsegs[1:], lay.total_pct_right - lay.label_dx)
        if legend.header is None:
            return legend
        dec = self.reader.decoder(None)
        empty = 0
        for r in range(lay.max_entries):
            y = k + lay.entries_dy + r * lay.entry_pitch
            if (y + 8) * lay.font_scale > h:
                break
            band = self._band(pixels, x0, y, n)
            segs = segments(band.codes, gap)
            if not segs or segs[0][0] > dec.max_leading_blank:
                empty += 1
                if empty >= 2:  # the legend has ended (one blank band can be a line whose colour was not keyed)
                    break
                continue
            empty = 0
            label = self.reader.decode_span(band, 0, min(n, segs[0][1] + dec.max_advance), mode=InkMode.MAX, starts=[0], approximate=False)
            if label.text is None:
                # one line that does not decode (its colour against the world behind it) must not hide the lines
                # below it: live 2026-10-22 on a purple Nether background "[2] unspecified" failed and the reader
                # stopped, so "[3] entities" was never seen and pie_scan could not step into it
                continue
            parent = self._right_aligned(band, segs[1:], lay.parent_pct_right - lay.label_dx)
            total = self._right_aligned(band, segs[1:], lay.total_pct_right - lay.label_dx)
            legend.rows.append((label, parent, total))
        return legend


def _pct(line: LineRead | None) -> float | None:
    if line is None or line.text is None or not line.exact or line.alternatives:
        return None
    m = RE_PCT.match(line.text)
    if m is None:
        return None
    v = float(f"{m.group(1)}.{m.group(2)}")
    return v if 0.0 <= v <= 100.0 else None


def parse_pie(legend: PieLegend) -> PieChart | None:
    """Turn legend lines into a PieChart (None when no header was read)."""
    if legend.header is None or legend.header.text is None or not legend.header.exact:
        return None
    m = RE_HEADER.match(legend.header.text)
    if m is None:
        return None
    name = m.group(1)
    path = ("root",) if name.upper() == "ROOT" else tuple(p for p in name.split(".") if p)
    entries: list[PieEntry] = []
    for label, parent, total in legend.rows:
        if label.text is None or not label.exact or label.alternatives:
            continue
        lm = RE_LABEL.match(label.text)
        if lm is None:
            continue
        idx = None if lm.group(1) == "?" else int(lm.group(1))
        entries.append(PieEntry(name=lm.group(2), pct_of_parent=_pct(parent), pct_of_total=_pct(total), index=idx, color_rgb=label.rgb))
    return PieChart(path=path, entries=tuple(entries))


@dataclass(frozen=True)
class SpawnerSignal:
    """Pie-ray reading (V10)."""

    in_section: bool  # the chart shows the configured section (blockEntities)
    present: bool | None  # a spawner entry is listed (None when not in the section)
    entry: PieEntry | None
    pct_of_parent: float | None
    policy: ThresholdLookup
    meets_threshold: bool | None  # vs a V10-validated min %; None otherwise
    tie_breaker_only: bool  # True unless V10 validated a calibrated threshold


def spawner_signal(pie: PieChart, calibration: CalibrationRecord, facts: FactBase | None = None) -> SpawnerSignal:
    cal = calibration.pie
    policy = pie_spawner_policy(calibration, facts)
    in_section = bool(pie.path) and pie.path[-1] == cal.section
    if not in_section:
        return SpawnerSignal(False, None, None, None, policy, None, True)
    entry = pie.find(cal.spawner_entry_substring)
    pct = entry.pct_of_parent if entry is not None else None
    # decisive only with a V10-validated calibrated threshold; anything else (fact
    # conservative value, a hand-written threshold without validation_ref) is a tie-breaker
    validated = policy.source == "calibration" and policy.validated
    meets: bool | None = None
    if validated:
        meets = entry is not None and pct is not None and pct >= float(policy.value)
    return SpawnerSignal(True, entry is not None, entry, pct, policy, meets, not validated)


class PieSource(OverlaySource):
    """ObservationSource for the PIE_CHART channel."""

    channel = ObsChannel.PIE_CHART
    source_id = "perception.overlay.pie"

    def __init__(self, ctx: OverlayContext) -> None:
        super().__init__(ctx)
        self.pie_reader = PieReader(ctx.reader, ctx.layout.pie)

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[PieChart]:
        legend = self.pie_reader.read(self.ctx.game_pixels(frame))
        pie = parse_pie(legend)
        if pie is None:
            return self.unknown(stamp, "profiler pie chart not visible")
        missing = sum(1 for e in pie.entries if e.pct_of_parent is None or e.pct_of_total is None)
        dropped = len(legend.rows) - len(pie.entries)
        conf = 1.0 if not (missing or dropped) else max(0.5, 1.0 - 0.1 * (missing + dropped))
        detail = None if not (missing or dropped) else f"{dropped} legend line(s) unreadable, {missing} percentage(s) unreadable"
        return self.ok(pie, stamp, conf, detail)
