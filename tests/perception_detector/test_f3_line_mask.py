"""F3 masking for the scene detectors: the line boxes, never half-frame columns (live 2026-10-09).

Live (FULL_to_nether 20261009-005111, 1708 x 960 at GUI scale 3, F3 open): the pixel body sent
the F3 COLUMNS as ``perception.exclude_rects`` (the whole left half of the frame down to 68 % of
its height, the right half down to 52 %), so the hazard coverage verified 4 % of the frame, the
crosshair cell never (0 of 95 frames), and lava straight ahead or beside the text was invisible.
Now the detectors measure each F3 line box in the frame itself
(:func:`rsg.perception.vision.gui_mask.f3_line_rects`) and the body sends only the HUD strip.

Scenes here are synthetic: the F3 screen is drawn by ``rsg.perception.overlay.synth.render_f3``
at the 1.16.1 layout (translucent ``0x90505050`` boxes, captured grey 221) with the synthetic
font page; no live frame or Mojang asset is used (the real-frame checks are in
``test_f3_mask_live_frames.py``, skipped without the saved frames).
"""

from __future__ import annotations

import numpy as np
import pytest

from rsg.bodies.pixel.view import PixelView, overlay_exclusion_rects
from rsg.core.assets import SyntheticAssetSource
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, HazardKind
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Facing, Vec3
from rsg.perception.calibration.layout import F3Layout, OverlayLayout
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.sources import HazardSource, SharedPerception
from rsg.perception.overlay.synth import SYNTHETIC_LANG, F3Scene, render_f3
from rsg.perception.text import BitmapFont
from rsg.perception.text.render import draw_text
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.coverage import coverage_of
from rsg.perception.vision.gui_mask import GuiMaskConfig, f3_column_rects, f3_line_rects, gui_exclusion, text_line_rects
from rsg.perception.vision.hazards import LavaFireDetector, LavaParticleDetector
from rsg.perception.vision.hints import META_EXCLUDE, META_FACING, META_POSITION, META_SNEAKING, StaticHints, ViewHints

CAPTURED = OverlayLayout(f3=F3Layout(text_rgb=(221, 221, 221)))  # 0xE0E0E0 as the live mod frames carry it
FEET = Vec3(0.5, 64.0, 0.5)
LAVA_HSV = [((9, 12), (222, 246), (202, 222)), ((13, 17), (200, 240), (212, 232))]  # lava_still statistics (test_live_false_positives)
SC = F3Scene(
    Vec3(-1986.936, 69.0, 81.773),
    yaw=50.0,
    pitch=0.0,
    biome="minecraft:plains",
    targeted_block=(BlockPos(-2003, 70, 94), "minecraft:stone"),
    targeted_fluid=(BlockPos(-2003, 70, 94), "minecraft:empty"),
    extra_right=("waterlogged: false", "lit: true"),
)
RED_FMT, GREEN_FMT = (255, 85, 85), (85, 255, 85)  # block-state values "false" / "true" (RGB)


@pytest.fixture(scope="module")
def font() -> BitmapFont:
    return BitmapFont.from_assets(SyntheticAssetSource(seed=7, lang=SYNTHETIC_LANG))


