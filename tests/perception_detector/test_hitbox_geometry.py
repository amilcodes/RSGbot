"""Hitbox robustness: crosshair strokes, truncation, perspective classification, gaze regions,
breath clouds around the player and the dragon head check (review fixes)."""

import math

import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.observation import Detection, Frame
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Facing, Vec3
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.perception.detector.entity_sizes import EntitySizeTable
from rsg.perception.detector.sources import DetectionSource, SharedPerception
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.frame_ops import CrosshairGeometry, exclusion_mask
from rsg.perception.vision.hints import (
    META_DEBUG_SCREEN,
    META_DIMENSION,
    META_EXCLUDE,
    META_FACING,
    META_FOV,
    META_HITBOXES,
    StaticHints,
    ViewHints,
)
from rsg.perception.vision.hitboxes import (
    GAZE_CLS,
    HitboxCandidate,
    HitboxClassifier,
    HitboxConfig,
    HitboxExtractor,
    hitbox_detections,
    perspective_fit,
)

EYE = Vec3(0.0, 65.62, 0.0)
END_CANDS = [HitboxCandidate("enderman", True), HitboxCandidate("end_crystal", False), HitboxCandidate("player", True)]
ENTITY_FAMILY = ("entity.minecraft.", "hitbox.entity")


def _detect(img, cam, facing, facts, cands, keep=None, crosshair=None, hitboxes_on=True, **kw):
    # these scenes test geometry with F3+B known to be on (the body toggled it)
    scan = HitboxExtractor().extract(img, keep, crosshair=crosshair, hitboxes_on=hitboxes_on)
    return scan, hitbox_detections(scan, HitboxClassifier(EntitySizeTable(facts)), cands, cam, facing, **kw)


def _enderman(img, cam, facing, feet: Vec3) -> AABB:
    return syn.draw_entity_hitbox(img, cam, EYE, facing, feet, 0.6, 2.9, eye_height=2.55, look_yaw=180.0)


def _source(facts: FactBase) -> DetectionSource:
    return DetectionSource(SharedPerception(facts, book=ColourBook({}), hints=StaticHints(ViewHints(gui_scale=2))))


def _frame(img: np.ndarray, facing: Facing, frame_id: int = 1, **meta) -> Frame:
    m = {META_FOV: 70.0, META_FACING: facing, META_DIMENSION: Dimension.END, META_HITBOXES: True, **meta}
    return syn.make_frame(img, frame_id, meta=m)


def _entities(dets) -> list[Detection]:
    return [d for d in dets if d.cls.startswith(ENTITY_FAMILY)]


# --- crosshair ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("dist", [12.0, 20.0, 30.0, 45.0])
@pytest.mark.parametrize("debug_screen", [False, True])
async def test_enderman_on_the_crosshair_is_one_named_detection(dist: float, debug_screen: bool, facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=3)
    feet = Vec3(EYE.x, EYE.y - 1.45, dist)  # box centre exactly on the crosshair
    _enderman(img, cam70, facing, feet)
    if debug_screen:
        # the gizmo replaces the crosshair only while the F3 text is up (an "open" overlay with no
        # text in the frame is unmeasured: both F3 bands would be excluded, gui_mask.f3_column_rects)
        syn.draw_f3_columns(img, 2, right_lines=0)
        syn.draw_axis_gizmo(img)
    else:
        syn.draw_crosshair(img)
    r = await _source(facts).read(_frame(img, facing, **{META_DEBUG_SCREEN: debug_screen}), Stamp(tick=1, wall=0.0))
    ents = _entities(r.value)
    assert len(ents) == 1, [(d.cls, d.bbox_px, d.tags) for d in r.value]
    d = ents[0]
    assert not any(x.cls.startswith("hitbox.dragon") for x in r.value)
    if debug_screen and d.cls == "hitbox.entity":
        # the gizmo can hide the red eye line near the centre: reported as cut, never as another entity
        assert "truncated" in d.tags and d.distance_est is None and dist >= 30.0
        return
    assert d.cls == "entity.minecraft.enderman", (d.cls, d.tags)
    assert d.distance_est == pytest.approx(dist, rel=0.12)


async def test_the_crosshair_alone_is_not_a_box(facts: FactBase) -> None:
    for seed, base in ((4, (20, 20, 24)), (5, (55, 55, 62))):
        img = syn.noise_background(720, 1280, seed=seed, base=base)
        syn.draw_crosshair(img)
        r = await _source(facts).read(_frame(img, Facing(0.0, 0.0)), Stamp(tick=1, wall=0.0))
        assert r.value == ()


