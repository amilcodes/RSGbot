"""The rsg-practice label stream: parsing, class mapping, scaling, frame tag, drift check."""

import numpy as np
import pytest
from pydantic import ValidationError

from rsg.core.provenance import Provenance
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.training.practice_labels import (
    PracticeLabelFilter,
    PracticeLabelFrame,
    decode_frame_tag,
    draw_frame_tag,
    labels_from_practice_frame,
    practice_cls_to_detection,
    projection_residuals,
)
from rsg.training.testing import practice_label_message

BLAZE = {"cls": "entity:minecraft:blaze", "id": 4321, "uuid": "u-1", "block": None, "pos": [3, 64, 10],
         "bbox": [812.4, 300.2, 901.7, 455.0], "bbox_clipped": [812.4, 300.2, 901.7, 455.0], "depth": 11.8, "vis": 0.78,
         "attrs": {"health": 20.0, "baby": False}}
LAVA = {"cls": "lava", "id": None, "uuid": None, "block": "minecraft:lava", "pos": [12, 30, 8],
        "bbox": [-40.0, 1000.0, 300.0, 1500.0], "bbox_clipped": [0.0, 1000.0, 300.0, 1440.0], "depth": 21.0, "vis": 1.0,
        "attrs": {"source": True}}


def test_parse_push_and_bare_message_ignoring_unknown_fields():
    msg = practice_label_message(18231, [BLAZE, LAVA], future_field={"x": 1})
    a = PracticeLabelFrame.from_push({"type": "push", "ch": "labels", "seq": 3001, "msg": msg})
    b = PracticeLabelFrame.from_push(msg)
    assert a == b and a.frame == 18231 and a.fb == (2560, 1440) and len(a.boxes) == 2
    with pytest.raises(ValueError):
        PracticeLabelFrame.from_push({"type": "push", "ch": "events", "msg": msg})
    with pytest.raises(ValidationError):
        PracticeLabelFrame.from_push(practice_label_message(1, schema="rsg-practice/labels@2"))
    with pytest.raises(ValidationError):
        PracticeLabelFrame.from_push(practice_label_message(1, fb=[0, 10]))


def test_class_mapping():
    assert practice_cls_to_detection("entity:minecraft:blaze") == "entity.minecraft.blaze"
    assert practice_cls_to_detection("eye_of_ender") == "eye_of_ender"  # the special category
    assert practice_cls_to_detection("entity:minecraft:eye_of_ender") == "entity.minecraft.eye_of_ender"  # category off: generic, as the mod does
    assert practice_cls_to_detection("entity:minecraft:item", {"item": "minecraft:blaze_rod"}) == "item.minecraft.blaze_rod"
    assert practice_cls_to_detection("entity:minecraft:item", {}) is None
    assert practice_cls_to_detection("dragon_head") == "hitbox.dragon.head"
    assert practice_cls_to_detection("lava") == "hazard.lava"
    assert practice_cls_to_detection("end_crystal") == "entity.minecraft.end_crystal"
    assert practice_cls_to_detection("mystery") is None
    assert practice_cls_to_detection("entity:blaze") is None
    # the classes the old private map got wrong or dropped
    assert practice_cls_to_detection("obsidian_frame") == "structure.portal_frame"
    assert practice_cls_to_detection("bed") == "block.bed"
    assert practice_cls_to_detection("chest", block="minecraft:barrel") == "block.minecraft.barrel"
    assert practice_cls_to_detection("chest", block="minecraft:trapped_chest") == "block.minecraft.trapped_chest"
    assert practice_cls_to_detection("magma") == "hazard.magma"
    assert practice_cls_to_detection("dragon_breath") == "hazard.dragon_breath"
    assert practice_cls_to_detection("dragon_part", {"part": "wing1"}) == "hitbox.dragon.wing1"
    assert practice_cls_to_detection("dragon_part", {}) is None
    for excluded in ("experience_orb", "area_effect_cloud", "lightning_bolt", "marker"):
        assert practice_cls_to_detection(f"entity:minecraft:{excluded}") is None


