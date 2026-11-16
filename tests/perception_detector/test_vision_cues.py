"""Colour models, structure colour-mass bearings, the bearing accumulator, crystal annotation."""

import numpy as np
import pytest

from rsg.core.assets import SyntheticAssetSource
from rsg.core.observation import Detection
from rsg.core.units import Facing, wrap_degrees
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.postprocess import make_detection
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import (
    BASALT,
    BLACKSTONE,
    EYE_SPRITE,
    IRON_BARS,
    LAVA,
    NETHER_BRICKS,
    OBSIDIAN,
    TEXTURE_SOURCES,
    VOID,
    WARPED,
    ColourBook,
    HsvRangeModel,
    PaletteModel,
    model_from_mapping,
)
from rsg.perception.vision.crystals import CRYSTAL_CLS, CrystalAnnotator, count_crystals
from rsg.perception.vision.frame_ops import exclusion_mask, frame_quality
from rsg.perception.vision.structures import BearingAccumulator, ColourMassBearing


# --- colour models ------------------------------------------------------------------------------------


def test_palette_model_is_lighting_invariant_within_its_scale_range() -> None:
    m = PaletteModel("x", ((200, 100, 50),), scale_lo=0.4, scale_hi=1.1, tol=10)
    img = np.zeros((1, 6, 3), np.uint8)
    for i, k in enumerate((1.0, 0.7, 0.45, 0.2, 1.0, 1.0)):
        img[0, i] = (int(50 * k), int(100 * k), int(200 * k))  # BGR of the scaled colour
    img[0, 4] = (200, 100, 50)  # channels swapped: a different hue
    img[0, 5] = (128, 128, 128)
    mask = m.mask(img)[0] > 0
    assert mask.tolist() == [True, True, True, False, False, False]


def test_palette_lut_agrees_with_exact_test() -> None:
    m = PaletteModel("x", ((230, 110, 20), (250, 170, 40)), scale_lo=0.8, scale_hi=1.2, tol=22)
    rng = np.random.default_rng(0)
    rgb = rng.integers(0, 256, size=(20000, 3)).astype(np.uint8)
    exact = m.matches_rgb(rgb.astype(np.float32))
    img = rgb[:, ::-1].reshape(1, -1, 3)
    lut = m.mask(img)[0] > 0
    # quantisation can only flip pixels close to the tolerance boundary
    assert (exact != lut).mean() < 0.01


def test_hsv_model_wraps_through_red() -> None:
    m = HsvRangeModel("red", h=(170, 10), s=(100, 255), v=(100, 255))
    img = np.array([[[0, 0, 220], [30, 30, 200], [0, 220, 0]]], np.uint8)  # red, red-ish, green
    assert (m.mask(img)[0] > 0).tolist() == [True, True, False]


def test_palette_from_texture_is_deterministic() -> None:
    rng = np.random.default_rng(3)
    tex = np.zeros((16, 16, 4), np.uint8)
    tex[..., :3] = rng.choice(np.array([[200, 50, 10], [250, 150, 30], [120, 20, 5]], np.uint8), size=(16, 16))
    tex[..., 3] = 255
    tex[:4, :4, 3] = 0  # transparent texels are ignored
    a = PaletteModel.from_texture("lava", tex, k=6, emissive=True)
    b = PaletteModel.from_texture("lava", tex, k=6, emissive=True)
    assert a == b and len(a.colours_rgb) == 3
    assert (a.scale_lo, a.scale_hi) == (0.8, 1.2)
    with pytest.raises(ValueError):
        PaletteModel.from_texture("x", np.zeros((4, 4, 4), np.uint8))


def test_book_from_assets_and_calibration() -> None:
    assets = SyntheticAssetSource(seed=1)
    book = ColourBook.from_assets(assets)
    assert set(book.names()) == set(TEXTURE_SOURCES)
    assert book.source.startswith("assets:synthetic")
    assert all(book.get(n).calibrated for n in book.names())  # type: ignore[union-attr]
    cal = ColourBook.from_mapping(
        {VOID: {"kind": "palette", "colours_rgb": [[8, 8, 10]], "scale": [0.5, 2.0], "tol": 12}, "x.y": {"kind": "hsv", "h": [1, 2]}}
    )
    merged = ColourBook.defaults().merged(cal)
    assert VOID in merged and LAVA in merged and isinstance(merged.get(VOID), PaletteModel)
    with pytest.raises(ValueError):
        model_from_mapping("bad", {"kind": "neural"})


