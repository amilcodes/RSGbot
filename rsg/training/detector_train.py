"""Detector training data and evaluation (Track A and B).

The detector learns from teacher-projected labels (``label_projection``) and the practice
mod's label stream (``practice_labels``), both stored with episodes as ``DetectorLabel``s.

Offline and tested here:

* :func:`split_for`: deterministic train/val split BY EPISODE (frames of one episode never
  straddle the split, so near-duplicate consecutive frames cannot leak);
* :func:`export_yolo_dataset`: a YOLO-format dataset (``images/``, ``labels/``,
  ``data.yaml``) through the shared ``ClassMap`` and ``to_yolo_line``, with label filters
  (visibility, truncation, unmapped classes). Only frames whose labels are complete
  (``EpisodeStep.labelled``) are exported; a labelled frame with zero kept boxes is a
  negative. Unlabelled frames (pose unknown, frame skipped, nothing aligned) are never
  exported as background, and a frame where a box of unknown visibility was dropped is
  skipped whole rather than exported with an object missing;
* :func:`evaluate_detections`: per-class average precision (all-point interpolation) and
  mAP at an IoU threshold, plus recall, for scoring a trained model on held-out episodes.

Not runnable here: :class:`UltralyticsDetectorTrainer` (``@placeholder``) trains and exports
ONNX through the ``ultralytics`` package (lazy import, NotConfigured when missing). The
runtime side (``rsg.perception.detector.OnnxDetector``) then loads the exported weights with
the same class map.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import placeholder, untested
from rsg.core.errors import NotConfigured
from rsg.core.provenance import Provenance
from rsg.perception.detector.boxes import iou_matrix
from rsg.perception.detector.class_map import ClassMap
from rsg.perception.detector.labels import DetectorLabel, to_yolo_line

from .episodes import EpisodeManifest, EpisodeReader, EpisodeWriter
from .label_projection import LOS_CHECKED_TAG, LabelProjector, VoxelOcclusion
from .teacher import TeacherState

COMPONENT = "training.detector"
ENABLE_HINT = "install torch and ultralytics (pip install -e '.[ml]' ultralytics) and provide base weights"

Box = tuple[float, float, float, float]


def split_for(episode_id: str, val_fraction: float, salt: str = "rsg") -> str:
    """'train' or 'val' for an episode, stable across runs and machines."""
    if not 0.0 <= val_fraction <= 1.0:
        raise ValueError("val_fraction must be in [0, 1]")
    h = int.from_bytes(hashlib.sha256(f"{salt}:{episode_id}".encode()).digest()[:8], "big")
    return "val" if (h / 2**64) < val_fraction else "train"


class YoloExportConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    val_fraction: float = Field(default=0.1, ge=0.0, le=1.0)
    salt: str = "rsg"
    min_visible_fraction: float = Field(default=0.1, ge=0.0, le=1.0)
    require_visibility: bool = True  # unknown visibility -> the whole frame is skipped (unless LOS-checked)
    drop_truncated: bool = False
    keep_negatives: bool = True  # LABELLED frames with zero kept boxes become empty label files
    min_box_px: float = Field(default=2.0, ge=0.0)


class ExportStats(BaseModel):
    model_config = ConfigDict(frozen=True)

    images: dict[str, int]
    boxes: dict[str, int]
    per_class: dict[str, int]
    dropped: dict[str, int]
    data_yaml: str


def visibility_known(label: DetectorLabel) -> bool:
    """A label's visibility is known, or it came from a line-of-sight-checked teacher."""
    return label.visible_fraction is not None or label.provenance is Provenance.STATE_LOS or LOS_CHECKED_TAG in label.tags


def _keep(label: DetectorLabel, cfg: YoloExportConfig, class_map: ClassMap, dropped: dict[str, int]) -> bool:
    def drop(reason: str) -> bool:
        dropped[reason] = dropped.get(reason, 0) + 1
        return False

    if class_map.by_cls(label.cls) is None:
        return drop("unmapped_class")
    if label.visible_fraction is not None and (label.visible_fraction <= 0.0 or label.visible_fraction < cfg.min_visible_fraction):
        return drop("occluded")
    if cfg.drop_truncated and label.truncated:
        return drop("truncated")
    x0, y0, x1, y1 = label.bbox_px
    if x1 - x0 < cfg.min_box_px or y1 - y0 < cfg.min_box_px:
        return drop("too_small")
    return True