def test_mod_det_cls_wins_and_null_excludes():
    from_mod = dict(BLAZE, uuid="u-a", det_cls="entity.minecraft.blaze")
    renamed = dict(LAVA, det_cls="hazard.lava_custom")  # an instance override of label_classes.json
    excluded = dict(BLAZE, uuid="u-b", cls="entity:minecraft:experience_orb", det_cls=None)
    bad = dict(BLAZE, uuid="u-c", det_cls="Not A Class")
    old_build = dict(BLAZE, uuid="u-d", cls="chest", block="minecraft:barrel", attrs={"kind": "barrel"})
    fr = PracticeLabelFrame.from_push(practice_label_message(1, [from_mod, renamed, excluded, bad, old_build]))
    assert fr.boxes[0].has_det_cls and not fr.boxes[4].has_det_cls
    conv = labels_from_practice_frame(fr, frame_id=1, capture_size=(1280, 720))
    assert [lb.cls for lb in conv.labels] == ["entity.minecraft.blaze", "hazard.lava_custom", "block.minecraft.barrel"]
    assert conv.skipped == {"excluded_by_mod": 1, "invalid_det_cls": 1}
    assert conv.labelled  # exclusions are not ambiguity

def test_retina_framebuffer_scales_to_capture():
    fr = PracticeLabelFrame.from_push(practice_label_message(7, [BLAZE, LAVA]))
    conv = labels_from_practice_frame(fr, frame_id=99, capture_size=(1280, 720))
    assert conv.frame_skipped is None and len(conv.labels) == 2
    blaze, lava = conv.labels
    assert blaze.bbox_px == pytest.approx((406.2, 150.1, 450.85, 227.5))
    assert blaze.frame_id == 99 and blaze.image_size == (1280, 720)
    assert blaze.provenance is Provenance.PRIVILEGED and blaze.entity_ref == "u-1"
    assert blaze.visible_fraction == 0.78 and blaze.distance == 11.8 and blaze.vfov_deg == 70.0
    assert not blaze.truncated and blaze.tags == ()
    assert lava.truncated and lava.cls == "hazard.lava" and lava.tags == ("source",)
    assert lava.bbox_px[3] == pytest.approx(720.0)


def test_filters_drop_occluded_small_and_unmapped():
    hidden = dict(BLAZE, vis=0.01)
    tiny = dict(BLAZE, uuid="u-2", bbox=[10, 10, 11, 11], bbox_clipped=[10, 10, 11, 11])
    odd = dict(BLAZE, cls="banner")
    fr = PracticeLabelFrame.from_push(practice_label_message(1, [hidden, tiny, odd]))
    conv = labels_from_practice_frame(fr, frame_id=1, capture_size=(1280, 720))
    assert conv.labels == () and conv.skipped == {"occluded": 1, "too_small": 1, "unmapped_class": 1}
    assert conv.labelled


def test_boxes_of_unknown_visibility_are_dropped_and_make_the_frame_incomplete():
    capped = dict(BLAZE, vis=None)  # past the mod's max_rays cap, or occlusion_samples 0
    zero = dict(BLAZE, uuid="u-z", vis=0.0)
    fr = PracticeLabelFrame.from_push(practice_label_message(1, [capped, zero, LAVA]))
    conv = labels_from_practice_frame(fr, frame_id=1, capture_size=(1280, 720))
    assert [lb.cls for lb in conv.labels] == ["hazard.lava"]
    assert conv.skipped == {"visibility_unknown": 1, "occluded": 1}
    assert conv.ambiguous and not conv.labelled
    lax = labels_from_practice_frame(fr, frame_id=1, capture_size=(1280, 720), flt=PracticeLabelFilter(require_visibility=False))
    assert len(lax.labels) == 2 and lax.labelled