def test_defaults_omit_dark_materials() -> None:
    d = ColourBook.defaults()
    for name in (BLACKSTONE, BASALT, NETHER_BRICKS, OBSIDIAN, IRON_BARS, VOID):
        assert name not in d
    assert all(not d.get(n).calibrated and d.get(n).confidence_scale < 1.0 for n in d.names())  # type: ignore[union-attr]
    assert EYE_SPRITE in d and WARPED in d


def test_frame_quality() -> None:
    assert not frame_quality(syn.uniform(720, 1280, (0, 0, 0))).informative
    assert not frame_quality(syn.uniform(720, 1280, (200, 200, 200))).informative
    assert frame_quality(syn.noise_background(720, 1280)).informative
    assert not frame_quality(np.zeros((10, 10), np.uint8)).informative
    assert exclusion_mask((10, 10), []) is None
    m = exclusion_mask((10, 10), [(2, 2, 3, 3)])
    assert m is not None and m[3, 3] == 0 and m[0, 0] == 255


# --- structures -------------------------------------------------------------------------------------


@pytest.fixture
def nether_book(palettes) -> ColourBook:
    return ColourBook(
        {
            BLACKSTONE: PaletteModel(BLACKSTONE, tuple(palettes["blackstone"]), tol=8),  # type: ignore[arg-type]
            NETHER_BRICKS: PaletteModel(NETHER_BRICKS, tuple(palettes["bricks"]), tol=8),  # type: ignore[arg-type]
        }
    )


def test_bastion_mass_bearing(nether_book: ColourBook, palettes, cam70: CameraModel) -> None:
    img = syn.uniform(720, 1280, (40, 40, 120))  # netherrack-ish red background (BGR)
    syn.fill_screen_rect(img, (100, 250, 220, 160), palettes["blackstone"], seed=1)
    facing = Facing(30.0, 0.0)
    dets = ColourMassBearing(nether_book).detect(img, cam70, facing)
    assert [d.cls for d in dets] == ["structure.bastion"]
    d = dets[0]
    assert d.yaw_offset_deg is not None and d.yaw_offset_deg < -25.0  # mass on the left
    assert d.world_yaw == pytest.approx(wrap_degrees(30.0 + d.yaw_offset_deg), abs=1e-6)
    assert d.distance_est is None and "colour_mass" in d.tags
    # the centroid sits inside the painted rect
    assert d.center_px is not None and 100 <= d.center_px[0] <= 320


BASALT_RGB = [(120, 118, 100), (140, 138, 118)]  # synthetic, distinct from the synthetic blackstone


def test_blackstone_with_basalt_is_a_delta_not_a_bastion(nether_book: ColourBook, palettes, cam70: CameraModel) -> None:
    book = nether_book.merged(ColourBook({BASALT: PaletteModel(BASALT, tuple(BASALT_RGB), tol=8)}))  # type: ignore[arg-type]
    img = syn.uniform(720, 1280, (40, 40, 120))
    syn.fill_screen_rect(img, (100, 250, 220, 160), palettes["blackstone"], seed=1)  # natural blackstone in a delta
    syn.fill_screen_rect(img, (400, 200, 300, 200), BASALT_RGB, seed=2)
    dets = ColourMassBearing(book).detect(img, cam70, Facing(0.0, 0.0))
    classes = [d.cls for d in dets]
    assert "structure.bastion" not in classes and "biome.basalt_deltas" in classes
    # without basalt in view the bastion bearing is reported (checked)
    img2 = syn.uniform(720, 1280, (40, 40, 120))
    syn.fill_screen_rect(img2, (100, 250, 220, 160), palettes["blackstone"], seed=1)
    (bastion,) = ColourMassBearing(book).detect(img2, cam70, Facing(0.0, 0.0))
    assert bastion.cls == "structure.bastion" and "basalt_unchecked" not in bastion.tags
    # without a basalt model it is qualified and its confidence halved
    (unchecked,) = ColourMassBearing(nether_book).detect(img2, cam70, Facing(0.0, 0.0))
    assert "basalt_unchecked" in unchecked.tags and unchecked.confidence == pytest.approx(bastion.confidence * 0.5)


