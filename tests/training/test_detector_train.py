"""Detector data export (YOLO, split by episode) and AP / mAP evaluation."""

import importlib.util

import numpy as np
import pytest
import yaml

from rsg.core.errors import NotConfigured
from rsg.core.provenance import Provenance
from rsg.perception.detector.class_map import ClassMap
from rsg.perception.detector.labels import DetectorLabel
from rsg.training.detector_train import (
    DetectorTrainConfig,
    GtBox,
    PredBox,
    UltralyticsDetectorTrainer,
    YoloExportConfig,
    average_precision,
    evaluate_detections,
    export_yolo_dataset,
    ground_truth_from_labels,
    project_episode_labels,
    split_for,
)
from rsg.training.episodes import EpisodeReader, EpisodeSource, EpisodeWriter
from rsg.training.testing import make_manifest

W, H = 64, 36
CMAP = ClassMap.from_mapping(
    {"classes": [{"index": 0, "cls": "entity.minecraft.blaze", "entity": "blaze"}, {"index": 1, "cls": "hazard.lava", "hazard": "lava"}]}
)


def _lab(fid: int, cls: str = "entity.minecraft.blaze", vis: float | None = 1.0, box=(8, 4, 24, 20), truncated=False,
         prov: Provenance = Provenance.PRIVILEGED, tags: tuple[str, ...] = ()) -> DetectorLabel:
    return DetectorLabel(frame_id=fid, cls=cls, bbox_px=box, image_size=(W, H), provenance=prov, visible_fraction=vis, truncated=truncated, tags=tags)


def _episode(root, eid: str) -> EpisodeReader:
    with EpisodeWriter(root, make_manifest(eid, source=EpisodeSource.PRACTICE_LABELS, width=W, height=H)) as w:
        # visibility unknown but from a line-of-sight-restricted teacher: kept
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8), labels=[_lab(0), _lab(0, "hazard.lava", None, prov=Provenance.STATE_LOS), _lab(0, "entity.minecraft.ghast")])
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8), labels=[_lab(1, vis=0.01), _lab(1, truncated=True)])
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8), labelled=True)  # labelled, nothing there: a negative
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8))  # never labelled (pose unknown, nothing aligned ...): not a negative
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8), labels=[_lab(4), _lab(4, vis=None)])  # a box of unknown visibility
        w.add_step()  # no frame
    return EpisodeReader(root / eid)


def test_split_is_stable_and_proportional():
    assert split_for("ep-1", 0.0) == "train" and split_for("ep-1", 1.0) == "val"
    assert split_for("ep-1", 0.3) == split_for("ep-1", 0.3)
    vals = sum(split_for(f"ep-{i}", 0.2) == "val" for i in range(5000))
    assert vals / 5000 == pytest.approx(0.2, abs=0.02)
    assert split_for("ep-1", 0.5, salt="a") in ("train", "val")
    with pytest.raises(ValueError):
        split_for("x", 1.5)


def test_export_yolo_dataset(tmp_path):
    readers = [_episode(tmp_path / "eps", f"ep-{i}") for i in range(6)]
    out = tmp_path / "yolo"
    stats = export_yolo_dataset(readers, CMAP, out, YoloExportConfig(val_fraction=0.5, drop_truncated=True))
    assert stats.images["train"] + stats.images["val"] == 18  # 3 labelled, usable frames per episode
    assert stats.per_class == {"entity.minecraft.blaze": 6, "hazard.lava": 6}
    assert stats.dropped == {"unmapped_class": 6, "occluded": 6, "truncated": 6, "unlabelled_frame": 6, "visibility_unknown_frame": 6}
    data = yaml.safe_load((out / "data.yaml").read_text())
    assert data["nc"] == 2 and data["names"] == {0: "entity.minecraft.blaze", 1: "hazard.lava"}
    assert ClassMap.load(out / "class_map.yaml") == CMAP
    for r in readers:  # every frame of an episode lands in one split
        split = split_for(r.episode_id, 0.5)
        names = sorted(p.name for p in (out / "labels" / split).glob(f"{r.episode_id}__*.txt"))
        assert names == [f"{r.episode_id}__{i:08d}.txt" for i in range(3)]
        lines = (out / "labels" / split / f"{r.episode_id}__00000000.txt").read_text().splitlines()
        assert lines[0] == "0 0.250000 0.333333 0.250000 0.444444" and lines[1].startswith("1 ")
        assert (out / "labels" / split / f"{r.episode_id}__00000002.txt").read_text() == ""
        assert (out / "images" / split / f"{r.episode_id}__00000002.png").exists()
    no_neg = export_yolo_dataset(readers[:1], CMAP, tmp_path / "yolo2", YoloExportConfig(keep_negatives=False, min_visible_fraction=0.0))
    assert no_neg.images["train"] + no_neg.images["val"] == 2
    lax = export_yolo_dataset(readers[:1], CMAP, tmp_path / "yolo3", YoloExportConfig(require_visibility=False))
    assert lax.images["train"] + lax.images["val"] == 4  # the unknown-visibility frame too; never the unlabelled one