def f3_screen(img: np.ndarray, font: BitmapFont, gs: int) -> list[tuple[int, int, int, int]]:
    """Draw the F3 screen like the client; returns every line's background box (x0, y0, x1, y1), frame px.

    The two block-state lines at the end of the right column are redrawn in their formatting
    colours (false red, true green), as the client prints them."""
    left, right = SC.left_lines(), SC.right_lines()
    render_f3(img, font, gs, left, right, layout=CAPTURED)
    lay = CAPTURED.f3
    h, w = img.shape[:2]
    sw = -(-w // gs)
    boxes = []
    for i, text in enumerate(left):
        if text:
            y = lay.top_y + i * lay.line_pitch
            boxes.append((lay.left_x - 1, y - 1, lay.left_x + font.text_width(text) + 1, y + lay.line_pitch - 1))
    for i, text in enumerate(right):
        if text:
            y = lay.top_y + i * lay.line_pitch
            x = sw - lay.right_margin - font.text_width(text)
            boxes.append((x - 1, y - 1, x + font.text_width(text) + 1, y + lay.line_pitch - 1))
            if text in SC.extra_right:
                draw_text(img, font, text, x, y, scale=gs, rgb=RED_FMT if "false" in text else GREEN_FMT)
    return [(max(0, x0 * gs), max(0, y0 * gs), min(w, x1 * gs), min(h, y1 * gs)) for x0, y0, x1, y1 in boxes]


def masked_share(keep: np.ndarray | None, box: tuple[int, int, int, int]) -> float:
    x0, y0, x1, y1 = box
    return 0.0 if keep is None else float((keep[y0:y1, x0:x1] == 0).mean())


def lava_tex(seed: int = 3) -> np.ndarray:
    return syn.procedural_texture(LAVA_HSV, weights=(0.8, 0.2), seed=seed)


def hazard_source(facts: FactBase, gs: int) -> HazardSource:
    return HazardSource(SharedPerception(facts, book=ColourBook.defaults(), hints=StaticHints(ViewHints(gui_scale=gs))))


def body_frame(img: np.ndarray, gs: int, *, f3_visible: bool | None = True, facing: Facing = Facing(0.0, 35.0), old_columns: bool = False) -> Frame:
    """A frame with the meta the pixel body attaches (fov 110 as live, F3 state, HUD hint)."""
    h, w = img.shape[:2]
    view = PixelView(fov_deg=110.0, gui_scale=gs)
    view.frame_size, view.f3_visible = (w, h), f3_visible
    meta = view.frame_meta()
    if old_columns:  # what the body sent before 2026-10-09: both F3 columns as overlay rects
        meta[META_EXCLUDE] = overlay_exclusion_rects((w, h), gs, f3_visible=True)
    meta.update({META_FACING: facing, META_POSITION: FEET, META_SNEAKING: False})
    return syn.make_frame(img, meta=meta, gui_scale=gs)


# --- the line boxes ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("size,gs", [((960, 1708), 3), ((1800, 2992), 3), ((720, 1280), 2)])
def test_every_f3_line_box_is_measured_and_only_the_boxes_are_excluded(font: BitmapFont, size: tuple[int, int], gs: int) -> None:
    h, w = size
    img = syn.noise_background(h, w, seed=11)
    boxes = f3_screen(img, font, gs)
    found = f3_line_rects(img, gs)
    assert len(found) == len(boxes)  # one box per non-empty line, blank lines skipped
    g = gui_exclusion(img, gs, debug_screen=True)
    keep = g.keep((h, w))
    assert not g.f3_fallback
    for b in boxes:  # every box (text and the scene seen through it) is excluded
        assert masked_share(keep, b) == 1.0, b
    # tight: the measured boxes cover the drawn ones plus the one-GUI-pixel margin only
    drawn = sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in boxes)
    measured = np.zeros((h, w), bool)
    for x, y, rw, rh in g.f3:
        measured[y : y + rh, x : x + rw] = True
    assert drawn <= measured.sum() <= 1.4 * drawn
    # the scene between the lines' ends, below the columns and at the crosshair stays usable
    assert keep is not None
    assert (keep[h // 2 - 60 : h // 2 + 60, w // 2 - 60 : w // 2 + 60] == 255).all()
    last_left = max(y1 for x0, y0, x1, y1 in boxes if x0 <= gs)  # left boxes start at GUI x = 1
    assert (keep[last_left + 2 * gs : last_left + 12 * gs, : w // 3] == 255).mean() > 0.95
    # the old body columns covered 32-60 % of the frame; the boxes far less
    old = overlay_exclusion_rects((w, h), gs, f3_visible=True, hud=False)
    assert measured.mean() < 0.6 * sum(rw * rh for _, _, rw, rh in old) / (w * h)


def test_bright_solid_scene_beside_the_lines_is_not_taken_for_text(font: BitmapFont) -> None:
    """Snow / sky / quartz: bright neutral like the glyphs but with no box-dark cell (live snow
    frames grew false right-column 'lines' across the snow before this rule)."""
    h, w, gs = 960, 1708, 3
    img = syn.noise_background(h, w, seed=12)
    rng = np.random.default_rng(1)
    img[:, w // 2 :] = rng.integers(232, 252, size=(h, w - w // 2, 1), dtype=np.uint8)  # snow field, right half
    boxes = f3_screen(img, font, gs)
    found = f3_line_rects(img, gs)
    assert len(found) == len(boxes)
    pad = GuiMaskConfig().f3_pad_gui * gs
    allowed = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in boxes:
        allowed[max(0, y0 - pad) : y1 + pad, max(0, x0 - pad) : x1 + pad] = True
    for x, y, rw, rh in found:
        assert allowed[y : y + rh, x : x + rw].all(), "an F3 rect outside the drawn boxes"


def test_lines_with_bright_bark_beside_them_are_still_found(font: BitmapFont) -> None:
    """Live 20261009-005111 frame 0001 (tall birch forest): white bark with black marks next to
    two left lines merged into their glyph rows, so the generic text detector dropped both lines
    (rows taller than 9); the layout-anchored finder keeps them."""
    h, w, gs = 960, 1708, 3
    img = syn.noise_background(h, w, seed=13)
    lay = CAPTURED.f3
    left = SC.left_lines()
    rows = [i for i in (19, 20) if left[i]]
    x_end = max(lay.left_x + font.text_width(left[i]) + 1 for i in rows)
    bark = np.full((12 * 9 * gs, 30 * gs, 3), 214, np.uint8)
    bark[::4 * gs, :] = 30  # dark marks every 4 GUI px
    y0 = (lay.top_y + 17 * lay.line_pitch) * gs
    img[y0 : y0 + bark.shape[0], (x_end + 1) * gs : (x_end + 1) * gs + bark.shape[1]] = bark
    boxes = f3_screen(img, font, gs)
    keep = gui_exclusion(img, gs, debug_screen=True).keep((h, w))
    for b in boxes:
        assert masked_share(keep, b) == 1.0, b


# --- hazards: what the masks mean for lava ------------------------------------------------------------------


async def test_lava_at_the_crosshair_and_beside_the_text_is_seen_with_f3_open(font: BitmapFont, facts: FactBase) -> None:
    """The old columns hid lava straight ahead (a 120 x 60 pool just above the crosshair) and
    lava right of the left lines; the measured boxes do not. The gizmo is drawn on top."""
    h, w, gs = 960, 1708, 3
    lay, left = CAPTURED.f3, SC.left_lines()
    y0, y1 = 450, 570  # inside the old left-half mask (down to 657 px)
    slots = [i for i, t in enumerate(left) if t and y0 < (lay.top_y + 9 * i + 9) * gs and (lay.top_y + 9 * i - 1) * gs < y1]
    x_beside = (max(lay.left_x + font.text_width(left[i]) + 1 for i in slots) + 8) * gs  # right of those lines' ends
    for name, rect in {"crosshair": (w // 2 - 60, h // 2 - 50, 120, 60), "beside the lines": (x_beside, y0, 160, y1 - y0)}.items():
        assert rect[0] + rect[2] < w // 2 or name == "crosshair"
        img = syn.noise_background(h, w, seed=14)
        syn.draw_texture_rect(img, rect, lava_tex(), tiles=(4, 2))
        f3_screen(img, font, gs)
        syn.draw_axis_gizmo(img, gs)
        x, y, rw, rh = rect
        for old, expect in ((True, False), (False, True)):
            r = await hazard_source(facts, gs).read(body_frame(img, gs, old_columns=old), Stamp(tick=1, wall=0.05))
            cov = coverage_of(r.value)
            hit = any(o.kind is HazardKind.LAVA and not (o.bbox[2] <= x or o.bbox[0] >= x + rw or o.bbox[3] <= y or o.bbox[1] >= y + rh) for o in cov.regions)
            assert hit is expect, f"{name}: old columns={old}"


async def test_clear_ground_at_the_crosshair_is_verified_with_f3_open(font: BitmapFont, facts: FactBase) -> None:
    h, w, gs = 960, 1708, 3
    img = syn.noise_background(h, w, seed=15)
    f3_screen(img, font, gs)
    syn.draw_axis_gizmo(img, gs)
    facing = Facing(0.0, 35.0)
    new = coverage_of((await hazard_source(facts, gs).read(body_frame(img, gs, facing=facing), Stamp(tick=1, wall=0.05))).value)
    old = coverage_of((await hazard_source(facts, gs).read(body_frame(img, gs, facing=facing, old_columns=True), Stamp(tick=1, wall=0.05))).value)
    assert new is not None and old is not None and new.regions == ()
    c = new.cell_px
    assert new.mask[(h // 2) // c, (w // 2) // c] and not old.mask[(h // 2) // c, (w // 2) // c]
    assert new.fraction_verified() > 0.25 > 0.08 > old.fraction_verified()
    # the cell the crosshair points at, 3 blocks ahead on the floor (cell_in_view's seven points)
    cam = CameraModel(w, h, 110.0)
    eye = Vec3(FEET.x, FEET.y + 1.62, FEET.z)
    p = cam.ground_point(eye, w / 2, h / 2, facing, 1.62)
    assert p is not None
    pts = np.array([(p.x + dx, p.y - 0.5 + dy, p.z + dz) for dx, dy, dz in [(0, 0, 0), (0.4, 0, 0), (-0.4, 0, 0), (0, 0.4, 0), (0, -0.4, 0), (0, 0, 0.4), (0, 0, -0.4)]])
    assert new.sees_many(eye, facing, pts).all() and not old.sees_many(eye, facing, pts).all()


async def test_lava_seen_through_an_f3_box_is_neither_reported_nor_verified(font: BitmapFont, facts: FactBase) -> None:
    h, w, gs = 960, 1708, 3
    img = syn.noise_background(h, w, seed=16)
    patch = (3 * gs, (2 + 9 * 10) * gs, 40 * gs, 9 * 8 * gs)  # under left lines 10-17 (all wider than 40 GUI px)
    syn.draw_texture_rect(img, patch, lava_tex(), tiles=(3, 6))
    boxes = f3_screen(img, font, gs)
    r = await hazard_source(facts, gs).read(body_frame(img, gs), Stamp(tick=1, wall=0.05))
    cov = coverage_of(r.value)
    assert [o for o in r.value if o.kind in (HazardKind.LAVA, HazardKind.FIRE, HazardKind.MAGMA)] == []
    c = cov.cell_px
    x, y, pw, ph = patch
    assert not cov.mask[y // c : (y + ph) // c + 1, x // c : (x + pw) // c + 1].any()  # unread, so unverified
    assert all(masked_share(gui_exclusion(img, gs, debug_screen=True).keep((h, w)), b) == 1.0 for b in boxes)


def test_f3_text_and_formatting_colours_are_never_lava_fire_or_magma(font: BitmapFont) -> None:
    """Scanning ONLY the F3 boxes (glyphs, red / green values, the scene through the boxes): nothing."""
    h, w, gs = 960, 1708, 3
    img = syn.noise_background(h, w, seed=17)
    boxes = f3_screen(img, font, gs)
    only = np.zeros((h, w), np.uint8)
    for x0, y0, x1, y1 in boxes:
        only[y0:y1, x0:x1] = 255
    book = ColourBook.defaults()
    assert LavaFireDetector(book).regions(img, only) == []
    assert LavaParticleDetector(book).specks(img, only) == []


# --- unknown / unmeasurable overlay --------------------------------------------------------------------------


def test_open_overlay_that_cannot_be_measured_excludes_both_bands(font: BitmapFont) -> None:
    h, w, gs = 960, 1708, 3
    plain = syn.noise_background(h, w, seed=18)
    g = gui_exclusion(plain, gs, debug_screen=True)  # the body says open, the frame shows no line
    assert g.f3_fallback and list(g.f3) == f3_column_rects(w, h, gs) and g.notes
    for said in (None, False):  # unknown / closed and no line: nothing to exclude for F3
        g2 = gui_exclusion(plain, gs, debug_screen=said)
        assert g2.f3 == () and not g2.f3_fallback
    # an overlay drawn at GUI 3 but hinted as the Auto rule's 4: no line at that layout (the glyphs
    # do not fill 4 x 4 blocks); the open overlay is then measured at the scale it is drawn at
    img = plain.copy()
    f3_screen(img, font, gs)
    assert f3_line_rects(img, 4) == []
    g3 = gui_exclusion(img, 4, debug_screen=True)
    assert not g3.f3_fallback and list(g3.f3) == f3_line_rects(img, 3) and any("GUI scale 3" in n for n in g3.notes)


async def test_hazard_reading_says_when_the_f3_bands_are_unverified(facts: FactBase) -> None:
    h, w, gs = 960, 1708, 3
    r = await hazard_source(facts, gs).read(body_frame(syn.noise_background(h, w, seed=19), gs), Stamp(tick=1, wall=0.05))
    assert "F3 column bands unverified" in (r.detail or "")


def test_the_generic_text_rows_still_run_beside_the_f3_finder(font: BitmapFont) -> None:
    """Chat and subtitles are text_line_rects' job; the F3 finder adds the F3 boxes on top."""
    h, w, gs = 960, 1708, 3
    img = syn.noise_background(h, w, seed=20)
    f3_screen(img, font, gs)
    g = gui_exclusion(img, gs)
    assert set(g.rects) >= set(g.f3) and set(g.rects) >= set(text_line_rects(img, gs))