def test_bastion_palette_excludes_natural_blackstone() -> None:
    assert "blackstone" not in TEXTURE_SOURCES[BLACKSTONE] and "blackstone_top" not in TEXTURE_SOURCES[BLACKSTONE]
    assert "polished_blackstone_bricks" in TEXTURE_SOURCES[BLACKSTONE] and "basalt_side" in TEXTURE_SOURCES[BASALT]


def test_fortress_and_bastion_both_reported(nether_book: ColourBook, palettes, cam70: CameraModel) -> None:
    img = syn.uniform(720, 1280, (40, 40, 120))
    syn.fill_screen_rect(img, (100, 250, 200, 150), palettes["blackstone"], seed=1)
    syn.fill_screen_rect(img, (900, 200, 250, 200), palettes["bricks"], seed=2)
    dets = ColourMassBearing(nether_book).detect(img, cam70, None)
    assert sorted(d.cls for d in dets) == ["structure.bastion", "structure.fortress"]
    assert all(d.world_yaw is None for d in dets)  # facing unknown: relative bearings only


def test_small_specks_and_missing_models_report_nothing(nether_book: ColourBook, palettes, cam70: CameraModel) -> None:
    img = syn.uniform(720, 1280, (40, 40, 120))
    syn.fill_screen_rect(img, (600, 300, 12, 12), palettes["blackstone"], seed=1)
    assert ColourMassBearing(nether_book).detect(img, cam70, None) == []
    syn.fill_screen_rect(img, (100, 250, 220, 160), palettes["blackstone"], seed=1)
    assert ColourMassBearing(ColourBook.defaults()).detect(img, cam70, None) == []
    assert ColourMassBearing(ColourBook.defaults()).available_cues() == [WARPED]


def test_warped_forest_with_defaults(cam70: CameraModel) -> None:
    img = syn.uniform(720, 1280, (40, 40, 120))
    syn.fill_screen_rect(img, (800, 300, 300, 200), [(22, 126, 134), (43, 114, 101)], seed=4)
    dets = ColourMassBearing(ColourBook.defaults()).detect(img, cam70, Facing(0.0, 0.0))
    assert [d.cls for d in dets] == ["biome.warped_forest"]
    assert dets[0].yaw_offset_deg is not None and dets[0].yaw_offset_deg > 0
    assert dets[0].confidence <= 0.5  # uncalibrated default


def test_bearing_accumulator_peak_and_wraparound() -> None:
    acc = BearingAccumulator()
    assert acc.peak() is None
    rng = np.random.default_rng(0)
    for y in rng.normal(179.0, 1.5, size=200):
        acc.add(float(y), 1.0)
    for y in rng.uniform(-180, 180, size=50):
        acc.add(float(y), 0.2)
    pk = acc.peak()
    assert pk is not None
    assert abs(wrap_degrees(pk.yaw - 179.0)) < 1.0
    assert pk.spread_deg < 4.0 and pk.strength > 0.5 * pk.total
    assert acc.peak(min_total=1e9) is None
    d = make_detection("structure.bastion", (0, 0, 10, 10), CameraModel(100, 100, 70.0), Facing(10.0, 0.0), confidence=0.5)
    assert acc.add_detection(d)
    assert not acc.add_detection(make_detection("structure.bastion", (0, 0, 10, 10), None, None, confidence=0.5))
    with pytest.raises(ValueError):
        BearingAccumulator(bin_deg=7.0)


# --- crystals -----------------------------------------------------------------------------------------


def _crystal_det(bbox=(600, 200, 640, 240)) -> Detection:
    return Detection(cls=CRYSTAL_CLS, bbox_px=bbox, confidence=0.8, tags=("hitbox_visible",))