def test_mod_truncation_fields_are_used():
    clipped = dict(BLAZE, truncated=False, near_clipped=True)
    (lab,) = labels_from_practice_frame(PracticeLabelFrame.from_push(practice_label_message(1, [clipped])), frame_id=1, capture_size=(1280, 720)).labels
    assert lab.truncated


@pytest.mark.parametrize(
    "override,reason",
    [
        ({"screen": {"type": "inventory"}}, "screen_open"),
        ({"paused": True}, "paused"),
        ({"hud_hidden": True}, "hud_hidden"),
        ({"camera": {"pos": [0, 0, 0], "yaw": 0, "pitch": 0, "fov": 70, "third_person": True}}, "third_person"),
    ],
)
def test_frames_that_do_not_match_runtime_views_are_skipped(override, reason):
    fr = PracticeLabelFrame.from_push(practice_label_message(1, [BLAZE], **override))
    conv = labels_from_practice_frame(fr, frame_id=1, capture_size=(1280, 720))
    assert conv.frame_skipped == reason and conv.labels == ()
    keep = labels_from_practice_frame(
        fr, frame_id=1, capture_size=(1280, 720),
        flt=PracticeLabelFilter(skip_screens=False, skip_paused=False, skip_hud_hidden=False, skip_third_person=False),
    )
    assert len(keep.labels) == 1


def test_aspect_mismatch_is_refused():
    fr = PracticeLabelFrame.from_push(practice_label_message(1, [BLAZE]))
    with pytest.raises(ValueError):
        labels_from_practice_frame(fr, frame_id=1, capture_size=(1280, 1024))
    with pytest.raises(ValueError):
        labels_from_practice_frame(fr, frame_id=1, capture_size=(0, 720))


@pytest.mark.parametrize("scale", [1, 2, 3])
def test_frame_tag_round_trip(scale):
    for value in (0, 1, 18231, 0xDEADBEEF, 0xFFFFFFFF):
        img = np.full((40, 140, 3), 120, dtype=np.uint8)
        draw_frame_tag(img, value, scale)
        assert decode_frame_tag(img, scale) == value
    big = np.zeros((4, 64, 3), dtype=np.uint8)
    draw_frame_tag(big, (1 << 40) + 5, 1)
    assert decode_frame_tag(big) == 5  # 32-bit wrap, as the mod writes it


def test_frame_tag_absent_or_unreadable():
    gray = np.full((10, 64, 3), 120, dtype=np.uint8)
    assert decode_frame_tag(gray) is None
    assert decode_frame_tag(np.zeros((10, 64, 3), np.uint8), 0.5) is None  # capture below framebuffer resolution
    assert decode_frame_tag(np.zeros((10, 16, 3), np.uint8)) is None  # too narrow
    gray2d = np.zeros((4, 64), dtype=np.uint8)
    draw_frame_tag(gray2d, 77, 1)
    assert decode_frame_tag(gray2d) == 77


def test_projection_residuals_detect_camera_drift():
    cam = CameraModel(2560, 1440, 70.0)
    eye, facing = Vec3(0.5, 65.62, 0.5), Facing(10.0, 25.0)
    box, _ = cam.project_aabb(eye, facing, AABB(Vec3(2, 60, 9), Vec3(3, 61, 10)))
    good = dict(LAVA, pos=[2, 60, 9], bbox=list(box), bbox_clipped=list(box))
    camera = {"pos": [0.5, 65.62, 0.5], "yaw": 10.0, "pitch": 25.0, "fov": 70.0, "third_person": False}
    fr = PracticeLabelFrame.from_push(practice_label_message(1, [good, BLAZE], camera=camera))
    res = projection_residuals(fr)
    assert res == [pytest.approx(1.0)]  # entity boxes are not checked
    sprint_fov = PracticeLabelFrame.from_push(practice_label_message(1, [good], camera=dict(camera, fov=80.0)))
    assert projection_residuals(sprint_fov)[0] < 0.9
    assert projection_residuals(PracticeLabelFrame.from_push(practice_label_message(1, [good], camera=None))) == []
