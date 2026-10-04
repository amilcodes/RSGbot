"""Learned-detector interface: class maps, labels, letterbox/decode, post-processing, placeholders."""

import json
import math
import os
from pathlib import Path

import numpy as np
import pytest
import yaml

from rsg.core.availability import PLACEHOLDER_REGISTRY, Availability
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.observation import HazardKind
from rsg.core.provenance import Provenance
from rsg.core.units import Facing, Vec3
from rsg.perception.detector import runtime
from rsg.perception.detector.boxes import iou, iou_matrix, nms
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.perception.detector.class_map import ClassMap, OutputFormat
from rsg.perception.detector.entity_sizes import EntitySizeTable
from rsg.perception.detector.labels import DetectorLabel, project_label, read_labels, to_yolo_line, write_labels
from rsg.perception.detector.postprocess import DetectionPostprocessor, RawDetection
from rsg.perception.detector.runtime import (
    OnnxDetector,
    TorchDetector,
    build_detector,
    decode_xyxy,
    decode_yolo_v8,
    detector_health,
    letterbox,
)

CLASS_MAP = {
    "version": 1,
    "game_version": "1.16.1",
    "input_size": [640, 384],
    "output_format": "yolo_v8",
    "score_threshold": 0.4,
    "nms_iou": 0.5,
    "classes": [
        {"index": 0, "cls": "entity.minecraft.blaze", "entity": "blaze"},
        {"index": 1, "cls": "hazard.lava", "hazard": "lava"},
        {"index": 2, "cls": "hitbox.dragon.head", "min_score": 0.6},
    ],
}


@pytest.fixture
def cmap() -> ClassMap:
    return ClassMap.from_mapping(CLASS_MAP)


def _configured(tmp_path: Path, runtime_kind: str = "onnx", class_map: dict | None = None) -> Settings:
    w = tmp_path / "det.onnx"
    w.write_bytes(b"not a real model")
    c = tmp_path / "classes.yaml"
    c.write_text(yaml.safe_dump(class_map or CLASS_MAP), encoding="utf-8")
    s = Settings()
    s.models.detector_weights_path = w
    s.models.detector_class_map_path = c
    s.models.detector_runtime = runtime_kind  # type: ignore[assignment]
    return s


# --- class map -----------------------------------------------------------------------------------------


def test_class_map_validation(cmap: ClassMap, tmp_path: Path) -> None:
    assert cmap.num_classes == 3 and cmap.by_cls("hazard.lava").hazard is HazardKind.LAVA  # type: ignore[union-attr]
    assert cmap.threshold_for(2) == 0.6 and cmap.threshold_for(0) == 0.4
    bad = dict(CLASS_MAP, classes=[{"index": 0, "cls": "entity.a"}, {"index": 2, "cls": "entity.b"}])
    with pytest.raises(ValueError):
        ClassMap.from_mapping(bad)
    with pytest.raises(ValueError):
        ClassMap.from_mapping(dict(CLASS_MAP, classes=[{"index": 0, "cls": "Zombie"}]))
    with pytest.raises(ValueError):
        ClassMap.from_mapping(dict(CLASS_MAP, classes=[{"index": 0, "cls": "mob.zombie"}]))
    with pytest.raises(ValueError):
        ClassMap.from_mapping(dict(CLASS_MAP, game_version="1.16.5"))
    with pytest.raises(ValueError):
        ClassMap.from_mapping(dict(CLASS_MAP, classes=[]))
    y = tmp_path / "c.yaml"
    y.write_text(cmap.dump_yaml(), encoding="utf-8")
    j = tmp_path / "c.json"
    j.write_text(json.dumps(CLASS_MAP), encoding="utf-8")
    assert ClassMap.load(y) == cmap == ClassMap.load(j)
    with pytest.raises(KeyError):
        cmap.by_index(9)


# --- labels (shared with M21) ------------------------------------------------------------------------------


def test_label_projection_and_round_trip(cmap: ClassMap, tmp_path: Path) -> None:
    cam = CameraModel(1280, 720, 70.0)
    eye = Vec3(0.0, 65.62, 0.0)
    facing = Facing(0.0, 0.0)
    box = AABB.entity(Vec3(1.0, 64.0, 12.0), 0.6, 1.8)
    lab = project_label(cam, eye, facing, box, frame_id=7, cls="entity.minecraft.blaze", provenance=Provenance.PRIVILEGED, entity_ref="uuid-1")
    assert lab is not None and not lab.truncated and lab.vfov_deg == 70.0
    proj = cam.project_aabb(eye, facing, box)
    assert proj is not None and lab.bbox_px == pytest.approx(proj[0])
    assert lab.distance == pytest.approx(eye.distance(box.center()))
    line = to_yolo_line(lab, cmap)
    idx, cx, cy, w, h = line.split()
    assert idx == "0" and 0 < float(cx) < 1 and 0 < float(w) < 1
    p = tmp_path / "labels.jsonl"
    assert write_labels(p, [lab, lab]) == 2
    assert read_labels(p) == [lab, lab]
    # behind the camera or too small -> no label
    assert project_label(cam, eye, facing, AABB.entity(Vec3(0, 64, -5), 0.6, 1.8), frame_id=1, cls="entity.minecraft.blaze", provenance=Provenance.SIM) is None
    assert project_label(cam, eye, facing, AABB.entity(Vec3(0, 64, 900), 0.1, 0.1), frame_id=1, cls="entity.minecraft.blaze", provenance=Provenance.SIM) is None
    with pytest.raises(KeyError):
        to_yolo_line(lab.model_copy(update={"cls": "entity.minecraft.ghast"}), cmap)