def export_yolo_dataset(readers: Sequence[EpisodeReader], class_map: ClassMap, out_dir: Path | str, cfg: YoloExportConfig | None = None) -> ExportStats:
    """Write ``out_dir/{images,labels}/{train,val}/<episode>__<frame>.{png,txt}`` and ``data.yaml``."""
    cfg = cfg or YoloExportConfig()
    out = Path(out_dir)
    images = {"train": 0, "val": 0}
    boxes = {"train": 0, "val": 0}
    per_class: dict[str, int] = {}
    dropped: dict[str, int] = {}
    for split in ("train", "val"):
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
    for r in readers:
        split = split_for(r.episode_id, cfg.val_fraction, cfg.salt)
        labels = r.labels()
        for st in r.steps():
            if st.frame is None:
                continue
            if not st.labelled:
                dropped["unlabelled_frame"] = dropped.get("unlabelled_frame", 0) + 1
                continue
            frame_labels = labels.get(st.frame.frame_id, [])
            if cfg.require_visibility and any(not visibility_known(lb) for lb in frame_labels):
                dropped["visibility_unknown_frame"] = dropped.get("visibility_unknown_frame", 0) + 1
                continue
            keep = [lb for lb in frame_labels if _keep(lb, cfg, class_map, dropped)]
            if not keep and not cfg.keep_negatives:
                continue
            stem = f"{r.episode_id}__{st.frame.frame_id:08d}"
            shutil.copyfile(r.path / st.frame.file, out / "images" / split / f"{stem}.png")
            lines = [to_yolo_line(lb, class_map) for lb in keep]
            (out / "labels" / split / f"{stem}.txt").write_text("".join(f"{ln}\n" for ln in lines), encoding="utf-8")
            images[split] += 1
            boxes[split] += len(lines)
            for lb in keep:
                per_class[lb.cls] = per_class.get(lb.cls, 0) + 1
    data = {
        "path": str(out.resolve()),
        "train": "images/train",
        "val": "images/val",
        "nc": class_map.num_classes,
        "names": {c.index: c.cls for c in sorted(class_map.classes, key=lambda c: c.index)},
    }
    data_yaml = out / "data.yaml"
    data_yaml.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    (out / "class_map.yaml").write_text(class_map.dump_yaml(), encoding="utf-8")
    return ExportStats(images=images, boxes=boxes, per_class=per_class, dropped=dropped, data_yaml=str(data_yaml))


def project_episode_labels(
    reader: EpisodeReader,
    projector: LabelProjector,
    out_root: Path | str,
    *,
    episode_id: str | None = None,
    occlusion: Callable[[TeacherState], VoxelOcclusion | None] | None = None,
) -> tuple[EpisodeManifest, dict[str, int]]:
    """Copy an episode with detector labels projected from its stored teacher states.

    Each framed step with a teacher state is projected with that frame's own camera
    (``EpisodeReader.camera_for``) and marked ``labelled`` only when the projection is
    complete (``ProjectedFrame.labelled``); other frames stay unlabelled. ``occlusion``
    builds the solid-block set per state when one is known. Returns the new manifest and
    counts of unlabelled reasons. Used for StateBody / teacher recordings whose labels are
    "projected later".
    """
    src = reader.manifest
    states = reader.teacher_states()
    manifest = src.model_copy(update={"episode_id": episode_id or f"{src.episode_id}.labels", "n_steps": 0, "complete": False})
    reasons: dict[str, int] = {}
    with EpisodeWriter(out_root, manifest) as w:
        for st in reader.steps():
            state = states.get(st.index)
            labels: list[DetectorLabel] = []
            labelled = False
            if st.frame is not None and state is not None:
                pf = projector.project_frame(
                    state, frame_id=st.frame.frame_id, camera=reader.camera_for(st),
                    occlusion=occlusion(state) if occlusion is not None else None,
                )
                labelled = pf.labelled
                if labelled:
                    labels = list(pf.labels)
                else:
                    reasons[pf.reason or "unknown"] = reasons.get(pf.reason or "unknown", 0) + 1
            elif st.frame is not None:
                reasons["no_teacher_state"] = reasons.get("no_teacher_state", 0) + 1
            w.add_step(
                pixels=reader.frame(st) if st.frame is not None else None,
                tick=st.tick,
                wall_s=st.frame.wall_s if st.frame is not None else None,
                executed=st.executed,
                executed_by=st.executed_by,
                target=st.target,
                target_by=st.target_by,
                target_confidence=st.target_confidence,
                cursor_path=st.cursor_path,
                teacher=state,
                labels=labels,
                labelled=labelled,
                frame_id=st.frame.frame_id if st.frame is not None else None,
                vfov_deg=st.frame.vfov_deg if st.frame is not None else None,
                gui_scale=st.frame.gui_scale if st.frame is not None else None,
            )
        out = w.close()
    return out, reasons


# --- evaluation ------------------------------------------------------------------------------------------


class PredBox(BaseModel):
    model_config = ConfigDict(frozen=True)

    cls: str
    bbox: Box
    score: float = Field(ge=0.0, le=1.0)


class GtBox(BaseModel):
    model_config = ConfigDict(frozen=True)

    cls: str
    bbox: Box


class DetectionEval(BaseModel):
    model_config = ConfigDict(frozen=True)

    iou_threshold: float
    ap: dict[str, float]  # per class with at least one ground-truth box
    recall: dict[str, float]
    n_gt: dict[str, int]
    map: float | None  # mean AP over classes with ground truth


