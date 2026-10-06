"""HazardCoverage / HazardScan: the classical HAZARDS reading says WHERE it looked.

Without learned weights the colour cues are the hazard source. The reading's own confidence
stays the completeness prior (nothing behind the player was looked at), and the payload carries
a coverage: known-clear only where the view actually showed usable pixels, unknown elsewhere.
"""

import copy
import pickle

import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.observation import HazardKind, HazardObservation, ReadingStatus
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Facing, Vec3
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.sources import DetectionSource, DetectorSources, EyeTrackSource, HazardSource, SharedPerception
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.coverage import CoverageRegion, HazardCoverage, HazardScan, coverage_of
from rsg.perception.vision.hints import META_EXCLUDE, META_FACING, META_FOV, META_POSITION, META_SCENE_VISIBLE, META_SNEAKING, StaticHints, ViewHints

FEET = Vec3(0.5, 64.0, 0.5)
EYE = Vec3(0.5, 65.62, 0.5)
FACING = Facing(0.0, 35.0)  # yaw 0 looks along +z


def stamp() -> Stamp:
    return Stamp(tick=1, wall=0.05)


def sources(facts: FactBase, book: ColourBook) -> DetectorSources:
    shared = SharedPerception(facts, book=book, hints=StaticHints(ViewHints(gui_scale=2)))
    return DetectorSources(shared, DetectionSource(shared), HazardSource(shared), EyeTrackSource(shared))


def frame(img, *, facing: Facing | None = FACING, **meta):
    m = {META_FOV: 70.0, META_POSITION: FEET, META_SNEAKING: False, META_SCENE_VISIBLE: True, **meta}
    if facing is not None:
        m[META_FACING] = facing
    return syn.make_frame(img, meta=m)


def ground(x: float, z: float) -> Vec3:
    return Vec3(x, FEET.y, z)


async def test_classical_reading_carries_its_coverage(facts: FactBase, book: ColourBook) -> None:
    r = await sources(facts, book).hazards.read(frame(syn.noise_background(720, 1280, seed=2)), stamp())
    assert r.status is ReadingStatus.OK and r.value == ()  # still a plain empty tuple for every consumer
    assert isinstance(r.value, HazardScan)
    # completeness unchanged: nothing behind the player was looked at, so no consumer may read "clear around"
    assert r.confidence == pytest.approx(0.5)
    cov = coverage_of(r.value)
    assert cov is not None and cov.confidence == pytest.approx(0.85)
    assert cov.kinds == frozenset({HazardKind.LAVA, HazardKind.FIRE})  # no magma model in this book; drops never classical
    assert not cov.checks(HazardKind.DROP) and not cov.checks(HazardKind.VOID)
    assert "view only" in (r.detail or "") and "behind" in (r.detail or "")


async def test_coverage_is_the_visible_unobstructed_view_only(facts: FactBase, book: ColourBook) -> None:
    hud = (440, 600, 400, 120)  # an overlay rect (the HUD strip) at the bottom centre
    r = await sources(facts, book).hazards.read(frame(syn.noise_background(720, 1280, seed=2), **{META_EXCLUDE: [hud]}), stamp())
    cov = coverage_of(r.value)
    assert cov.sees(EYE, FACING, ground(0.5, 4.5))  # straight ahead, mid frame: verified
    assert not cov.sees(EYE, FACING, ground(0.5, -2.5))  # behind the player: never clear
    assert not cov.sees(EYE, FACING, ground(4.5, 0.5))  # beside the player: outside the frustum
    assert not cov.sees(EYE, FACING, ground(0.5, 1.0))  # below the frame bottom (the near field)
    assert not cov.sees(EYE, FACING, ground(0.5, 40.0))  # beyond the trusted range
    # under the overlay rect: find a ground point projecting into it
    cam = CameraModel(1280, 720, 70.0)
    under = cam.ground_point(EYE, 640.0, 670.0, FACING, EYE.y - FEET.y)
    assert under is not None and not cov.sees(EYE, FACING, under)
    # the same point with another facing is judged with THAT facing (the caller passes F3's)
    assert cov.sees(EYE, Facing(180.0, 35.0), ground(0.5, -3.5))


