"""Lava / fire / void-edge hazards on synthetic frames."""

import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.observation import HazardKind
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.camera import CameraModel
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import VOID, ColourBook, PaletteModel
from rsg.perception.vision.frame_ops import exclusion_mask
from rsg.perception.vision.hazards import LavaFireDetector, LavaParticleDetector, VoidEdgeDetector, region_to_observation

EYE_H = 1.62
DRIP_RGB = [(255, 73, 21), (213, 61, 18)]
# procedural lava: HSV boxes (OpenCV units) with the statistics of the vanilla lava_still texture
LAVA_LIKE_HSV = [((9, 12), (222, 246), (202, 222)), ((13, 17), (200, 240), (212, 232))]
FEET = Vec3(0.5, 64.0, 0.5)
EYE = Vec3(FEET.x, FEET.y + EYE_H, FEET.z)


def _ground_quad(x0: float, x1: float, z0: float, z1: float, y: float = 64.0) -> list[Vec3]:
    return [Vec3(x0, y, z0), Vec3(x1, y, z0), Vec3(x1, y, z1), Vec3(x0, y, z1)]


def test_lava_pool_ahead_bearing_and_ground_distance(book: ColourBook, palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 35.0)
    img = syn.noise_background(720, 1280, seed=2)
    assert syn.fill_world_quad(img, cam70, EYE, facing, _ground_quad(-1.5, 2.5, 6.5, 9.5), palettes["lava"], seed=1)
    regions = LavaFireDetector(book).regions(img)
    assert len(regions) == 1 and regions[0].kind is HazardKind.LAVA
    obs = region_to_observation(regions[0], cam70, facing, eye_height=EYE_H, eye_position=EYE)
    assert obs.kind is HazardKind.LAVA
    # a LOWER bound: measured to the plane one block above the feet (lava surfaces may be that high)
    assert obs.distance_est is not None and obs.distance_est <= 6.0
    assert obs.distance_est == pytest.approx(6.0 * (EYE_H - 1.0) / EYE_H, abs=0.3)
    assert obs.yaw_offset_deg is not None and abs(obs.yaw_offset_deg) < 6.0
    assert obs.position is not None and obs.position.y == pytest.approx(65.0)
    assert 0.2 <= obs.confidence <= 0.95
    # measured to the feet plane explicitly, the true edge distance is recovered (6 blocks ahead of the eye)
    feet = region_to_observation(regions[0], cam70, facing, eye_height=EYE_H, eye_position=EYE, plane_above_feet=0.0)
    assert feet.distance_est == pytest.approx(6.0, abs=0.6)
    assert feet.position is not None and abs(feet.position.z - 6.5) < 0.7 and feet.position.y == pytest.approx(64.0)


@pytest.mark.parametrize("surface_y", [64.0, 64.9, 65.0])
@pytest.mark.parametrize("pitch", [25.0, 40.0])
def test_lava_distance_is_a_lower_bound_up_to_one_block_above_the_feet(surface_y: float, pitch: float, book: ColourBook, palettes, cam70: CameraModel) -> None:
    """Lava on the floor at the player's level (surface up to a block above the feet) never reads too far."""
    facing = Facing(0.0, pitch)
    img = syn.noise_background(720, 1280, seed=2)
    z_near = 3.5
    assert syn.fill_world_quad(img, cam70, EYE, facing, _ground_quad(-1.5, 2.5, z_near, z_near + 3.0, y=surface_y), palettes["lava"], seed=1)
    regions = LavaFireDetector(book).regions(img)
    assert regions
    obs = region_to_observation(regions[0], cam70, facing, eye_height=EYE_H, eye_position=EYE)
    true_d = z_near - EYE.z
    assert obs.distance_est is not None and obs.distance_est <= true_d + 0.05


def test_sneaking_eye_height_gives_nearer_distances(book: ColourBook, palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 35.0)
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_world_quad(img, cam70, EYE, facing, _ground_quad(-1.5, 2.5, 6.5, 9.5), palettes["lava"], seed=1)
    r = LavaFireDetector(book).regions(img)[0]
    stand = region_to_observation(r, cam70, facing, eye_height=EYE_H, eye_position=EYE).distance_est
    sneak = region_to_observation(r, cam70, facing, eye_height=1.27, eye_position=EYE).distance_est
    assert stand is not None and sneak is not None and sneak < stand


def test_lava_filling_the_frame_bottom_is_at_distance_zero(book: ColourBook, palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 10.0)
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_screen_rect(img, (300, 560, 600, 160), palettes["lava"], seed=1)  # reaches the bottom row
    regions = LavaFireDetector(book).regions(img)
    assert regions and regions[0].touches_bottom
    obs = region_to_observation(regions[0], cam70, facing, eye_height=EYE_H, eye_position=EYE)
    assert obs.distance_est == 0.0 and obs.confidence < regions[0].confidence
    # even without the camera pitch the lower bound holds
    assert region_to_observation(regions[0], cam70, None, eye_height=None, eye_position=None).distance_est == 0.0