def test_labels_are_teacher_data_only() -> None:
    kw = dict(frame_id=1, cls="entity.minecraft.blaze", bbox_px=(10.0, 10.0, 20.0, 30.0), image_size=(100, 100))
    DetectorLabel(provenance=Provenance.STATE_LOS, **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DetectorLabel(provenance=Provenance.PIXEL_DETECTOR, **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DetectorLabel(provenance=Provenance.SIM, **dict(kw, bbox_px=(10.0, 10.0, 200.0, 30.0)))  # type: ignore[arg-type]


# --- boxes ---------------------------------------------------------------------------------------------------


def test_iou_and_nms() -> None:
    a, b, c = (0.0, 0.0, 10.0, 10.0), (5.0, 0.0, 15.0, 10.0), (50.0, 50.0, 60.0, 60.0)
    assert iou(a, a) == 1.0 and iou(a, c) == 0.0
    assert iou(a, b) == pytest.approx(50 / 150)
    m = iou_matrix([a, b], [a, b, c])
    assert m.shape == (2, 3) and m[0, 0] == 1.0 and m[1, 2] == 0.0
    assert iou_matrix([], [a]).shape == (0, 1)
    assert nms([a, (1.0, 0.0, 11.0, 10.0), c], [0.5, 0.9, 0.7], 0.5) == [1, 2]


# --- letterbox / decode --------------------------------------------------------------------------------------


def test_letterbox_and_yolo_decode_round_trip() -> None:
    frame = np.zeros((720, 1280, 3), np.uint8)
    tensor, lb = letterbox(frame, (640, 384))
    assert tensor.shape == (1, 3, 384, 640) and tensor.dtype == np.float32
    assert lb.scale == pytest.approx(0.5) and lb.pad_x == 0 and lb.pad_y == 12
    # two frame boxes -> model space -> a fake (1, 4 + nc, N) head -> decoded back
    frame_boxes = np.array([[100.0, 200.0, 180.0, 400.0], [900.0, 50.0, 1000.0, 120.0]])
    mb = frame_boxes * lb.scale
    mb[:, [1, 3]] += lb.pad_y
    nc = 3
    out = np.zeros((1, 4 + nc, 3), np.float32)
    out[0, 0, :2] = (mb[:, 0] + mb[:, 2]) / 2
    out[0, 1, :2] = (mb[:, 1] + mb[:, 3]) / 2
    out[0, 2, :2] = mb[:, 2] - mb[:, 0]
    out[0, 3, :2] = mb[:, 3] - mb[:, 1]
    out[0, 4 + 0, 0] = 0.9
    out[0, 4 + 2, 1] = 0.7
    out[0, 4 + 1, 2] = 0.05  # a junk anchor below the floor
    raws = decode_yolo_v8(out, nc, lb, min_score=0.1)
    assert [r.class_index for r in raws] == [0, 2]
    for r, fb in zip(raws, frame_boxes):
        assert r.bbox == pytest.approx(tuple(fb), abs=1e-3)
    # transposed (N, 4 + nc) layout is accepted too
    assert len(decode_yolo_v8(out[0].T, nc, lb, min_score=0.1)) == 2
    with pytest.raises(ValueError):
        decode_yolo_v8(np.zeros((1, 5, 3)), nc, lb)


def test_xyxy_decode() -> None:
    _, lb = letterbox(np.zeros((720, 1280, 3), np.uint8), (640, 384))
    out = np.array([[[50.0, 112.0, 90.0, 212.0, 0.8, 1.0], [0, 0, 1, 1, 0.01, 0]]], np.float32)
    raws = decode_xyxy(out, lb, min_score=0.1)
    assert len(raws) == 1 and raws[0].class_index == 1
    assert raws[0].bbox == pytest.approx((100.0, 200.0, 180.0, 400.0))
    with pytest.raises(ValueError):
        decode_xyxy(np.zeros((3, 5)), lb)


# --- post-processing ------------------------------------------------------------------------------------------


def test_postprocessor_thresholds_nms_bearing_and_distance(cmap: ClassMap, facts_factory) -> None:
    facts: FactBase = facts_factory()
    cam = CameraModel(1280, 720, 70.0)
    eye = Vec3(0.0, 65.62, 0.0)
    facing = Facing(90.0, 0.0)
    blaze_box = AABB.entity(Vec3(-15.0, 64.0, 2.0), 0.6, 1.8)
    proj = cam.project_aabb(eye, facing, blaze_box)
    assert proj is not None
    b = proj[0]
    raws = [
        RawDetection(b, 0.9, 0),
        RawDetection((b[0] + 1, b[1], b[2] + 1, b[3]), 0.8, 0),  # duplicate -> NMS
        RawDetection((10.0, 10.0, 50.0, 50.0), 0.5, 2),  # below the head class's min_score
        RawDetection((0.0, 600.0, 200.0, 720.0), 0.7, 1),  # lava touching the bottom edge
        RawDetection((0.0, 0.0, 1.0, 1.0), 0.99, 7),  # unknown class index
    ]
    dets = DetectionPostprocessor(cmap, EntitySizeTable(facts))(raws, (1280, 720), cam, facing)
    assert sorted(d.cls for d in dets) == ["entity.minecraft.blaze", "hazard.lava"]
    blaze = next(d for d in dets if d.cls == "entity.minecraft.blaze")
    assert "learned" in blaze.tags
    assert blaze.distance_est == pytest.approx(math.hypot(15.0, 2.0), rel=0.15)
    assert blaze.world_yaw is not None and abs(blaze.world_yaw - math.degrees(math.atan2(15.0, 2.0))) < 2.0
    lava = next(d for d in dets if d.cls == "hazard.lava")
    assert lava.distance_est is None  # no entity height for a hazard class
    # without size facts the blaze distance is unknown
    dets2 = DetectionPostprocessor(cmap, EntitySizeTable(FactBase.load_core()))(raws[:1], (1280, 720), cam, facing)
    assert dets2[0].distance_est is None


# --- placeholders fail closed ------------------------------------------------------------------------------------


def test_placeholders_raise_not_configured_without_config() -> None:
    s = Settings()
    for cls in (OnnxDetector, TorchDetector):
        with pytest.raises(NotConfigured) as ei:
            cls(s)
        assert ei.value.config_key in ("models.detector_weights_path", "models.detector_class_map_path")
    with pytest.raises(NotConfigured):
        build_detector(s)
    h = detector_health(s)
    assert h.availability is Availability.NOT_CONFIGURED and "detector_weights_path" in h.detail


def test_placeholders_raise_when_runtime_package_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_module_available", lambda name: False)
    for kind, cls in (("onnx", OnnxDetector), ("torch", TorchDetector)):
        s = _configured(tmp_path, kind)
        with pytest.raises(NotConfigured) as ei:
            cls(s)
        assert ("onnxruntime" if kind == "onnx" else "torch") in str(ei.value)
        with pytest.raises(NotConfigured):
            build_detector(s)
        assert detector_health(s).availability is Availability.NOT_CONFIGURED


def test_health_reports_untested_or_bad_class_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_module_available", lambda name: True)
    assert detector_health(_configured(tmp_path)).availability is Availability.UNTESTED
    bad = _configured(tmp_path, class_map=dict(CLASS_MAP, classes=[]))
    assert detector_health(bad).availability is Availability.UNAVAILABLE
    # constructing with a (pretend) installed runtime does not load anything yet
    det = OnnxDetector(_configured(tmp_path))
    assert det.health().availability is Availability.UNTESTED and det._session is None
    assert det.class_map.num_classes == 3


def test_placeholder_markers() -> None:
    names = {i.qualname for i in PLACEHOLDER_REGISTRY.values()}
    assert "rsg.perception.detector.runtime.OnnxDetector" in names
    assert "rsg.perception.detector.runtime.TorchDetector" in names
    for cls in (OnnxDetector, TorchDetector):
        assert getattr(cls.detect, "__rsg_untested__", None)
        assert getattr(cls._load, "__rsg_untested__", None)
    assert OutputFormat("yolo_v8") is OutputFormat.YOLO_V8


@pytest.mark.untested_integration
@pytest.mark.skipif(
    not os.environ.get("RSG__MODELS__DETECTOR_WEIGHTS_PATH"), reason="needs RSG__MODELS__DETECTOR_WEIGHTS_PATH, a class map and onnxruntime/torch"
)
def test_real_detector_infers_a_dummy_frame() -> None:  # pragma: no cover
    s = Settings.load()
    det = build_detector(s)
    from rsg.core.observation import Frame

    det.detect(Frame(frame_id=1, pixels=np.zeros((720, 1280, 3), np.uint8), wall=0.0))