async def test_hand_regions_are_not_vouched_for(facts: FactBase, book: ColourBook) -> None:
    r = await sources(facts, book).hazards.read(frame(syn.noise_background(720, 1280, seed=2)), stamp())
    cov = coverage_of(r.value)
    cam = CameraModel(1280, 720, 70.0)
    hand = cam.ground_point(EYE, 1150.0, 650.0, FACING, EYE.y - FEET.y)  # bottom right: the main hand / held item
    centre = cam.ground_point(EYE, 640.0, 450.0, FACING, EYE.y - FEET.y)
    assert hand is not None and centre is not None
    assert not cov.sees(EYE, FACING, hand) and cov.sees(EYE, FACING, centre)


async def test_detected_lava_is_a_hole_and_is_locatable_without_the_facing_hint(facts: FactBase, book: ColourBook, palettes, cam70) -> None:
    img = syn.noise_background(720, 1280, seed=2)
    quad = [Vec3(-1.5, 64.0, 5.5), Vec3(2.5, 64.0, 5.5), Vec3(2.5, 64.0, 8.5), Vec3(-1.5, 64.0, 8.5)]
    syn.fill_world_quad(img, cam70, EYE, FACING, quad, palettes["lava"], seed=1)
    r = await sources(facts, book).hazards.read(frame(img, facing=None), stamp())  # no facing hint (first frame after a turn)
    (lava,) = r.value
    assert lava.kind is HazardKind.LAVA and lava.position is None  # the source alone cannot place it
    cov = coverage_of(r.value)
    assert not cov.sees(EYE, FACING, ground(0.5, 7.0))  # inside the lava region: not "clear"
    (reg,) = [g for g in cov.regions if g.kind is HazardKind.LAVA]
    p = cov.locate(reg, EYE, FACING, 1.62)  # the consumer places it with the exact (F3) facing
    # measured to the plane one block above the feet: a lower bound, never farther than the pool's near edge (z 5.5)
    assert p is not None and p.y == pytest.approx(65.0) and p.z == pytest.approx(0.5 + 5.0 * 0.62 / 1.62, abs=0.3) and p.z < 5.5


async def test_uncalibrated_models_and_unknown_fov_verify_nothing_at_the_floor(facts: FactBase, book: ColourBook) -> None:
    r = await sources(facts, ColourBook.defaults()).hazards.read(frame(syn.noise_background(720, 1280, seed=2)), stamp())
    assert coverage_of(r.value).confidence < 0.6  # below any risk-policy floor
    img = syn.noise_background(720, 1280, seed=2)
    f = syn.make_frame(img, meta={META_POSITION: FEET, META_FACING: FACING})  # no FOV
    r2 = await sources(facts, book).hazards.read(f, stamp())
    cov = coverage_of(r2.value)
    assert cov is not None and cov.empty and not cov.sees(EYE, FACING, ground(0.5, 4.5))


async def test_gui_screen_is_still_unknown(facts: FactBase, book: ColourBook) -> None:
    r = await sources(facts, book).hazards.read(frame(syn.noise_background(720, 1280, seed=2), **{META_SCENE_VISIBLE: False}), stamp())
    assert r.status is ReadingStatus.UNKNOWN and r.value is None


def test_hazard_scan_is_a_tuple_that_keeps_its_coverage() -> None:
    cov = HazardCoverage.from_keep(CameraModel(128, 72, 70.0), None, kinds=[HazardKind.LAVA], confidence=0.85, cell_px=4)
    h = HazardObservation(kind=HazardKind.LAVA, distance_est=3.0, confidence=0.9)
    scan = HazardScan([h], cov)
    assert scan == (h,) and isinstance(scan, tuple) and len(scan) == 1 and scan[0] is h
    for clone in (copy.copy(scan), copy.deepcopy(scan), pickle.loads(pickle.dumps(scan))):
        assert clone == (h,) and coverage_of(clone) is not None and coverage_of(clone).kinds == cov.kinds
    assert coverage_of((h,)) is None  # a plain tuple: the producer vouches for its whole range


