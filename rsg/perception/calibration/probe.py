"""Calibration probes: measure geometry from a live (or recorded) frame.

:func:`probe_glyph_geometry` finds the GUI scale and the whole-pixel origin of the game
image inside a captured frame by locating the first F3 line (``Minecraft <version>``)
and demanding a bit-exact decode. It handles live captures: a window title bar above the
game image, Retina-sized "Auto" GUI scales (up to 16) and the menu dim. Run it once per machine / client profile with F3
open (the doctor and the M20 calibration scenario do this) and store the result with
:class:`~rsg.perception.calibration.store.CalibrationStore`.

:func:`probe_f3_against` checks a full F3 parse against values known from another
channel (the practice mod or a validation world), returning the mismatching fields;
it is how layout defaults are verified on a real client.
"""

from __future__ import annotations

from typing import Any, Iterable

import numpy as np

from rsg.core.observation import F3Readout, Frame

from ..text.font import BitmapFont
from ..text.ink import InkMode, InkSpec, auto_gui_scale, reduce_channels, sample_grid
from ..text.reader import TextReader
from .geometry import detect_title_bar, dim_present, undim
from .layout import F3Layout, PauseDimLayout
from .store import GlyphCalibration

F3_FIRST_LINE_PREFIX = "Minecraft "


class F3FirstLine:
    """Checks for the F3 first line (``Minecraft <version>``) at a given origin and GUI scale.

    ``at(px, ox, oy, s)`` is the exact test the probe uses: a cheap screen (an exact
    ``Minecraft <digit>`` prefix in a narrow band at the line start), confirmed by the full
    one-band F3 reader (box test, anchors). It is bit-exact, so it cannot pass at a wrong
    scale or origin; the overlay context uses it to re-validate a cached geometry on every
    frame (:meth:`rsg.perception.overlay.base.OverlayContext.geometry_for`).
    """

    def __init__(self, font: BitmapFont, reader: TextReader | None = None, layout: F3Layout | None = None) -> None:
        from ..overlay.f3 import F3Reader  # local: the overlay package imports this package

        self.font = font
        self.reader = reader or TextReader(font)
        self.layout = layout or F3Layout()
        self.dec = self.reader.decoder(None)
        self.one_band = F3Reader(self.reader, self.layout.model_copy(update={"max_lines": 1}))
        self.spec = InkSpec(mode=InkMode.MIN, threshold=self.layout.ink_threshold)
        self.n_prefix = 12 * max(g.advance for g in font.glyphs(F3_FIRST_LINE_PREFIX + "0123456789."))

    def at(self, px: np.ndarray, ox: int, oy: int, s: int) -> bool:
        lay = self.layout
        if ox < 0 or oy < 0 or (oy + (lay.top_y + 8) * s) > px.shape[0]:
            return False
        sample = sample_grid(px, ox + lay.left_x * s, oy + lay.top_y * s, self.n_prefix, s, self.spec)
        found: list[tuple[str, int, int]] = []
        self.dec.exact(sample.codes, [0], prefixes=found)
        if not any(t.startswith(F3_FIRST_LINE_PREFIX) and len(t) > len(F3_FIRST_LINE_PREFIX) and t[len(F3_FIRST_LINE_PREFIX)].isdigit() for t, _, _ in found):
            return False
        line = self.one_band.read(px[oy:, ox:], s).left[0]
        return line is not None and bool(line.text) and line.exact and not line.alternatives and line.text.startswith(F3_FIRST_LINE_PREFIX)

    def top_rows(self, s: int) -> int:
        """Pixel rows (from the game image's top) the check at scale ``s`` looks at."""
        return (self.layout.top_y + 8) * s + s


def _probe_content(px: np.ndarray, check: F3FirstLine, scales: list[int], search_px: tuple[int, int] | None) -> tuple[int, int, int] | None:
    """``(scale, origin_x, origin_y)`` inside ``px`` (the game image, chrome removed) or None."""
    lay = check.layout
    dec = check.dec
    first_line_ok = check.at

    # fast path: the game image starts at the frame origin (window capture with chrome removed)
    for s in sorted(set(scales), reverse=True):
        if first_line_ok(px, 0, 0, s):
            return s, 0, 0
    max_s = max(scales)
    sx, sy = search_px if search_px is not None else (max(64, (lay.left_x + 4) * max_s + 32), max(96, (lay.top_y + 8) * max_s + 48))
    region = px[:sy, :sx]
    ink = reduce_channels(region, InkMode.MIN) >= lay.ink_threshold
    rows = np.flatnonzero(ink.any(axis=1))
    if rows.size == 0:
        return None
    for r0 in (int(r) for r in rows[:16]):  # bright scenery may sit above the text: try the first ink rows
        band = ink[r0 : r0 + 8 * max_s]
        c0 = int(np.flatnonzero(band.any(axis=0))[0])
        for s in sorted(set(scales), reverse=True):
            for k in range(8):  # the first ink row is glyph row k
                y = r0 - k * s
                oy = y - lay.top_y * s
                if oy < 0:
                    break
                for lead in range(dec.max_leading_blank + 1):
                    x = c0 - lead * s
                    ox = x - lay.left_x * s
                    if ox < 0:
                        break
                    if first_line_ok(px, ox, oy, s):
                        return s, ox, oy
    return None


def probe_glyph_geometry(
    frame: Frame | np.ndarray,
    font: BitmapFont,
    *,
    scales: Iterable[int] | None = None,
    layout: F3Layout | None = None,
    search_px: tuple[int, int] | None = None,
    chrome: bool = True,
    dim: PauseDimLayout | None = None,
    check: F3FirstLine | None = None,
) -> GlyphCalibration | None:
    """Scale and origin offset that make the first F3 line decode exactly, or None.

    ``scales`` defaults to every scale the client's "Auto" rule allows for the image
    (1 .. auto, e.g. 1-7 for a 2992 x 1800 Retina window). With ``chrome`` a window title
    bar (:func:`detect_title_bar`) is tried as the origin first. When the plain frame does
    not decode and the menu dim is present, the dim is inverted and the probe repeated.
    ``check`` reuses a prepared :class:`F3FirstLine` (decoder tables) across calls.
    """
    lay = layout or F3Layout()
    px = frame.pixels if isinstance(frame, Frame) else frame
    if check is None or check.font is not font or check.layout != lay:
        check = F3FirstLine(font, layout=lay)
    bars = [detect_title_bar(px)] if chrome else [0]
    if bars[0] != 0:
        bars.append(0)
    for bar in bars:
        content = px[bar:]
        h, w = content.shape[:2]
        cand = sorted(set(scales)) if scales is not None else list(range(1, auto_gui_scale(w, h) + 1))
        if not cand or h == 0 or w == 0:
            continue
        variants = [content]
        if dim_present(content, dim):
            top = (lay.top_y + lay.line_pitch + 8) * max(cand) + (search_px[1] if search_px else 128)
            variants.append(undim(content[:top], dim, full_height=h))
        for img in variants:
            found = _probe_content(img, check, cand, search_px)
            if found is not None:
                s, ox, oy = found
                return GlyphCalibration(gui_scale=s, origin_x_px=ox, origin_y_px=bar + oy, font_fingerprint=font.fingerprint)
    return None


def probe_f3_against(readout: F3Readout, expected: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Fields whose parsed value differs from ``expected`` (``{field: (parsed, expected)}``)."""
    out: dict[str, tuple[Any, Any]] = {}
    for k, v in expected.items():
        got = getattr(readout, k)
        if got != v:
            out[k] = (got, v)
    return out
