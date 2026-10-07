"""F3+B hitbox extraction on synthetic frames with drawn wireframes."""

import math

import cv2
import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.perception.detector.entity_sizes import EntitySizeTable, entity_name
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.frame_ops import exclusion_mask
from rsg.perception.vision.hitboxes import (
    HitboxCandidate,
    HitboxClassifier,
    HitboxExtractor,
    aspect_range,
    hitbox_detections,
)

EYE = Vec3(0.0, 65.62, 0.0)
END_CANDS = [HitboxCandidate("enderman", True), HitboxCandidate("end_crystal", False), HitboxCandidate("player", True)]


def _scene(cam: CameraModel, facing: Facing, entities, seed: int = 3) -> np.ndarray:
    img = syn.noise_background(cam.height, cam.width, seed=seed)
    for feet, w, h, eh in entities:
        syn.draw_entity_hitbox(img, cam, EYE, facing, feet, w, h, eye_height=eh, look_yaw=180.0 if eh else None)
    return img


def _detect(img, cam, facing, facts, cands, **kw):
    scan = HitboxExtractor().extract(img)
    return scan, hitbox_detections(scan, HitboxClassifier(EntitySizeTable(facts)), cands, cam, facing, **kw)


@pytest.mark.parametrize("fov", [70.0, 30.0])
@pytest.mark.parametrize("pitch", [0.0, 8.0, -6.0])
def test_enderman_classified_with_bearing_and_distance(fov: float, pitch: float, facts: FactBase) -> None:
    cam = CameraModel(1280, 720, fov)
    facing = Facing(0.0, pitch)
    dist = 24.0 if fov == 70.0 else 48.0
    feet = Vec3(-2.0, 64.0, dist)
    img = _scene(cam, facing, [(feet, 0.6, 2.9, 2.55)])
    _, hd = _detect(img, cam, facing, facts, END_CANDS)
    ends = [d for d in hd.entities if d.cls == "entity.minecraft.enderman"]
    assert len(ends) == 1, [d.cls for d in hd.all()]
    d = ends[0]
    true_center = Vec3(feet.x, 64.0 + 1.45, feet.z)
    truth = Facing(math.degrees(math.atan2(-(true_center.x - EYE.x), true_center.z - EYE.z)), 0.0)
    assert d.world_yaw is not None and abs(d.world_yaw - truth.yaw) < 0.5
    assert d.distance_est == pytest.approx(math.hypot(feet.x, feet.z), rel=0.12)
    assert "living" in d.tags and "hitbox_visible" in d.tags
    heads = [h for h in hd.heads if h.cls == "hitbox.head.enderman"]
    assert len(heads) == 1
    hb, eb = heads[0].bbox_px, d.bbox_px
    assert hb is not None and eb is not None
    assert hb[1] == eb[1] and hb[3] < eb[3]  # head region is the top of the box


def test_end_scene_separates_enderman_crystal_and_player(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, -5.0)
    img = _scene(
        cam70,
        facing,
        [
            (Vec3(4.0, 64.0, 22.0), 0.6, 2.9, 2.55),  # enderman
            (Vec3(-6.0, 74.0, 45.0), 2.0, 2.0, None),  # crystal on a pillar top
            (Vec3(-3.0, 64.0, 12.0), 0.6, 1.8, 1.62),  # another player-sized living entity
        ],
    )
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    classes = sorted(d.cls for d in hd.entities)
    assert classes == ["entity.minecraft.end_crystal", "entity.minecraft.enderman", "entity.minecraft.player"]
    crystal = next(d for d in hd.entities if d.cls.endswith("end_crystal"))
    assert "living" not in crystal.tags
    assert crystal.distance_est == pytest.approx(math.hypot(-6.0, 45.0), rel=0.12)
    assert crystal.pitch_offset_deg is not None and crystal.pitch_offset_deg < 0  # above the crosshair