def test_from_keep_cells_need_every_pixel_and_are_eroded() -> None:
    cam = CameraModel(160, 80, 70.0)
    keep = np.full((80, 160), 255, np.uint8)
    keep[:, 80] = 0  # one unusable pixel column
    cov = HazardCoverage.from_keep(cam, keep, kinds=[HazardKind.LAVA], confidence=0.9, cell_px=8, erode_cells=1, border_frac=0.0)
    assert not cov.mask[:, 10].any()  # the cell containing the column
    assert not cov.mask[:, 9].any() and not cov.mask[:, 11].any()  # and its neighbours (eroded)
    assert cov.mask[2:-2, 5].all()
    hole = HazardCoverage.from_keep(cam, None, kinds=[HazardKind.LAVA], confidence=0.9, holes=[(0, 0, 40, 40)], cell_px=8, erode_cells=0, border_frac=0.0)
    assert not hole.mask[:5, :5].any() and hole.mask[6:, 6:].all()


def test_particles_are_never_located() -> None:
    cov = HazardCoverage.from_keep(CameraModel(1280, 720, 70.0), None, kinds=[HazardKind.LAVA], confidence=0.85)
    speck = CoverageRegion(kind=HazardKind.LAVA, nearest_px=(640.0, 500.0), bbox=(636, 496, 644, 504), located=False)
    assert cov.locate(speck, EYE, FACING, 1.62) is None
    bottom = CoverageRegion(kind=HazardKind.LAVA, nearest_px=(640.0, 719.0), bbox=(600, 650, 700, 720), plane_above_feet=1.0, touches_bottom=True)
    p = cov.locate(bottom, EYE, FACING, 1.62)
    assert p is not None and abs(p.x - EYE.x) < 0.31 and 0.0 < p.z - EYE.z <= 0.31  # at the feet, along its bearing


@pytest.mark.parametrize("dim", [Dimension.OVERWORLD, Dimension.NETHER])
async def test_reading_payload_contract_unchanged(dim, facts: FactBase, book: ColourBook) -> None:
    from rsg.core.observation import CHANNEL_PAYLOAD, ObsChannel

    from rsg.perception.vision.hints import META_DIMENSION

    r = await sources(facts, book).hazards.read(frame(syn.noise_background(720, 1280, seed=5), **{META_DIMENSION: dim}), stamp())
    assert isinstance(r.value, tuple) and all(isinstance(h, HazardObservation) for h in r.value)
    assert CHANNEL_PAYLOAD[ObsChannel.HAZARDS] is not None


@pytest.fixture(scope="module")
def jar_assets():
    import os

    path = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not path or not os.path.isfile(path):
        pytest.skip("needs RSG__PATHS__CLIENT_JAR_PATH (the user's 1.16.1 client jar)")
    from rsg.core.assets import JarAssetSource

    return JarAssetSource(path)


async def test_jar_lava_pool_is_reported_and_never_verified_clear(jar_assets, facts: FactBase, cam70) -> None:
    from rsg.perception.detector.sources import build_colour_book

    book = build_colour_book(assets=jar_assets)
    img = syn.noise_background(720, 1280, seed=2)
    quad = [Vec3(-1.0, 64.0, 4.0), Vec3(2.0, 64.0, 4.0), Vec3(2.0, 64.0, 7.0), Vec3(-1.0, 64.0, 7.0)]
    assert syn.fill_world_quad_texture(img, cam70, EYE, FACING, quad, syn.texture_frame(jar_assets.item_texture("lava_still"), 3), tiles=(3, 3))
    r = await sources(facts, book).hazards.read(frame(img), stamp())
    assert [h.kind for h in r.value] == [HazardKind.LAVA]
    cov = coverage_of(r.value)
    assert cov.confidence == pytest.approx(0.85)  # jar palettes count as calibrated
    for x, z in ((0.5, 5.5), (-0.5, 4.5), (1.5, 6.5)):
        assert not cov.sees(EYE, FACING, ground(x, z))  # on the pool: hazard, not clear
    assert cov.sees(EYE, FACING, ground(-3.0, 9.0))  # clear floor elsewhere in view
    (reg,) = cov.regions
    p = cov.locate(reg, EYE, FACING, 1.62)
    assert p is not None and p.z <= 4.0 + 0.3  # never farther than the pool's near edge