def test_void_region_at_the_frame_bottom_is_at_distance_zero(palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 50.0)
    img = syn.uniform(720, 1280, (10, 8, 8))  # void below and ahead: standing at the very edge
    end_stone = [(220, 222, 160), (200, 205, 140)]
    syn.fill_screen_rect(img, (0, 0, 1280, 200), end_stone, seed=3)
    book = ColourBook({VOID: PaletteModel(VOID, tuple(palettes["void"]), scale_lo=0.5, scale_hi=2.0, tol=12)})  # type: ignore[arg-type]
    regions = VoidEdgeDetector(book).regions(img, cam70, facing)
    assert regions and regions[0].touches_bottom
    assert region_to_observation(regions[0], cam70, facing, eye_height=EYE_H, eye_position=EYE).distance_est == 0.0


def test_lava_particles_without_a_surface(book: ColourBook, palettes, cam70: CameraModel) -> None:
    img = syn.noise_background(720, 1280, seed=21)
    rng = np.random.default_rng(4)
    pts = [(int(x), int(y)) for x, y in zip(rng.integers(100, 1180, 7), rng.integers(80, 640, 7))]
    for i, (x, y) in enumerate(pts):
        c = DRIP_RGB[i % 2]  # dripping-lava particles: a grey sprite tinted (1.0, 0.29, 0.08)
        img[y : y + 3, x : x + 3] = (c[2], c[1], c[0])
    det = LavaParticleDetector(book)
    assert det.available
    specks = det.specks(img)
    assert len(specks) == len(pts)
    assert LavaFireDetector(book).regions(img) == []  # too small for the surface detector
    obs = [region_to_observation(r, cam70, Facing(0.0, 0.0), eye_height=EYE_H, eye_position=EYE, distance_known=False) for r in specks]
    assert all(o.kind is HazardKind.LAVA and o.distance_est is None and o.yaw_offset_deg is not None for o in obs)
    assert all(o.confidence <= 0.5 for o in obs)
    # a lava surface alone yields no specks (its fringe belongs to it)
    surf = syn.noise_background(720, 1280, seed=2)
    syn.fill_world_quad(surf, cam70, EYE, Facing(0.0, 35.0), _ground_quad(-1.5, 2.5, 6.5, 9.5), palettes["lava"], seed=1)
    assert det.specks(surf) == []
    assert LavaParticleDetector(ColourBook({})).specks(img) == []


def test_lava_to_the_left_has_negative_yaw_offset(book: ColourBook, palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 30.0)  # facing south: east (+X) is to the LEFT
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_world_quad(img, cam70, EYE, facing, _ground_quad(4.0, 7.0, 5.0, 8.0), palettes["lava"], seed=1)
    obs = [region_to_observation(r, cam70, facing, eye_height=EYE_H, eye_position=EYE) for r in LavaFireDetector(book).regions(img)]
    assert len(obs) == 1 and obs[0].yaw_offset_deg is not None and obs[0].yaw_offset_deg < -20.0


def test_unknown_pitch_or_eye_height_gives_unknown_distance(book: ColourBook, palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 35.0)
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_world_quad(img, cam70, EYE, facing, _ground_quad(-1.0, 1.0, 5.0, 7.0), palettes["lava"], seed=1)
    r = LavaFireDetector(book).regions(img)[0]
    assert region_to_observation(r, cam70, None, eye_height=EYE_H, eye_position=None).distance_est is None
    assert region_to_observation(r, cam70, facing, eye_height=None, eye_position=EYE).distance_est is None
    assert region_to_observation(r, None, facing, eye_height=EYE_H, eye_position=EYE).yaw_offset_deg is None


def test_fire_sprite_is_fire_not_lava(book: ColourBook, palettes) -> None:
    img = syn.noise_background(720, 1280, seed=4)
    # a ragged, tall flame: vertical tongues with gaps
    for i, x in enumerate(range(600, 680, 16)):
        syn.fill_screen_rect(img, (x, 300 + (i % 2) * 20, 8, 120 - (i % 2) * 20), palettes["fire"], seed=i)
    regions = LavaFireDetector(book).regions(img)
    assert regions and all(r.kind is HazardKind.FIRE for r in regions)


def test_blank_and_plain_frames_have_no_hazards(book: ColourBook) -> None:
    det = LavaFireDetector(book)
    assert det.regions(syn.uniform(720, 1280)) == []
    assert det.regions(syn.noise_background(720, 1280, seed=8)) == []