def test_unlabelled_frames_never_become_negatives(tmp_path):
    with EpisodeWriter(tmp_path, make_manifest("unl", source=EpisodeSource.PRACTICE_LABELS, width=W, height=H)) as w:
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8))
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8))
    r = EpisodeReader(tmp_path / "unl")
    assert r.labelled_frames() == frozenset()
    stats = export_yolo_dataset([r], CMAP, tmp_path / "y")
    assert stats.images == {"train": 0, "val": 0} and stats.dropped == {"unlabelled_frame": 2}


def test_average_precision_known_values():
    tp = np.array([1.0, 0.0, 1.0])
    scores = np.array([0.9, 0.8, 0.7])
    assert average_precision(tp, scores, 2) == pytest.approx(0.5 * 1.0 + 0.5 * (2 / 3))
    assert average_precision(np.array([1.0, 1.0]), np.array([0.5, 0.6]), 2) == pytest.approx(1.0)
    assert average_precision(np.array([]), np.array([]), 3) == 0.0
    assert average_precision(np.array([1.0]), np.array([0.9]), 4) == pytest.approx(0.25)
    with pytest.raises(ValueError):
        average_precision(tp, scores, 0)


def test_evaluate_detections():
    gt = {
        "f1": [GtBox(cls="a", bbox=(0, 0, 10, 10)), GtBox(cls="b", bbox=(20, 20, 30, 30))],
        "f2": [GtBox(cls="a", bbox=(50, 50, 60, 60))],
    }
    perfect = {k: [PredBox(cls=g.cls, bbox=g.bbox, score=0.9) for g in v] for k, v in gt.items()}
    ev = evaluate_detections(perfect, gt)
    assert ev.map == pytest.approx(1.0) and ev.recall == {"a": 1.0, "b": 1.0} and ev.n_gt == {"a": 2, "b": 1}
    noisy = {
        "f1": [PredBox(cls="a", bbox=(0, 0, 10, 10), score=0.9), PredBox(cls="a", bbox=(1, 1, 10, 10), score=0.95)],  # duplicate
        "f2": [PredBox(cls="a", bbox=(52, 52, 62, 62), score=0.5)],  # IoU 0.47: a miss at 0.5
        "f3": [PredBox(cls="b", bbox=(0, 0, 5, 5), score=0.99)],  # false positive on an image without ground truth
    }
    ev2 = evaluate_detections(noisy, gt, iou_threshold=0.5)
    assert ev2.recall["a"] == 0.5 and ev2.recall["b"] == 0.0 and ev2.ap["b"] == 0.0
    assert ev2.ap["a"] == pytest.approx(0.5)
    assert evaluate_detections(noisy, gt, iou_threshold=0.4).recall["a"] == 1.0
    assert evaluate_detections({}, {}).map is None


def test_ground_truth_from_labels():
    labs = {0: [_lab(0), _lab(0, vis=0.05)], 1: [_lab(1, vis=None)]}
    gt = ground_truth_from_labels(labs, min_visible_fraction=0.1)
    assert [len(gt[0]), len(gt[1])] == [1, 1] and gt[0][0].bbox == (8, 4, 24, 20)


def test_trainer_placeholder_fails_closed(tmp_path):
    with pytest.raises(NotConfigured):
        UltralyticsDetectorTrainer(CMAP, DetectorTrainConfig())
    base = tmp_path / "yolov8n.pt"
    base.write_bytes(b"x")
    if importlib.util.find_spec("ultralytics") is None:
        with pytest.raises(NotConfigured):
            UltralyticsDetectorTrainer(CMAP, DetectorTrainConfig(base_weights=base))


def test_project_episode_labels_marks_only_complete_frames(tmp_path):
    from rsg.training.episodes import SegmentSpan, SegmentTag
    from rsg.training.label_projection import LabelProjector, VoxelOcclusion
    from rsg.training.teacher import TeacherEntity, TeacherState

    blaze = TeacherEntity(ref="b", type_id="minecraft:blaze", pos=(0.0, 64.0, 4.0), aabb=(-0.3, 64.0, 3.7, 0.3, 65.8, 4.3))
    seen = TeacherState(provenance=Provenance.PRIVILEGED, eye=(0.0, 65.0, 0.0), facing=(0.0, 0.0), entities=(blaze,))
    m = make_manifest("raw", source=EpisodeSource.TEACHER_LOS, width=W, height=H, segments=(SegmentSpan(tag=SegmentTag.FORTRESS, start_step=0, end_step=3),))
    with EpisodeWriter(tmp_path / "raw", m) as w:
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8), teacher=seen)
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8), teacher=seen.model_copy(update={"eye": None}))  # pose unknown
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8))  # no teacher state
    reader = EpisodeReader(tmp_path / "raw" / "raw")
    proj = LabelProjector(reader.camera_for(0))
    out, reasons = project_episode_labels(reader, proj, tmp_path / "lab", occlusion=lambda s: VoxelOcclusion([]))
    assert out.episode_id == "raw.labels" and out.segments == m.segments and out.n_steps == 3
    r = EpisodeReader(tmp_path / "lab" / "raw.labels")
    assert r.validate() == [] and r.labelled_frames() == frozenset({0})
    assert [lb.cls for lb in r.labels()[0]] == ["entity.minecraft.blaze"]
    assert reasons == {"pose_unknown": 1, "no_teacher_state": 1}
    _, no_occ = project_episode_labels(reader, proj, tmp_path / "lab2")  # no occlusion: visibility unknown
    assert no_occ["visibility_unknown"] == 1