def average_precision(tp: np.ndarray, scores: np.ndarray, n_gt: int) -> float:
    """All-point interpolated AP from per-detection true-positive flags and scores."""
    if n_gt <= 0:
        raise ValueError("AP needs at least one ground-truth box")
    if tp.size == 0:
        return 0.0
    order = np.argsort(-scores, kind="stable")
    tps = tp[order].astype(np.float64)
    ctp = np.cumsum(tps)
    cfp = np.cumsum(1.0 - tps)
    recall = ctp / n_gt
    precision = ctp / np.maximum(ctp + cfp, 1e-12)
    mrec = np.concatenate([[0.0], recall, [1.0]])
    mpre = np.concatenate([[0.0], precision, [0.0]])
    for i in range(mpre.size - 2, -1, -1):
        mpre[i] = max(mpre[i], mpre[i + 1])
    idx = np.where(mrec[1:] != mrec[:-1])[0]
    return float(np.sum((mrec[idx + 1] - mrec[idx]) * mpre[idx + 1]))


def evaluate_detections(
    predictions: Mapping[Any, Sequence[PredBox]],
    ground_truth: Mapping[Any, Sequence[GtBox]],
    iou_threshold: float = 0.5,
) -> DetectionEval:
    """Greedy score-ordered matching per image and class; each ground-truth box matches once."""
    classes = sorted({g.cls for gts in ground_truth.values() for g in gts})
    ap: dict[str, float] = {}
    recall: dict[str, float] = {}
    n_gt: dict[str, int] = {}
    for cls in classes:
        tps: list[float] = []
        scores: list[float] = []
        total = 0
        matched_total = 0
        for key in dict.fromkeys([*ground_truth, *predictions]):
            gts = [g.bbox for g in ground_truth.get(key, ()) if g.cls == cls]
            preds = sorted((p for p in predictions.get(key, ()) if p.cls == cls), key=lambda p: -p.score)
            total += len(gts)
            used = np.zeros(len(gts), dtype=bool)
            ious = iou_matrix([p.bbox for p in preds], gts) if preds and gts else np.zeros((len(preds), len(gts)))
            for i, p in enumerate(preds):
                scores.append(p.score)
                if gts:
                    cand = np.where(~used, ious[i], -1.0)
                    j = int(np.argmax(cand))
                    if cand[j] >= iou_threshold:
                        used[j] = True
                        tps.append(1.0)
                        matched_total += 1
                        continue
                tps.append(0.0)
        n_gt[cls] = total
        ap[cls] = average_precision(np.asarray(tps), np.asarray(scores), total)
        recall[cls] = matched_total / total
    return DetectionEval(
        iou_threshold=iou_threshold,
        ap=ap,
        recall=recall,
        n_gt=n_gt,
        map=float(np.mean(list(ap.values()))) if ap else None,
    )


def ground_truth_from_labels(labels: Mapping[int, Sequence[DetectorLabel]], min_visible_fraction: float = 0.0) -> dict[int, list[GtBox]]:
    """Episode labels (by frame id) as evaluation ground truth."""
    return {
        fid: [GtBox(cls=lb.cls, bbox=lb.bbox_px) for lb in labs if lb.visible_fraction is None or lb.visible_fraction >= min_visible_fraction]
        for fid, labs in labels.items()
    }


# --- training (not runnable here) ---------------------------------------------------------------------------


class DetectorTrainConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    base_weights: Path | None = None  # a YOLO checkpoint to start from (user-supplied)
    epochs: int = Field(default=100, ge=1)
    batch: int = Field(default=16, ge=1)
    device: str = "0"
    project_dir: Path | None = None
    run_name: str = "rsg-detector"


@placeholder(COMPONENT, ENABLE_HINT)
class UltralyticsDetectorTrainer:
    """Trains a YOLO detector on an exported dataset and exports ONNX for the runtime."""

    def __init__(self, class_map: ClassMap, config: DetectorTrainConfig) -> None:
        if config.base_weights is None or not Path(config.base_weights).exists():
            raise NotConfigured(COMPONENT, "set DetectorTrainConfig.base_weights to an existing YOLO checkpoint")
        try:
            import ultralytics  # noqa: F401, PLC0415 - optional, heavy (pulls torch)
        except ImportError as exc:
            raise NotConfigured(COMPONENT, ENABLE_HINT, doc="docs/ENABLING.md#ml-runtimes") from exc
        self.class_map = class_map
        self.config = config

    @untested("needs ultralytics, torch and a GPU")
    def train(self, data_yaml: Path | str) -> Path:
        from ultralytics import YOLO  # noqa: PLC0415

        w, h = self.class_map.input_size
        model = YOLO(str(self.config.base_weights))
        model.train(
            data=str(data_yaml),
            epochs=self.config.epochs,
            imgsz=max(w, h),
            batch=self.config.batch,
            device=self.config.device,
            project=str(self.config.project_dir) if self.config.project_dir else None,
            name=self.config.run_name,
        )
        best = Path(model.trainer.best)
        if not best.exists():
            raise NotConfigured(COMPONENT, f"training produced no checkpoint at {best}")
        return best

    @untested("needs ultralytics and onnx export support")
    def export_onnx(self, weights: Path | str) -> Path:
        from ultralytics import YOLO  # noqa: PLC0415

        w, h = self.class_map.input_size
        out = YOLO(str(weights)).export(format="onnx", imgsz=(h, w))
        return Path(out)
