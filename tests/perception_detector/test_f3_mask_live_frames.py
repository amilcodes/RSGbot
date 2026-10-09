"""F3 line-box masking on saved live frames (skipped unless the frames are on this machine).

Live frames carry Mojang textures and the font, so they are never committed: the fixtures live
next to the repository in ``live/checks/f3_mask/fixtures`` (``RSG_F3_MASK_FIXTURES`` overrides),
made by ``live/checks/f3_mask/make_fixtures.py``. ``expected.json`` holds, per frame, the F3 line
boxes the BODY'S F3 READER measured with the jar font (independent of gui_mask), whether the
overlay is open, and whether real lava is in view.

Frames: tall birch forest (two lines the generic text rows dropped), birch leaves with a red
"false" block-state value, snow and sky behind the text, snow at the right edge (2992 x 1800),
two real lava pools (2992 x 1800), and a frame with the overlay closed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from rsg.bodies.pixel.view import PixelView, overlay_exclusion_rects
from rsg.core.knowledge import FactBase
from rsg.core.observation import HazardKind
from rsg.core.stamp import Stamp
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.sources import HazardSource, SharedPerception
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.coverage import coverage_of
from rsg.perception.vision.gui_mask import gui_exclusion
from rsg.perception.vision.hazards import LavaFireDetector, LavaParticleDetector
from rsg.perception.vision.hints import META_EXCLUDE, META_FACING, META_POSITION, META_SNEAKING, StaticHints, ViewHints

FIXTURES = Path(os.environ.get("RSG_F3_MASK_FIXTURES", Path(__file__).resolve().parents[2].parent / "live" / "checks" / "f3_mask" / "fixtures"))
EXPECTED = FIXTURES / "expected.json"
pytestmark = pytest.mark.skipif(not EXPECTED.is_file(), reason=f"needs the saved live frames in {FIXTURES} (live/checks/f3_mask/make_fixtures.py)")

SPEC: dict[str, dict] = json.loads(EXPECTED.read_text()) if EXPECTED.is_file() else {}
OPEN = sorted(n for n, s in SPEC.items() if s["f3_open"])


def load(name: str) -> np.ndarray:
    img = cv2.imread(str(FIXTURES / name))
    assert img is not None, name
    return img


def body_frame(img: np.ndarray, gs: int, *, old_columns: bool = False):
    h, w = img.shape[:2]
    view = PixelView(fov_deg=110.0, gui_scale=gs)
    view.frame_size, view.f3_visible = (w, h), True
    meta = view.frame_meta()
    if old_columns:  # what the body sent before 2026-10-09
        meta[META_EXCLUDE] = overlay_exclusion_rects((w, h), gs, f3_visible=True)
    meta.update({META_FACING: Facing(0.0, 35.0), META_POSITION: Vec3(0.5, 64.0, 0.5), META_SNEAKING: False})
    return syn.make_frame(img, meta=meta, gui_scale=gs)


@pytest.mark.parametrize("name", OPEN)
def test_every_reader_measured_f3_box_is_masked_and_little_else(name: str) -> None:
    spec = SPEC[name]
    img = load(name)
    h, w = img.shape[:2]
    g = gui_exclusion(img, spec["gui_scale"], debug_screen=True)
    assert not g.f3_fallback and g.f3
    masked = g.keep((h, w)) == 0
    for x0, y0, x1, y1 in spec["reader_boxes"]:
        assert masked[y0:y1, x0:x1].mean() >= 0.98, (x0, y0, x1, y1)
    reader = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in spec["reader_boxes"]:
        reader[y0:y1, x0:x1] = True
    f3 = np.zeros((h, w), bool)
    for x, y, rw, rh in g.f3:
        f3[y : y + rh, x : x + rw] = True
    assert f3.sum() <= 1.35 * reader.sum()  # the boxes plus a one-GUI-pixel margin, not columns


def test_closed_overlay_gets_no_f3_mask() -> None:
    closed = [n for n, s in SPEC.items() if not s["f3_open"]]
    assert closed
    for name in closed:
        assert gui_exclusion(load(name), SPEC[name]["gui_scale"], debug_screen=False).f3 == ()


@pytest.mark.parametrize("name", [n for n in OPEN if n.endswith("_1708.png")])
async def test_crosshair_is_verified_with_the_overlay_open(name: str, facts: FactBase) -> None:
    """Tonight's live configuration (1708 x 960, GUI 3, F3 open): the old columns verified ~4 % and
    never the crosshair cell; the line boxes leave a quarter or more of the frame verified."""
    img, gs = load(name), SPEC[name]["gui_scale"]
    h, w = img.shape[:2]
    out = {}
    for old in (False, True):
        src = HazardSource(SharedPerception(facts, book=ColourBook.defaults(), hints=StaticHints(ViewHints(gui_scale=gs))))
        out[old] = coverage_of((await src.read(body_frame(img, gs, old_columns=old), Stamp(tick=1, wall=0.05))).value)
    new, prev = out[False], out[True]
    c = new.cell_px
    assert new.mask[(h // 2) // c, (w // 2) // c] and not prev.mask[(h // 2) // c, (w // 2) // c]
    assert new.fraction_verified() >= 0.2 and prev.fraction_verified() < 0.08


@pytest.mark.parametrize("name", [n for n, s in SPEC.items() if s["lava"]])
async def test_real_lava_is_still_detected(name: str, facts: FactBase) -> None:
    img, gs = load(name), SPEC[name]["gui_scale"]
    src = HazardSource(SharedPerception(facts, book=ColourBook.defaults(), hints=StaticHints(ViewHints(gui_scale=gs))))
    r = await src.read(body_frame(img, gs), Stamp(tick=1, wall=0.05))
    assert any(o.kind is HazardKind.LAVA for o in r.value)


@pytest.mark.parametrize("name", OPEN)
def test_f3_text_and_boxes_are_never_lava_fire_or_magma(name: str) -> None:
    """Only the F3 boxes scanned (glyphs, a red 'false', the scene seen through the boxes): nothing."""
    img, gs = load(name), SPEC[name]["gui_scale"]
    h, w = img.shape[:2]
    only = np.zeros((h, w), np.uint8)
    for x, y, rw, rh in gui_exclusion(img, gs, debug_screen=True).f3:
        only[y : y + rh, x : x + rw] = 255
    book = ColourBook.defaults()
    assert LavaFireDetector(book).regions(img, only) == []
    assert LavaParticleDetector(book).specks(img, only) == []
