"""Calibration probes: measure geometry from a live (or recorded) frame.

:func:`probe_glyph_geometry` finds the GUI scale and the whole-pixel origin of the game
image inside a captured frame by locating the first F3 line (``Minecraft <version>``)
and demanding a bit-exact decode. Run it once per machine / client profile with F3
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
from ..text.ink import InkMode, reduce_channels
from ..text.reader import TextReader
from .layout import F3Layout
from .store import GlyphCalibration

F3_FIRST_LINE_PREFIX = "Minecraft "


def probe_glyph_geometry(
    frame: Frame | np.ndarray,
    font: BitmapFont,
    *,
    scales: Iterable[int] = (1, 2, 3, 4),
    layout: F3Layout | None = None,
    search_px: tuple[int, int] = (64, 96),
) -> GlyphCalibration | None:
    """Scale and origin offset that make the first F3 line decode exactly, or None."""
    lay = layout or F3Layout()
    px = frame.pixels if isinstance(frame, Frame) else frame
    reader = TextReader(font)
    dec = reader.decoder(None)
    sx, sy = search_px
    region = px[:sy, :sx]
    ink = reduce_channels(region, InkMode.MIN) >= lay.ink_threshold
    rows = np.flatnonzero(ink.any(axis=1))
    if rows.size == 0:
        return None
    from ..overlay.f3 import F3Reader  # local: the overlay package imports this package

    one_band = F3Reader(reader, lay.model_copy(update={"max_lines": 1}))
    for r0 in (int(r) for r in rows[:16]):  # bright scenery may sit above the text: try the first ink rows
        band = ink[r0 : r0 + 8 * max(scales)]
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
                    line = one_band.read(px[oy:, ox:], s).left[0]
                    if line is not None and line.text and line.exact and not line.alternatives and line.text.startswith(F3_FIRST_LINE_PREFIX):
                        return GlyphCalibration(gui_scale=s, origin_x_px=ox, origin_y_px=oy, font_fingerprint=font.fingerprint)
    return None


def probe_f3_against(readout: F3Readout, expected: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Fields whose parsed value differs from ``expected`` (``{field: (parsed, expected)}``)."""
    out: dict[str, tuple[Any, Any]] = {}
    for k, v in expected.items():
        got = getattr(readout, k)
        if got != v:
            out[k] = (got, v)
    return out
