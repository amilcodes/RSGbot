"""Regressions from the live 1.16.1 bring-up: GUI and texture false positives, and true positives.

The live frames (plains village, a house interior, the Game Menu; no lava, fire, magma or
portal, F3+B off) gave 8-20 hazard regions and dozens of hitbox boxes per frame. Each
false-positive class is rebuilt here on SYNTHETIC frames (no captures, no Mojang bitmaps):

* the HUD (hearts, hunger drumsticks, hotbar) without exclusion rects;
* the scene seen through the translucent F3 boxes, and F3 / chat / formatting-colour text
  read as hitbox outlines and dragon parts;
* torches, oak planks / doors, white and orange terracotta, toasts and container icons.

The procedural textures use the recorded colour statistics of the vanilla textures. When
``RSG__PATHS__CLIENT_JAR_PATH`` points at a 1.16.1 client jar, the same scenes are also
built from the jar's own textures at test time (lava_still, fire_0, magma, torch, the
confuser blocks); those tests are skipped otherwise.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, HazardKind, ReadingStatus
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Facing, Vec3
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.sources import DetectionSource, DetectorSourceConfig, DetectorSources, EyeTrackSource, HazardSource, SharedPerception
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import FIRE, LAVA, MAGMA, ColourBook, HazardSignature
from rsg.perception.vision.gui_mask import auto_gui_scale, gui_exclusion, hud_rects
from rsg.perception.vision.hazards import LavaFireDetector, LavaParticleDetector
from rsg.perception.vision.hints import META_FACING, META_FOV, META_HITBOXES, META_POSITION, StaticHints, ViewHints
from rsg.perception.vision.hitboxes import HitboxExtractor

EYE_H = 1.62
FEET = Vec3(0.5, 64.0, 0.5)
EYE = Vec3(FEET.x, FEET.y + EYE_H, FEET.z)

# procedural textures: HSV boxes (OpenCV units) with the statistics of the vanilla textures
LAVA_HSV = [((9, 12), (222, 246), (202, 222)), ((13, 17), (200, 240), (212, 232))]
FIRE_HSV = [((11, 16), (245, 255), (178, 205)), ((16, 22), (230, 255), (200, 230)), ((0, 180), (0, 30), (240, 255))]
OAK_PLANKS_HSV = [((17, 19), (123, 146), (103, 194))]
ORANGE_TERRACOTTA_HSV = [((11, 12), (192, 198), (158, 167))]
WHITE_TERRACOTTA_HSV = [((9, 12), (57, 61), (205, 212))]
HAY_HSV = [((23, 26), (188, 203), (138, 203)), ((7, 9), (185, 200), (130, 160))]
FLAME_PARTICLE_RGB = [(255, 216, 0), (255, 106, 0), (255, 245, 198)]  # torch flame / lava ember particle colours
TORCH_STICK_RGB = [(159, 127, 80), (109, 87, 54), (85, 69, 46)]
DRIP_RGB = (255, 73, 21)


def stamp(tick: int = 1) -> Stamp:
    return Stamp(tick=tick, wall=tick / 20.0)


def sources(facts: FactBase, book: ColourBook, gui_scale: int | None, **hints) -> DetectorSources:
    shared = SharedPerception(facts, book=book, hints=StaticHints(ViewHints(gui_scale=gui_scale, **hints)))
    return DetectorSources(shared, DetectionSource(shared), HazardSource(shared), EyeTrackSource(shared))


def frame(img: np.ndarray, gui_scale: int | None, facing: Facing = Facing(0.0, 30.0), **meta) -> Frame:
    m = {META_FOV: 70.0, META_FACING: facing, META_POSITION: FEET, **meta}
    return syn.make_frame(img, meta=m, gui_scale=gui_scale)


def lava_kinds(reading) -> list:
    return [o for o in (reading.value or ()) if o.kind in (HazardKind.LAVA, HazardKind.FIRE, HazardKind.MAGMA)]


def ground(x0: float, x1: float, z0: float, z1: float, y: float = 64.0) -> list[Vec3]:
    return [Vec3(x0, y, z0), Vec3(x1, y, z0), Vec3(x1, y, z1), Vec3(x0, y, z1)]


def lava_tex(seed: int = 3) -> np.ndarray:
    return syn.procedural_texture(LAVA_HSV, weights=(0.8, 0.2), seed=seed)


def fire_tex(seed: int = 5) -> np.ndarray:
    """A flame sprite: deep-orange tongues with white-hot cores, transparent between them."""
    t = syn.procedural_texture(FIRE_HSV, weights=(0.6, 0.27, 0.13), seed=seed)
    rng = np.random.default_rng(seed)
    for x in range(16):
        top = int(rng.integers(0, 9))
        t[:top, x, 3] = 0  # ragged flame tops
    return t


def torch_scene(img: np.ndarray, x: int, y: int, texel: int) -> None:
    """A wall torch: a 2-texel flame head (flame-particle colours) on a brown stick, plus a flame particle."""
    for i in range(2):
        for j in range(2):
            c = FLAME_PARTICLE_RGB[(i + 2 * j) % 3] if (i, j) != (1, 1) else (255, 255, 255)
            img[y + j * texel : y + (j + 1) * texel, x + i * texel : x + (i + 1) * texel] = (c[2], c[1], c[0])
    for k in range(8):
        c = TORCH_STICK_RGB[k % 3]
        img[y + (2 + k) * texel : y + (3 + k) * texel, x : x + 2 * texel] = (c[2], c[1], c[0])
    px, py = x + texel // 2, y - 2 * texel  # the flame particle above the head
    for i, c in enumerate(FLAME_PARTICLE_RGB):
        img[py + (i // 2) * texel // 2 : py + (i // 2 + 1) * texel // 2, px + (i % 2) * texel // 2 : px + (i % 2 + 1) * texel // 2] = (c[2], c[1], c[0])


# --- GUI geometry ---------------------------------------------------------------------------------------


def test_auto_gui_scale_and_hud_geometry() -> None:
    assert auto_gui_scale(2992, 1800) == 7  # the live Retina frames at "Auto"
    assert auto_gui_scale(1280, 720) == 3 and auto_gui_scale(854, 480) == 2
    (x, y, w, h), = hud_rects(2992, 1800, 5)
    # hotbar 182 + two off-hand slots of 29 (+ margins), from 52 GUI px above the bottom
    assert w == (2 * (91 + 29 + 1)) * 5 and y + h == 1800 and y == (360 - 53) * 5
    assert x + w / 2 == pytest.approx(2992 / 2, abs=5)


@pytest.mark.parametrize("gs,size", [(2, (720, 1280)), (5, (1800, 2992))])
def test_overlay_text_lines_are_found(gs: int, size: tuple[int, int]) -> None:
    img = syn.noise_background(*size, seed=1)
    boxes = syn.draw_f3_columns(img, gs, seed=gs)
    g = gui_exclusion(img, gs)
    keep = g.keep(size)
    assert keep is not None
    for x, y, w, h in boxes:  # every F3 background box (where the scene shows through) is excluded
        assert (keep[y + 1 : y + h - 1, x + 1 : x + w - 1] == 0).mean() > 0.97
    assert len(g.text) >= 10 and not g.toasts and not g.panels


def test_crosshair_and_hitbox_lines_are_not_overlay_text(cam70: CameraModel) -> None:
    img = syn.noise_background(720, 1280, seed=3)
    syn.draw_entity_hitbox(img, cam70, EYE, Facing(0.0, 0.0), Vec3(0.5, 64.2, 20.0), 0.6, 2.9, eye_height=2.55, look_yaw=180.0)
    syn.draw_crosshair(img)
    assert gui_exclusion(img, 2).text == ()


# --- HUD -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("gs,size", [(2, (720, 1280)), (5, (1800, 2992))])
async def test_hud_hunger_and_hearts_are_not_hazards(gs: int, size: tuple[int, int], facts: FactBase) -> None:
    img = syn.noise_background(*size, seed=2)
    syn.draw_hud(img, gs, food_rgb=((212, 85, 15), (205, 70, 10), (220, 100, 22)))  # lava-coloured drumsticks
    assert LavaFireDetector(ColourBook.defaults()).regions(img), "the HUD stand-in must be a real confuser"
    srcs = sources(facts, ColourBook.defaults(), gs)  # no exclusion rects in the frame meta
    r = await srcs.hazards.read(frame(img, gs), stamp())
    assert r.status is not ReadingStatus.UNAVAILABLE and lava_kinds(r) == []
    d = await srcs.detections.read(frame(img, gs), stamp())
    assert d.value == () and srcs.detections.hitboxes_on is False


async def test_hud_mask_without_a_gui_scale_uses_the_auto_rule(facts: FactBase) -> None:
    img = syn.noise_background(900, 1496, seed=2)
    gs = auto_gui_scale(1496, 900)
    syn.draw_hud(img, gs, food_rgb=((212, 85, 15), (205, 70, 10)))
    r = await sources(facts, ColourBook.defaults(), None).hazards.read(frame(img, None), stamp())
    assert lava_kinds(r) == []


async def test_lava_continuing_under_the_hud_reads_distance_zero(facts: FactBase, cam70: CameraModel) -> None:
    img = syn.noise_background(720, 1280, seed=2)
    facing = Facing(0.0, 40.0)
    syn.draw_texture_rect(img, (450, 560, 380, 160), lava_tex(), tiles=(6, 3))  # lava ahead, running under the hotbar
    syn.draw_hud(img, 2)
    r = await sources(facts, ColourBook.defaults(), 2).hazards.read(frame(img, 2, facing), stamp())
    lava = [o for o in r.value if o.kind is HazardKind.LAVA]
    assert lava and min(o.distance_est for o in lava if o.distance_est is not None) == 0.0


# --- F3 / chat / subtitles ------------------------------------------------------------------------------


@pytest.mark.parametrize("gs,size", [(2, (720, 1280)), (5, (1800, 2992))])
async def test_scene_through_f3_boxes_is_not_lava(gs: int, size: tuple[int, int], facts: FactBase) -> None:
    h, w = size
    base = syn.noise_background(h, w, seed=4)
    patch = (3 * gs, 3 * gs, 40 * gs, 17 * 9 * gs)  # inside the F3 left column (every line is wider than 40 GUI px)
    syn.draw_texture_rect(base, patch, lava_tex(), tiles=(3, 12))
    srcs = sources(facts, ColourBook.defaults(), gs)
    plain = await srcs.hazards.read(frame(base.copy(), gs), stamp(1))
    assert any(o.kind is HazardKind.LAVA for o in plain.value), "control: the patch is lava without the F3 boxes"
    img = base.copy()
    syn.draw_f3_columns(img, gs, seed=gs)
    r = await sources(facts, ColourBook.defaults(), gs).hazards.read(frame(img, gs), stamp(2))
    assert lava_kinds(r) == []


@pytest.mark.parametrize("gs,size", [(2, (720, 1280)), (3, (1080, 1920)), (5, (1800, 2992))])
async def test_overlay_text_is_not_hitboxes_or_dragon_parts(gs: int, size: tuple[int, int], facts: FactBase) -> None:
    img = syn.noise_background(*size, seed=5)
    syn.draw_f3_columns(img, gs, seed=gs)
    sw, sh = -(-size[1] // gs), -(-size[0] // gs)
    for i in range(4):  # chat: white text with its drop shadow on the 50 % black box
        syn.draw_text_line(img, 2, sh - 48 - 9 * i, 40, gs, colour=syn.TEXT_WHITE, shadow=True, background=((0, 0, 0), 0.5), seed=40 + i)
    syn.draw_text_line(img, sw - 90, sh - 35, 18, gs, colour=syn.TEXT_WHITE, background=((0, 0, 0), 0.8), seed=60)  # subtitle
    for i, col in enumerate(((85, 255, 85), (255, 85, 85), (255, 255, 85))):  # F3 "true" / "false" / yellow values
        syn.draw_text_line(img, sw - 60, 120 + 9 * i, 8, gs, colour=col, seed=70 + i)
    # the colour and stroke rules alone reject the glyphs, before any GUI mask
    scan = HitboxExtractor().extract(img, gui_scale=gs)
    assert scan.boxes == () and scan.dragon_parts == () and not scan.pattern_found
    srcs = sources(facts, ColourBook.defaults(), gs, fov_deg=70.0, dimension=Dimension.END)
    r = await srcs.detections.read(frame(img, gs), stamp())
    assert r.value == ()
    assert srcs.detections.hitboxes_on is False and "hitboxes not seen" in (r.detail or "")


async def test_chat_over_lava_coloured_scene_is_not_lava(facts: FactBase) -> None:
    gs = 2
    img = syn.noise_background(720, 1280, seed=6)
    sh = 360
    # an orange-lit scene behind the chat box: only visible darkened through the 50 % black background
    syn.draw_texture_rect(img, (0, (sh - 48 - 9 * 5) * gs, 300 * gs, 9 * 6 * gs), lava_tex(), tiles=(20, 3))
    for i in range(6):
        syn.draw_text_line(img, 2, sh - 48 - 9 * i, 50, gs, colour=syn.TEXT_WHITE, shadow=True, background=((0, 0, 0), 0.5), seed=80 + i)
    r = await sources(facts, ColourBook.defaults(), gs).hazards.read(frame(img, gs), stamp())
    assert lava_kinds(r) == []


# --- toasts and containers ------------------------------------------------------------------------------


async def test_toast_icon_is_not_lava(facts: FactBase) -> None:
    gs = 5
    img = syn.noise_background(1800, 2992, seed=7)
    syn.draw_toast(img, gs, icon_rgba=lava_tex())
    g = gui_exclusion(img, gs)
    assert len(g.toasts) == 1
    r = await sources(facts, ColourBook.defaults(), gs).hazards.read(frame(img, gs), stamp())
    assert lava_kinds(r) == []


async def test_container_panel_hides_the_scene(facts: FactBase) -> None:
    gs = 3
    img = syn.noise_background(1080, 1920, seed=8)
    syn.draw_container_panel(img, gs, icon_rgba=lava_tex())
    srcs = sources(facts, ColourBook.defaults(), gs)  # scene_visible unknown: the panel decides
    r = await srcs.hazards.read(frame(img, gs), stamp())
    assert r.status is ReadingStatus.UNKNOWN and "GUI screen" in (r.detail or "")


# --- scene confusers (procedural, recorded texture statistics) -----------------------------------------


@pytest.mark.parametrize("texel", [3, 6, 12, 24])
def test_torches_are_not_fire_lava_or_particles(texel: int) -> None:
    img = syn.noise_background(720, 1280, seed=9)
    for k, x in enumerate((150, 450, 750, 1050)):
        torch_scene(img, x, 200 + 40 * k, texel)
    book = ColourBook.defaults()
    assert LavaFireDetector(book).regions(img) == []
    assert LavaParticleDetector(book).specks(img) == []


@pytest.mark.parametrize(
    "hsv",
    [OAK_PLANKS_HSV, ORANGE_TERRACOTTA_HSV, WHITE_TERRACOTTA_HSV, HAY_HSV],
    ids=["oak_planks", "orange_terracotta", "white_terracotta", "hay_bale"],
)
@pytest.mark.parametrize("shade", [1.0, 0.8, 0.6])
def test_village_blocks_are_not_hazards(hsv, shade: float, cam70: CameraModel) -> None:
    tex = syn.procedural_texture(hsv, seed=11)
    book = ColourBook.defaults()
    for d in (2.5, 6.0, 15.0):
        img = syn.noise_background(720, 1280, seed=12)
        assert syn.fill_world_quad_texture(img, cam70, EYE, Facing(0.0, 25.0), ground(-3, 3, d, d + 6), tex, tiles=(6, 6), shade=shade)
        assert LavaFireDetector(book).regions(img) == [], d
        assert LavaParticleDetector(book).specks(img) == [], d


def test_flowers_with_orange_centres_are_not_particles() -> None:
    img = syn.noise_background(720, 1280, seed=13)
    for x in range(100, 1200, 120):
        img[300:312, x : x + 12] = (40, 210, 240)  # yellow petals (BGR)
        img[304:308, x + 4 : x + 8] = (21, 73, 255)  # an orange centre
    assert LavaParticleDetector(ColourBook.defaults()).specks(img) == []


# --- true positives (procedural) -----------------------------------------------------------------------------


@pytest.mark.parametrize("dist", [2.5, 6.0, 15.0])
@pytest.mark.parametrize("shade", [1.0, 0.8, 0.6])
async def test_lava_is_still_found_with_the_gui_drawn(dist: float, shade: float, facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 25.0)
    img = syn.noise_background(720, 1280, seed=2)
    assert syn.fill_world_quad_texture(img, cam70, EYE, facing, ground(-2.5, 3.5, dist, dist + 6), lava_tex(), tiles=(6, 6), shade=shade)
    syn.draw_f3_columns(img, 2, left_lines=8, right_lines=4)
    syn.draw_hud(img, 2)
    r = await sources(facts, ColourBook.defaults(), 2, sneaking=False).hazards.read(frame(img, 2, facing), stamp())
    lava = [o for o in r.value if o.kind is HazardKind.LAVA]
    assert lava, r
    assert all(o.distance_est is None or o.distance_est <= dist - 0.5 + 0.3 for o in lava)  # lower bounds


@pytest.mark.parametrize("size", [24, 60, 150])
def test_fire_sprites_are_fire(size: int) -> None:
    img = syn.noise_background(720, 1280, seed=4)
    for k in range(3):
        syn.draw_texture_rect(img, (500 + k * size, 300, size, size), fire_tex(seed=5 + k))
    regions = LavaFireDetector(ColourBook.defaults()).regions(img)
    assert regions and all(r.kind is HazardKind.FIRE for r in regions)


def test_fire_without_its_white_core_is_not_fire() -> None:
    """Saturated orange-yellow blocks (pumpkins, honeycomb) have no white-hot flame core."""
    img = syn.noise_background(720, 1280, seed=4)
    tex = syn.procedural_texture(FIRE_HSV[:2], seed=5)
    syn.draw_texture_rect(img, (500, 300, 120, 120), tex, tiles=(2, 2))
    assert [r for r in LavaFireDetector(ColourBook.defaults()).regions(img) if r.kind is HazardKind.FIRE] == []


def test_drip_particles_are_found_but_flame_particles_are_not() -> None:
    img = syn.noise_background(720, 1280, seed=21)
    rng = np.random.default_rng(4)
    drips = [(int(x), int(y)) for x, y in zip(rng.integers(100, 1180, 6), rng.integers(80, 640, 6))]
    for x, y in drips:
        img[y : y + 4, x : x + 3] = (DRIP_RGB[2], DRIP_RGB[1], DRIP_RGB[0])
    det = LavaParticleDetector(ColourBook.defaults())
    assert len(det.specks(img)) == len(drips)
    img2 = syn.noise_background(720, 1280, seed=21)
    for x, y in drips:  # flame (= lava ember) particles: yellow / orange / pale texels together
        for i, c in enumerate(FLAME_PARTICLE_RGB):
            img2[y + 2 * (i // 2) : y + 2 * (i // 2) + 2, x + 2 * (i % 2) : x + 2 * (i % 2) + 2] = (c[2], c[1], c[0])
    assert det.specks(img2) == []


# --- hitboxes at the live resolution -----------------------------------------------------------------------


async def test_one_pixel_hitboxes_on_a_retina_frame_with_f3(facts: FactBase) -> None:
    """macOS draws F3+B lines 1 px wide; the F3 columns are on screen at GUI scale 5."""
    cam = CameraModel(2992, 1800, 70.0)
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(1800, 2992, seed=14)
    syn.draw_f3_columns(img, 5, seed=1)
    syn.draw_entity_hitbox(img, cam, EYE, facing, Vec3(2.0, 64.0, 18.0), 0.6, 2.9, eye_height=2.55, look_yaw=150.0, thickness=1)
    syn.draw_entity_hitbox(img, cam, EYE, facing, Vec3(-4.0, 64.0, 30.0), 2.0, 2.0, look_yaw=90.0, thickness=1)  # non-living
    srcs = sources(facts, ColourBook({}), 5, fov_deg=70.0, dimension=Dimension.END)
    r = await srcs.detections.read(frame(img, 5, facing), stamp())
    classes = sorted(d.cls for d in r.value if d.cls.startswith("entity.minecraft."))
    assert classes == ["entity.minecraft.end_crystal", "entity.minecraft.enderman"], [(d.cls, d.tags) for d in r.value]
    assert srcs.detections.hitboxes_on is True


async def test_box_behind_an_f3_box_is_truncated_not_named(facts: FactBase) -> None:
    cam = CameraModel(2992, 1800, 70.0)
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(1800, 2992, seed=15)
    syn.draw_entity_hitbox(img, cam, EYE, facing, Vec3(8.25, 64.0, 8.0), 0.6, 2.9, eye_height=2.55, thickness=1)  # left, under the F3 column
    syn.draw_entity_hitbox(img, cam, EYE, facing, Vec3(-3.0, 64.0, 25.0), 0.6, 2.9, eye_height=2.55, thickness=1)  # in the clear
    syn.draw_f3_columns(img, 5, left_lines=18, seed=2)  # drawn on top: the first box's head and eye line are hidden
    srcs = sources(facts, ColourBook({}), 5, fov_deg=70.0, dimension=Dimension.END)
    r = await srcs.detections.read(frame(img, 5, facing), stamp())
    ents = [d for d in r.value if d.cls.startswith(("entity.minecraft.", "hitbox.entity"))]
    assert any(d.cls == "entity.minecraft.enderman" for d in ents)
    cut = [d for d in ents if "truncated" in d.tags]
    assert cut and all(d.cls == "hitbox.entity" and d.distance_est is None for d in cut)


async def test_cut_box_alone_needs_the_body_hint(facts: FactBase, cam70: CameraModel) -> None:
    """A box cut by the frame top hides its red eye line; alone it is not proof that F3+B is on."""
    facing = Facing(0.0, -2.0)
    img = syn.noise_background(720, 1280, seed=16)
    syn.draw_entity_hitbox(img, cam70, EYE, facing, Vec3(0.5, 66.0, 4.0), 0.6, 2.9, eye_height=2.55, look_line=False)
    unknown = sources(facts, ColourBook({}), 2, fov_deg=70.0, dimension=Dimension.END)
    r = await unknown.detections.read(frame(img, 2, facing), stamp())
    assert r.value == () and unknown.detections.hitboxes_on is False
    on = sources(facts, ColourBook({}), 2, fov_deg=70.0, dimension=Dimension.END)
    r2 = await on.detections.read(frame(img, 2, facing, **{META_HITBOXES: True}), stamp())
    ents = [d for d in r2.value if d.cls == "hitbox.entity"]
    assert ents and all("truncated" in d.tags for d in ents)


def test_signature_defaults_match_the_recorded_texture_statistics() -> None:
    lava = HazardSignature.default(LAVA)
    assert lava.median_h == (8.0, 12.5) and lava.median_s_min == 222.0 and lava.surface_stats
    assert HazardSignature.default(FIRE).white_min > 0
    magma = HazardSignature.default(MAGMA)
    assert magma.base is not None and magma.base.h[0] > magma.base.h[1]  # the dark-red base wraps through hue 0
    with pytest.raises(ValueError):
        HazardSignature.default("water")


def test_auto_gui_mask_can_be_switched_off(facts: FactBase) -> None:
    shared = SharedPerception(facts, book=ColourBook.defaults(), hints=StaticHints(ViewHints(gui_scale=2)), config=DetectorSourceConfig(auto_gui_mask=False))
    ctx = shared.context(frame(syn.noise_background(720, 1280, seed=1), 2))
    assert ctx.gui is None and ctx.keep is None


# --- the same scenes from the user's jar (skipped without RSG__PATHS__CLIENT_JAR_PATH) ----------------------


@pytest.fixture(scope="module")
def jar():
    path = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not path or not os.path.isfile(path):
        pytest.skip("needs RSG__PATHS__CLIENT_JAR_PATH (the user's 1.16.1 client jar)")
    from rsg.core.assets import JarAssetSource

    return JarAssetSource(path)


@pytest.fixture(scope="module")
def jar_book(jar) -> ColourBook:
    from rsg.perception.detector.sources import build_colour_book

    return build_colour_book(assets=jar)


@pytest.mark.parametrize("name", ["lava_still", "lava_flow"])
@pytest.mark.parametrize("dist", [2.5, 8.0, 20.0])
@pytest.mark.parametrize("shade", [1.0, 0.8, 0.6])
def test_jar_lava_is_lava(name: str, dist: float, shade: float, jar, jar_book: ColourBook, cam70: CameraModel) -> None:
    tex = jar.item_texture(name)
    det = LavaFireDetector(jar_book)
    for k in (0, 7, 13):
        img = syn.noise_background(720, 1280, seed=2)
        assert syn.fill_world_quad_texture(img, cam70, EYE, Facing(0.0, 20.0), ground(-2, 2, dist, dist + 4), syn.texture_frame(tex, k), tiles=(4, 4), shade=shade)
        kinds = {r.kind for r in det.regions(img)}
        assert kinds == {HazardKind.LAVA}, (k, kinds)


@pytest.mark.parametrize("size", [24, 96, 200])
def test_jar_fire_is_fire(size: int, jar, jar_book: ColourBook) -> None:
    tex = jar.item_texture("fire_0")
    for k in range(0, 32, 5):
        img = syn.noise_background(720, 1280, seed=4)
        syn.draw_texture_rect(img, (600, 300, size, size), syn.texture_frame(tex, k))
        syn.draw_texture_rect(img, (600 + size, 300, size, size), syn.texture_frame(tex, k + 3))
        regions = LavaFireDetector(jar_book).regions(img)
        assert regions and all(r.kind is HazardKind.FIRE for r in regions), k


@pytest.mark.parametrize("shade", [1.0, 0.8, 0.6])
def test_jar_magma_is_magma_and_netherrack_is_nothing(shade: float, jar, jar_book: ColourBook, cam70: CameraModel) -> None:
    det = LavaFireDetector(jar_book)
    img = syn.noise_background(720, 1280, seed=2)
    syn.fill_world_quad_texture(img, cam70, EYE, Facing(0.0, 20.0), ground(-2, 2, 4, 8), syn.texture_frame(jar.item_texture("magma"), 1), tiles=(4, 4), shade=shade)
    assert {r.kind for r in det.regions(img)} == {HazardKind.MAGMA}
    img2 = syn.noise_background(720, 1280, seed=2)
    syn.fill_world_quad_texture(img2, cam70, EYE, Facing(0.0, 20.0), ground(-6, 6, 3, 15), jar.item_texture("netherrack"), tiles=(12, 12), shade=shade)
    assert det.regions(img2) == []
    # lava in a netherrack floor stays lava
    syn.fill_world_quad_texture(img2, cam70, EYE, Facing(0.0, 20.0), ground(-1, 2, 6, 9, y=64.01), syn.texture_frame(jar.item_texture("lava_still"), 3), tiles=(3, 3), shade=shade)
    assert {r.kind for r in det.regions(img2)} == {HazardKind.LAVA}


@pytest.mark.parametrize(
    "name",
    [
        "torch", "oak_planks", "oak_door_bottom", "oak_door_top", "white_terracotta", "orange_terracotta", "terracotta",
        "acacia_planks", "hay_block_side", "hay_block_top", "pumpkin_side", "red_sandstone", "red_sand", "shroomlight",
        "glowstone", "orange_wool", "orange_concrete", "honeycomb_block", "jack_o_lantern", "bricks", "granite", "netherrack",
        "crimson_nylium", "nether_wart_block", "sunflower_front", "gold_block", "dirt", "sand", "sandstone",
    ],
)
def test_jar_confuser_blocks_are_not_hazards(name: str, jar, jar_book: ColourBook, cam70: CameraModel) -> None:
    tex = jar.item_texture(name)
    if tex is None:
        pytest.skip(f"{name} not in this jar")
    det, part = LavaFireDetector(jar_book), LavaParticleDetector(jar_book)
    for d in (3.0, 8.0, 20.0):
        for shade in (1.0, 0.8, 0.6):
            img = syn.noise_background(720, 1280, seed=2)
            syn.fill_world_quad_texture(img, cam70, EYE, Facing(0.0, 20.0), ground(-2, 2, d, d + 4), syn.texture_frame(tex, 0), tiles=(4, 4), shade=shade)
            assert det.regions(img) == [], (d, shade)
            assert part.specks(img) == [], (d, shade)


def test_jar_torch_sprites_are_not_hazards(jar, jar_book: ColourBook) -> None:
    tex = jar.item_texture("torch")
    img = syn.noise_background(720, 1280, seed=4)
    for k, size in enumerate((16, 32, 64, 128)):
        syn.draw_texture_rect(img, (100 + 280 * k, 200, size, size), tex)
    assert LavaFireDetector(jar_book).regions(img) == []
    assert LavaParticleDetector(jar_book).specks(img) == []


@pytest.mark.parametrize("name", ["netherrack", "crimson_nylium", "nether_wart_block"])
def test_jar_nether_terrain_is_no_structure(name: str, jar, jar_book: ColourBook) -> None:
    """Live 2026-11-16 (i2): the jar's k-means palettes put structure.fortress, biome.warped_forest and
    biome.basalt_deltas on every Nether frame at the 0.85 cap. Shaded Nether terrain fills the view: no structure cue."""
    from rsg.perception.vision.structures import ColourMassBearing

    tex = jar.item_texture(name)
    img = syn.noise_background(720, 1280, seed=5, base=(20, 12, 12))
    for k, shade in enumerate((1.0, 0.8, 0.6, 0.4, 0.25)):
        syn.draw_texture_rect(img, (k * 256, 0, 256, 720), tex, shade=shade, tiles=(4, 11))
    assert ColourMassBearing(jar_book).detect(img, None, None) == []


def test_jar_warped_forest_still_seen(jar, jar_book: ColourBook) -> None:
    from rsg.perception.vision.structures import ColourMassBearing

    img = syn.noise_background(720, 1280, seed=6, base=(20, 12, 12))
    syn.draw_texture_rect(img, (400, 200, 256, 256), jar.item_texture("warped_wart_block"), shade=0.8, tiles=(4, 4))
    assert [d.cls for d in ColourMassBearing(jar_book).detect(img, None, None)] == ["biome.warped_forest"]