def test_crosshair_geometry_is_thin() -> None:
    xh = CrosshairGeometry.for_frame(1280, 720, 2)
    arms = xh.arms((720, 1280))
    assert arms[360, 640] and arms[360, 640 + xh.half_len] and not arms[360 + xh.half_len, 640 + xh.half_len]
    assert arms.sum() < 4 * (2 * xh.half_len + 1) * (2 * xh.half_width + 1)  # two thin bars, not a square
    assert not CrosshairGeometry.for_frame(1280, 720, 2, gizmo=False).disc((720, 1280)).any()


# --- truncation ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "facing,feet,expect",
    [
        (Facing(0.0, -25.0), Vec3(0.0, 64.0, 4.0), "bottom"),  # looking up at a near enderman: feet below the frame
        (Facing(0.0, -30.0), Vec3(0.3, 64.0, 5.0), "bottom"),
        (Facing(0.0, 50.0), Vec3(0.0, 64.0, 3.0), "top"),  # looking down: head above the frame
        (Facing(0.0, 50.0), Vec3(-0.4, 64.0, 4.0), "top"),
        (Facing(0.0, 0.0), Vec3(-9.9, 64.0, 8.0), "right"),  # half out of the right side (west is right facing south)
        (Facing(0.0, 0.0), Vec3(9.9, 64.0, 8.0), "left"),
    ],
)
def test_cut_boxes_are_never_named_and_have_no_distance(facing: Facing, feet: Vec3, expect: str, facts: FactBase, cam70: CameraModel) -> None:
    img = syn.noise_background(720, 1280, seed=7)
    _enderman(img, cam70, facing, feet)
    scan, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert scan.boxes and all(b.truncated for b in scan.boxes)
    assert any(expect in b.cut for b in scan.boxes)
    assert hd.entities
    for d in hd.entities:
        assert d.cls == "hitbox.entity" and "truncated" in d.tags and d.distance_est is None
        assert d.yaw_offset_deg is not None  # the bearing is still known


def test_box_cut_by_an_overlay_rect_is_truncated(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=8)
    _enderman(img, cam70, facing, Vec3(-2.0, 64.0, 10.0))
    proj = cam70.project_aabb(EYE, facing, AABB.entity(Vec3(-2.0, 64.0, 10.0), 0.6, 2.9))
    assert proj is not None
    (x0, y0, x1, y1), _ = proj
    keep = exclusion_mask((720, 1280), [(int(x0) - 30, int(y0) - 30, int(x1 - x0) + 60, int((y1 - y0) / 2) + 30)])
    scan, hd = _detect(img, cam70, facing, facts, END_CANDS, keep=keep)
    assert scan.boxes and all("top" in b.cut for b in scan.boxes)
    assert all(d.cls == "hitbox.entity" and d.distance_est is None and "truncated" in d.tags for d in hd.entities)
    # uncut, the same entity is named
    _, hd2 = _detect(img, cam70, facing, facts, END_CANDS)
    assert [d.cls for d in hd2.entities] == ["entity.minecraft.enderman"]


# --- perspective classification -----------------------------------------------------------------------------


@pytest.mark.parametrize("pitch", [20.0, 33.0, 45.0, 60.0, -20.0, -36.0])
@pytest.mark.parametrize("dist", [6.0, 8.0, 10.0, 15.0])
def test_enderman_named_at_steep_views(pitch: float, dist: float, facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, pitch)
    centre_y = EYE.y - dist * math.tan(math.radians(pitch))  # box centre near the crosshair row
    feet = Vec3(-1.2, centre_y - 1.45, dist)
    img = syn.noise_background(720, 1280, seed=9)
    _enderman(img, cam70, facing, feet)
    _, hd = _detect(img, cam70, facing, facts, [HitboxCandidate("enderman", True)])
    assert [d.cls for d in hd.entities] == ["entity.minecraft.enderman"], [(d.cls, d.tags) for d in hd.entities]
    assert hd.entities[0].distance_est == pytest.approx(math.hypot(feet.x, feet.z), rel=0.12)
    # among all End candidates it is never named as something else
    _, hd_all = _detect(img, cam70, facing, facts, END_CANDS)
    assert all(d.cls in ("entity.minecraft.enderman", "hitbox.entity") for d in hd_all.entities)


