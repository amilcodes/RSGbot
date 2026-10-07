"""F3 over bright scenery whose box-top row is mid-tone (C1, 2026-10-07: "dimension unknown (F3)" on the
v1 snowy peak). Synthetic font and wording; the scene reproduces what real snow-covered terrain puts
after a line's box: a stone / tree face (mid-tone, inside the box range) on the box-top row and a lit
snow top (brighter than the ink threshold) on the lower rows of the same columns."""

import numpy as np
import pytest

from rsg.core.observation import Frame
from rsg.core.units import Dimension
from rsg.perception.calibration.layout import F3Layout, OverlayLayout
from rsg.perception.overlay import F3Source, OverlayContext
from rsg.perception.overlay import f3 as f3_module
from rsg.perception.overlay.synth import render_f3
from rsg.perception.text import BitmapFont

from .test_live_capture import SC

CAPTURED_GREY = OverlayLayout(f3=F3Layout(text_rgb=(221, 221, 221)))
SCALE = 2


def _snow_ledges(mid: int = 95, snow: int = 245, *, w: int = 1280, h: int = 720) -> np.ndarray:
    """Per F3 band: mid-tone rows (stone) with the band's last two font rows bright (snow on the ledges),
    across the left half of the frame (the right column stays over plain stone)."""
    lay = CAPTURED_GREY.f3
    px = np.full((h, w, 3), mid, np.uint8)
    unit_rows = np.arange(h) // SCALE
    in_band = (unit_rows - lay.top_y) % lay.line_pitch
    rows = (in_band == 6) | (in_band == 7)
    px[rows, : w // 2] = (snow - 6, snow, snow)  # snow is a touch blue
    return px


def _read(ctx: OverlayContext, font: BitmapFont):
    px = _snow_ledges()
    render_f3(px, font, SCALE, SC.left_lines(), SC.right_lines(), layout=CAPTURED_GREY)
    return F3Source(ctx).parse_frame(Frame(1, px, 0.0, gui_scale=SCALE)).readout


def test_lines_read_when_bright_scenery_hides_under_a_mid_tone_box_top(ctx: OverlayContext, font: BitmapFont) -> None:
    r = _read(ctx, font)
    assert r.dimension is Dimension.OVERWORLD
    assert r.xyz is not None and r.xyz.y == pytest.approx(SC.position.y)
    assert r.facing is not None


def test_the_box_top_row_alone_loses_them(ctx: OverlayContext, font: BitmapFont, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pre-fix test (box-top row only) on the same frame: the dimension line is lost."""
    monkeypatch.setattr(f3_module._BandOut, "full", lambda self: self._top)
    r = _read(ctx, font)
    assert r.dimension is None or r.xyz is None