def test_same_dimensions_are_ambiguous_but_keep_a_distance(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = _scene(cam70, facing, [(Vec3(1.0, 64.0, 14.0), 0.6, 1.95, 1.74)])
    cands = [HitboxCandidate("zombie", True), HitboxCandidate("piglin", True)]
    _, hd = _detect(img, cam70, facing, facts, cands)
    assert len(hd.entities) == 1
    d = hd.entities[0]
    assert d.cls == "hitbox.entity" and "ambiguous" in d.tags
    assert d.distance_est == pytest.approx(math.hypot(1.0, 14.0), rel=0.12)


def test_missing_size_facts_give_unclassified_and_unknown_distance(cam70: CameraModel) -> None:
    facts = FactBase.load_core()  # only enderman.height; no widths
    facing = Facing(0.0, 0.0)
    img = _scene(cam70, facing, [(Vec3(0.0, 64.0, 18.0), 0.6, 2.9, 2.55)])
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert len(hd.entities) == 1
    d = hd.entities[0]
    assert d.cls == "hitbox.entity" and d.distance_est is None
    assert d.yaw_offset_deg is not None  # bearing still known


def test_living_flag_must_match(facts: FactBase, cam70: CameraModel) -> None:
    # a crystal-shaped box WITH an eye line is not a crystal
    facing = Facing(0.0, 0.0)
    img = _scene(cam70, facing, [(Vec3(0.0, 64.0, 25.0), 2.0, 2.0, 1.0)])
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert [d.cls for d in hd.entities] == ["hitbox.entity"]


def test_blank_and_plain_scenes_have_no_boxes(cam70: CameraModel) -> None:
    ex = HitboxExtractor()
    assert ex.extract(syn.uniform(720, 1280, (0, 0, 0))).boxes == ()
    assert ex.extract(syn.noise_background(720, 1280, seed=9)).boxes == ()
    # a large bright area (sky, snow) is not a thin line
    img = syn.noise_background(720, 1280, seed=9)
    img[0:300, :] = (250, 250, 250)
    assert ex.extract(img).boxes == ()


def test_overlay_text_rows_are_rejected(facts: FactBase, cam70: CameraModel) -> None:
    img = syn.noise_background(720, 1280, seed=5)
    # a row of glyph-like hollow white shapes (F3 text at GUI scale 2)
    for i in range(12):
        x = 10 + i * 14
        cv2.rectangle(img, (x, 20), (x + 9, 33), (240, 240, 240), 2)
    scan = HitboxExtractor().extract(img, gui_scale=2)
    assert scan.boxes == ()
    # a single isolated small box with its blue look line is kept (it could be a distant mob)
    cv2.rectangle(img, (600, 300), (610, 330), (250, 250, 250), 2)
    cv2.line(img, (605, 304), (608, 300), syn.BLUE, 1)
    scan2 = HitboxExtractor().extract(img, gui_scale=2)
    assert len(scan2.boxes) == 1
    # without the F3+B colours (no red eye line, no blue look line) it is not a hitbox
    img3 = syn.noise_background(720, 1280, seed=5)
    cv2.rectangle(img3, (600, 300), (610, 330), (250, 250, 250), 2)
    assert HitboxExtractor().extract(img3, gui_scale=2).boxes == ()


def test_exclusion_rects_hide_boxes(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = _scene(cam70, facing, [(Vec3(0.0, 64.0, 15.0), 0.6, 2.9, 2.55)])
    keep = exclusion_mask((720, 1280), [(540, 200, 200, 300)])
    assert HitboxExtractor().extract(img, keep).boxes == ()


def test_dragon_parts_head_hypothesis(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=11)
    # dragon seen from the side: head nearest, neck attached behind it, body further back, apart on screen
    head = AABB.centered(Vec3(-1.8, 66.0, 8.5), 1.0, 1.0, 1.0)
    neck = AABB.centered(Vec3(1.0, 66.5, 10.5), 3.0, 3.0, 3.0)
    body = AABB.centered(Vec3(18.0, 67.0, 24.0), 5.0, 3.0, 5.0)
    for b in (head, neck, body):
        syn.draw_aabb(img, cam70, EYE, facing, b, syn.GREEN_PART, 2)
    scan, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert len(scan.dragon_parts) == 3 and not scan.dragon_parts_merged
    heads = [d for d in hd.dragon if d.cls == "hitbox.dragon.head"]
    assert len(heads) == 1
    h = heads[0]
    proj = cam70.project_aabb(EYE, facing, head)
    assert proj is not None
    (x0, y0, x1, y1), _ = proj
    assert h.center_px is not None and x0 <= h.center_px[0] <= x1 and y0 <= h.center_px[1] <= y1
    assert "head_hypothesis" in h.tags and h.confidence <= 0.6
    # distance from the dragon.part_sizes fact (head 1 block high), to the near face's depth range
    assert h.distance_est is not None and 7.0 < h.distance_est < 10.0
    assert sum(1 for d in hd.dragon if d.cls == "hitbox.dragon.part") == 3


def test_single_or_merged_dragon_outline_names_no_head(facts: FactBase, cam70: CameraModel) -> None:
    img = syn.noise_background(720, 1280, seed=12)
    syn.draw_aabb(img, cam70, EYE, Facing(0.0, 0.0), AABB.centered(Vec3(0.0, 66.0, 12.0), 3.0, 3.0, 3.0), syn.GREEN_PART, 2)
    scan, hd = _detect(img, cam70, Facing(0.0, 0.0), facts, END_CANDS)
    assert scan.dragon_parts_merged
    assert not any(d.cls == "hitbox.dragon.head" for d in hd.dragon)
    # head and neck overlapping on screen merge into one outline: still no head named
    img2 = syn.noise_background(720, 1280, seed=12)
    syn.draw_aabb(img2, cam70, EYE, Facing(0.0, 0.0), AABB.centered(Vec3(-0.5, 66.0, 10.0), 1.0, 1.0, 1.0), syn.GREEN_PART, 2)
    syn.draw_aabb(img2, cam70, EYE, Facing(0.0, 0.0), AABB.centered(Vec3(0.5, 66.5, 13.0), 3.0, 3.0, 3.0), syn.GREEN_PART, 2)
    scan2, hd2 = _detect(img2, cam70, Facing(0.0, 0.0), facts, END_CANDS)
    assert len(scan2.dragon_parts) == 1
    assert not any(d.cls == "hitbox.dragon.head" for d in hd2.dragon)


def test_dragon_main_box_contains_parts(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 0.0)
    img = syn.noise_background(720, 1280, seed=13)
    main = AABB.centered(Vec3(0.0, 67.0, 30.0), 16.0, 8.0, 16.0)
    syn.draw_box_hitbox(img, cam70, EYE, facing, main, look_yaw=90.0)
    syn.draw_aabb(img, cam70, EYE, facing, AABB.centered(Vec3(-2.0, 66.0, 24.0), 1.0, 1.0, 1.0), syn.GREEN_PART, 2)
    syn.draw_aabb(img, cam70, EYE, facing, AABB.centered(Vec3(2.0, 67.0, 30.0), 5.0, 3.0, 5.0), syn.GREEN_PART, 2)
    _, hd = _detect(img, cam70, facing, facts, END_CANDS)
    assert any(d.cls == "entity.minecraft.ender_dragon" for d in hd.dragon)
    assert not any(d.cls.startswith("entity.minecraft.end") and d.cls != "entity.minecraft.ender_dragon" for d in hd.entities)


def test_flat_cloud_is_dragon_breath_in_the_end(facts: FactBase, cam70: CameraModel) -> None:
    facing = Facing(0.0, 20.0)
    img = syn.noise_background(720, 1280, seed=14)
    cloud = AABB(Vec3(-3.0, 64.0, 6.0), Vec3(3.0, 64.5, 12.0))
    syn.draw_box_hitbox(img, cam70, EYE, facing, cloud)
    _, hd = _detect(img, cam70, facing, facts, END_CANDS, flat_cls="hazard.dragon_breath", eye_height=1.62)
    assert len(hd.flat) == 1
    d = hd.flat[0]
    assert d.cls == "hazard.dragon_breath"
    # ground distance to the near edge of the cloud (z = 6)
    assert d.distance_est is not None and 5.0 < d.distance_est < 7.5
    # without a flat class nothing is reported for it
    _, hd2 = _detect(img, cam70, facing, facts, END_CANDS)
    assert hd2.flat == [] and hd2.entities == []


def test_aspect_range_properties() -> None:
    lo, hi = aspect_range(0.6, 2.9, 0.0, 0.0)
    assert lo == pytest.approx(2.9 / (0.6 * math.sqrt(2))) and hi == pytest.approx(2.9 / 0.6)
    lo2, hi2 = aspect_range(0.6, 2.9, 45.0, 0.0)
    assert hi2 < hi  # foreshortening dominates for a tall box seen steeply
    # enderman and zombie ranges are disjoint when seen level (before the tolerance widens them)
    zlo, zhi = aspect_range(0.6, 1.95, 0.0, 0.0)
    elo, ehi = aspect_range(0.6, 2.9, 0.0, 0.0)
    assert zhi < elo
    wlo, whi = aspect_range(0.6, 1.95, 0.0, 0.1)
    assert wlo < zlo and whi > zhi


def test_entity_size_lookup(facts: FactBase) -> None:
    sizes = EntitySizeTable(facts)
    assert entity_name("entity.minecraft.enderman") == "enderman"
    assert entity_name("minecraft:end_crystal") == "end_crystal"
    # M01's import shape: one dict fact per entity
    assert sizes.height("enderman") == pytest.approx(2.9)
    assert sizes.width("enderman") == pytest.approx(0.6)
    assert sizes.size("enderman").complete and "entity.enderman" in sizes.size("enderman").fact_ids
    assert sizes.eye_height("enderman") == pytest.approx(2.55)
    assert sizes.height("unknown_mob") is None
    assert sizes.player_eye_height(sneaking=False) == pytest.approx(1.62)
    assert sizes.dragon_part("head") == (1.0, 1.0)
    assert sizes.dragon_part("wing") is None
    assert sizes.stare_tolerance() == pytest.approx(0.025)
    assert sizes.stare_range() == pytest.approx(64.0)  # core fact enderman.provoke_look
    assert EntitySizeTable(FactBase.load_core()).dragon_part("head") is None


def test_entity_sizes_fall_back_to_dotted_and_core_ids() -> None:
    from rsg.core.knowledge import Fact

    core = FactBase.load_core()
    url = "https://github.com/PrismarineJS/minecraft-data"
    extra = [
        Fact(id="entity.enderman", title="t", value={"width": 0.6, "height": None}, version="1.16.1", source_url=url, status="cited"),
        Fact(id="entity.blaze.width", title="t", value=0.6, version="1.16.1", source_url=url, status="cited"),
        Fact(id="entity.blaze.height", title="t", value=1.8, version="1.16.1", source_url=url, status="cited"),
        Fact(id="entity.ghast", title="t", value={"width": 4.0, "height": 4.0, "eye_height": 2.6}, version="1.16.1", source_url=url, status="cited"),
    ]
    sizes = EntitySizeTable(FactBase([*(core.get(i) for i in core.ids()), *extra]))
    e = sizes.size("enderman")
    assert e.width == pytest.approx(0.6) and e.height == pytest.approx(2.9)  # core enderman.height fills the gap
    assert set(e.fact_ids) == {"entity.enderman", "enderman.height"}
    assert sizes.size("blaze").complete and sizes.height("blaze") == pytest.approx(1.8)
    assert sizes.eye_height("ghast") == pytest.approx(2.6)
    assert sizes.stare_tolerance() is None  # not a core fact yet