def test_perspective_fit_matches_projection(cam70: CameraModel) -> None:
    facing = Facing(30.0, 40.0)
    feet = Vec3(-3.0, 58.0, 7.0)
    box = AABB.entity(feet, 0.6, 2.9)
    proj = cam70.project_aabb(EYE, facing, box)
    assert proj is not None
    (x0, y0, x1, y1), trunc = proj
    assert not trunc
    fit = perspective_fit(cam70, (x0 + x1) / 2, (y0 + y1) / 2, y1 - y0, facing, 0.6, 2.9, 2.55)
    assert fit is not None
    assert fit.aspect_lo == pytest.approx((y1 - y0) / (x1 - x0), rel=0.05)
    assert fit.distance == pytest.approx(math.hypot(feet.x - EYE.x, feet.z - EYE.z), rel=0.05)
    assert fit.eye_ratio is not None and 0.5 < fit.eye_ratio < 1.0
    unknown_yaw = perspective_fit(cam70, (x0 + x1) / 2, (y0 + y1) / 2, y1 - y0, None, 0.6, 2.9)
    assert unknown_yaw is not None and unknown_yaw.aspect_lo < unknown_yaw.aspect_hi
    assert perspective_fit(cam70, 640, 360, 0.5, facing, 0.6, 2.9) is None