def test_crystal_on_a_pillar_and_caged(palettes) -> None:
    bars_rgb = [(150, 150, 150), (110, 110, 112)]
    book = ColourBook(
        {
            OBSIDIAN: PaletteModel(OBSIDIAN, tuple(palettes["obsidian"]), tol=10),  # type: ignore[arg-type]
            IRON_BARS: PaletteModel(IRON_BARS, tuple(bars_rgb), scale_lo=0.9, scale_hi=1.1, tol=6),  # type: ignore[arg-type]
        }
    )
    img = syn.uniform(720, 1280, (20, 16, 18))
    syn.fill_screen_rect(img, (605, 240, 30, 200), palettes["obsidian"], seed=1)  # pillar below the box
    ann = CrystalAnnotator(book)
    d = ann.annotate(_crystal_det(), img)
    assert "on_pillar" in d.tags and "caged" not in d.tags
    for x in range(585, 660, 6):  # vertical bars around the crystal
        syn.fill_screen_rect(img, (x, 185, 2, 70), bars_rgb, seed=x)
    d2 = ann.annotate(_crystal_det(), img)
    assert {"on_pillar", "caged"} <= set(d2.tags)


def test_crystal_annotation_needs_models_and_crystals(palettes) -> None:
    img = syn.uniform(720, 1280, (20, 16, 18))
    syn.fill_screen_rect(img, (605, 240, 30, 200), palettes["obsidian"], seed=1)
    d = _crystal_det()
    unknown = CrystalAnnotator(ColourBook.defaults()).annotate(d, img)  # no models: explicitly unknown, not "false"
    assert {"pillar_unknown", "cage_unknown"} <= set(unknown.tags)
    assert "on_pillar" not in unknown.tags and "caged" not in unknown.tags
    other = Detection(cls="entity.minecraft.enderman", bbox_px=(600, 200, 640, 240), confidence=0.8)
    assert CrystalAnnotator(ColourBook({OBSIDIAN: PaletteModel(OBSIDIAN, ((20, 12, 34),))})).annotate(other, img) is other
    assert count_crystals([d, other, d]) == 2


def test_crystal_too_small_or_at_the_frame_edge_is_unknown(palettes) -> None:
    bars_rgb = [(150, 150, 150), (110, 110, 112)]
    book = ColourBook(
        {
            OBSIDIAN: PaletteModel(OBSIDIAN, tuple(palettes["obsidian"]), tol=10),  # type: ignore[arg-type]
            IRON_BARS: PaletteModel(IRON_BARS, tuple(bars_rgb), scale_lo=0.9, scale_hi=1.1, tol=6),  # type: ignore[arg-type]
        }
    )
    img = syn.uniform(720, 1280, (20, 16, 18))
    far = CrystalAnnotator(book).annotate(_crystal_det((600, 300, 610, 310)), img)  # 10 px: bars unresolvable
    assert "cage_unknown" in far.tags and "pillar_unknown" not in far.tags  # pillar checked: not on one
    edge = CrystalAnnotator(book).annotate(_crystal_det((600, 690, 640, 719)), img)  # strip below is out of frame
    assert "pillar_unknown" in edge.tags
    checked = CrystalAnnotator(book).annotate(_crystal_det(), img)
    assert not {"on_pillar", "pillar_unknown", "caged", "cage_unknown"} & set(checked.tags)  # checked: neither


def test_built_book_leaves_out_structure_jar_palettes() -> None:
    """The jar's palettes for the dark structure materials matched netherrack and shadows on every live Nether frame
    (2026-11-16): the built book keeps none of them, warped is the saturated-teal default, calibration still wins."""
    from rsg.perception.detector.sources import JAR_PALETTE_UNUSED, build_colour_book

    book = build_colour_book(SyntheticAssetSource(seed=1))
    for name in (BLACKSTONE, BASALT, NETHER_BRICKS):
        assert name not in book
    assert isinstance(book.get(WARPED), HsvRangeModel) and LAVA in book and OBSIDIAN in book
    assert ColourMassBearing(book).available_cues() == [WARPED]
    cal = {NETHER_BRICKS: {"kind": "palette", "colours_rgb": [[44, 21, 26]], "scale": [0.8, 1.2], "tol": 6}}
    assert isinstance(build_colour_book(SyntheticAssetSource(seed=1), cal).get(NETHER_BRICKS), PaletteModel)
    assert set(JAR_PALETTE_UNUSED) == {BLACKSTONE, BASALT, NETHER_BRICKS, WARPED}