def test_uncalibrated_defaults_still_find_lava_with_lower_confidence(palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 35.0)
    img = syn.noise_background(720, 1280, seed=2)
    lava_tex = syn.procedural_texture(LAVA_LIKE_HSV, weights=(0.8, 0.2), seed=3)  # the recorded lava_still statistics
    syn.fill_world_quad_texture(img, cam70, EYE, facing, _ground_quad(-1.5, 2.5, 6.5, 9.5), lava_tex, tiles=(4, 3))
    regions = LavaFireDetector(ColourBook.defaults()).regions(img)
    assert regions and regions[0].kind in (HazardKind.LAVA, HazardKind.FIRE)
    assert regions[0].confidence <= 0.7


def test_exclusion_mask_hides_hazards(book: ColourBook, palettes) -> None:
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_screen_rect(img, (100, 600, 200, 60), palettes["lava"], seed=1)
    keep = exclusion_mask((720, 1280), [(0, 560, 400, 160)])
    assert LavaFireDetector(book).regions(img, keep) == []
    assert LavaFireDetector(book).regions(img) != []


def test_no_models_means_not_available() -> None:
    assert not LavaFireDetector(ColourBook({})).available
    assert LavaFireDetector(ColourBook({})).regions(syn.noise_background(72, 128)) == []


def test_void_edge_in_the_end(palettes, cam70: CameraModel) -> None:
    facing = Facing(0.0, 30.0)
    img = syn.uniform(720, 1280, (10, 8, 8))  # void / End sky everywhere
    end_stone = [(220, 222, 160), (200, 205, 140)]
    syn.fill_world_quad(img, cam70, EYE, facing, _ground_quad(-12.0, 12.0, 0.6, 8.0), end_stone, seed=3)
    book = ColourBook({VOID: PaletteModel(VOID, tuple(palettes["void"]), scale_lo=0.5, scale_hi=2.0, tol=12)})  # type: ignore[arg-type]
    det = VoidEdgeDetector(book)
    regions = det.regions(img, cam70, facing)
    assert regions and regions[0].kind is HazardKind.VOID
    obs = region_to_observation(regions[0], cam70, facing, eye_height=EYE_H, eye_position=EYE)
    assert obs.distance_est == pytest.approx(7.5, abs=1.0)  # edge at z = 8 (eye at z = 0.5)
    # the void model alone (no facing -> no horizon) reports nothing
    assert det.regions(img, cam70, None) == []
    # nothing above the horizon counts: looking up at the sky gives no edge
    assert det.regions(img, cam70, Facing(0.0, -40.0)) == []


def test_void_detector_needs_a_calibrated_model(cam70: CameraModel) -> None:
    assert not VoidEdgeDetector(ColourBook.defaults()).available
    assert VoidEdgeDetector(ColourBook.defaults()).regions(syn.uniform(720, 1280), cam70, Facing(0.0, 30.0)) == []


def test_magma_classified_when_modelled(cam70: CameraModel) -> None:
    from rsg.perception.vision.colour import MAGMA

    magma_rgb = [(140, 60, 20), (90, 30, 10)]
    img = syn.noise_background(720, 1280, seed=6)
    syn.fill_screen_rect(img, (500, 500, 200, 120), magma_rgb, seed=2)
    book = ColourBook({MAGMA: PaletteModel(MAGMA, tuple(magma_rgb), tol=15)})  # type: ignore[arg-type]
    regions = LavaFireDetector(book).regions(img)
    assert regions and regions[0].kind is HazardKind.MAGMA


def test_facts_eye_height_drives_ground_distance(facts_factory) -> None:
    from rsg.perception.detector.entity_sizes import EntitySizeTable

    sizes = EntitySizeTable(facts_factory())
    assert sizes.player_eye_height(sneaking=False) == pytest.approx(EYE_H)
    assert sizes.player_eye_height(sneaking=True) == pytest.approx(1.27)
    assert sizes.player_eye_height() == pytest.approx(1.27)  # unknown: the smaller (nearer distances)
    no_stand = EntitySizeTable(facts_factory(with_player_eye=False))
    assert no_stand.player_eye_height(sneaking=False) is None and no_stand.player_eye_height() is None
    no_sneak = EntitySizeTable(facts_factory(with_sneak_eye=False))
    assert no_sneak.player_eye_height(sneaking=False) == pytest.approx(EYE_H)
    assert no_sneak.player_eye_height() is None and no_sneak.player_eye_height(sneaking=True) is None
    assert EntitySizeTable(FactBase.load_core()).player_eye_height() is None
    assert np.isfinite(EYE_H)