# --- gaze regions -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("dist", [10.0, 40.0])
def test_gaze_cone_follows_the_stare_rule(dist: float, facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    feet = Vec3(1.5, 64.0, dist)
    img = syn.noise_background(720, 1280, seed=10)
    _enderman(img, cam70, facing, feet)
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    (ender,) = [d for d in hd.entities if d.cls == "entity.minecraft.enderman"]
    (cone,) = [d for d in hd.gaze if d.cls == GAZE_CLS]
    (head,) = [d for d in hd.heads if d.cls == "hitbox.head.enderman"]
    eye_pt = Vec3(feet.x, feet.y + 2.55, feet.z)
    p = cam70.project_point(EYE, facing, eye_pt)
    assert p is not None and cone.center_px is not None
    assert abs(cone.center_px[0] - p[0]) < 3 and abs(cone.center_px[1] - p[1]) < 4
    d3 = math.dist((EYE.x, EYE.y, EYE.z), (eye_pt.x, eye_pt.y, eye_pt.z))
    theta = math.acos(1 - 0.025 / d3)
    r_px = cam70.focal_px * math.tan(theta)
    assert cone.bbox_px is not None and head.bbox_px is not None and ender.bbox_px is not None
    half = (cone.bbox_px[2] - cone.bbox_px[0]) / 2
    assert half == pytest.approx(r_px + 2, rel=0.15, abs=3)
    if dist == 40.0:
        # at range the cone is far larger than the head box and covers the torso
        assert cone.bbox_px[3] > head.bbox_px[3] + 5 and cone.bbox_px[0] < ender.bbox_px[0] and cone.bbox_px[2] > ender.bbox_px[2]
    assert "gaze_cone" in cone.tags and "gaze_cone_unknown_distance" not in cone.tags


def test_gaze_region_without_the_tolerance_fact_is_conservative(facts_factory, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=10)
    _enderman(img, cam70, facing, Vec3(1.5, 64.0, 20.0))
    _, hd = _detect(img, cam70, facing, facts_factory(with_stare=False), END_CANDS)
    (ender,) = hd.entities
    (cone,) = hd.gaze
    assert "gaze_cone_unknown_tolerance" in cone.tags
    assert cone.bbox_px is not None and ender.bbox_px is not None
    assert cone.bbox_px[0] < ender.bbox_px[0] and cone.bbox_px[2] > ender.bbox_px[2] and cone.bbox_px[3] >= ender.bbox_px[3]


def test_truncated_living_box_gets_a_conservative_gaze_region(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, -25.0)
    img = syn.noise_background(720, 1280, seed=7)
    _enderman(img, cam70, facing, Vec3(0.0, 64.0, 4.0))
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert hd.gaze and all({"possible_enderman", "gaze_cone_unknown_distance"} <= set(g.tags) for g in hd.gaze)


# --- breath clouds -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("pitch", [30.0, 45.0, 60.0])
def test_standing_inside_a_breath_cloud_reads_distance_zero(pitch: float, facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, pitch)
    img = syn.noise_background(720, 1280, seed=14)
    cloud = AABB(Vec3(-3.0, 64.0, -3.0), Vec3(3.0, 64.5, 3.0))  # the player stands in the middle
    syn.draw_box_hitbox(img, cam70, EYE, facing, cloud)
    _, hd = _detect(img, cam70, facing, facts, END_CANDS, flat_cls="hazard.dragon_breath", eye_height=1.27)
    assert hd.flat, [(d.cls, d.tags) for d in hd.all()]
    assert all(d.distance_est is not None and d.distance_est <= 1.0 for d in hd.flat)
    assert any("truncated_near" in d.tags for d in hd.flat)
    assert not [d for d in hd.entities if d.cls.startswith("entity.minecraft.")]


# --- dragon head -----------------------------------------------------------------------------------------


def test_near_head_beats_a_smaller_looking_far_tail(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=15)
    head = AABB.centered(Vec3(-1.8, 65.5, 6.0), 1.0, 1.0, 1.0)
    neck = AABB.centered(Vec3(1.0, 66.0, 8.0), 3.0, 3.0, 3.0)
    tails = [AABB.centered(Vec3(x, 66.0, z), 2.0, 2.0, 2.0) for x, z in ((12.0, 22.0), (20.0, 26.0), (28.0, 30.0))]
    for b in (head, neck, *tails):
        syn.draw_aabb(img, cam70, EYE, facing, b, syn.GREEN_PART, 2)
    scan, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert len(scan.dragon_parts) == 5
    heads = [d for d in hd.dragon if d.cls == "hitbox.dragon.head"]
    assert len(heads) == 1
    proj = cam70.project_aabb(EYE, facing, head)
    assert proj is not None
    (x0, y0, x1, y1), _ = proj
    h = heads[0]
    assert h.center_px is not None and x0 <= h.center_px[0] <= x1 and y0 <= h.center_px[1] <= y1
    assert h.distance_est is not None and 4.5 < h.distance_est < 7.5 and "neck_checked" in h.tags


def test_no_neck_in_view_names_no_head(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=16)
    syn.draw_aabb(img, cam70, EYE, facing, AABB.centered(Vec3(-2.5, 65.5, 6.0), 1.0, 1.0, 1.0), syn.GREEN_PART, 2)
    for x, z in ((12.0, 22.0), (20.0, 26.0)):
        syn.draw_aabb(img, cam70, EYE, facing, AABB.centered(Vec3(x, 66.0, z), 2.0, 2.0, 2.0), syn.GREEN_PART, 2)
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert not any(d.cls == "hitbox.dragon.head" for d in hd.dragon)


def test_min_dragon_parts_is_honoured(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=11)
    for b in (
        AABB.centered(Vec3(-1.8, 66.0, 8.5), 1.0, 1.0, 1.0),
        AABB.centered(Vec3(1.0, 66.5, 10.5), 3.0, 3.0, 3.0),
        AABB.centered(Vec3(18.0, 67.0, 24.0), 5.0, 3.0, 5.0),
    ):
        syn.draw_aabb(img, cam70, EYE, facing, b, syn.GREEN_PART, 2)
    scan = HitboxExtractor().extract(img)
    sizes = EntitySizeTable(facts)
    default = hitbox_detections(scan, HitboxClassifier(sizes), END_CANDS, cam70, facing)
    strict = hitbox_detections(scan, HitboxClassifier(sizes, HitboxConfig(min_dragon_parts=4)), END_CANDS, cam70, facing)
    assert any(d.cls == "hitbox.dragon.head" for d in default.dragon)
    assert not any(d.cls == "hitbox.dragon.head" for d in strict.dragon)


async def test_gizmo_strokes_make_no_dragon_parts(facts: FactBase) -> None:
    img = syn.noise_background(720, 1280, seed=17)
    syn.draw_axis_gizmo(img)
    r = await _source(facts).read(_frame(img, Facing(0.0, 0.0)), Stamp(tick=1, wall=0.0))
    assert r.value == ()


async def test_exclude_rects_via_meta_truncate_boxes(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=8)
    _enderman(img, cam70, facing, Vec3(-2.0, 64.0, 10.0))
    r = await _source(facts).read(_frame(img, facing, **{META_EXCLUDE: [(0, 0, 1280, 300)]}), Stamp(tick=1, wall=0.0))
    ents = _entities(r.value)
    assert ents and all(d.cls == "hitbox.entity" and "truncated" in d.tags and d.distance_est is None for d in ents)
