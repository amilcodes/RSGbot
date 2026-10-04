"""``DetectorLabel``: the 2D training-label schema shared with the training module (M21).

Labels are produced OFFLINE by projecting privileged teacher knowledge (entity and block
positions from the StateBody / practice mod) onto recorded frames with the same camera
model the runtime uses (:class:`rsg.perception.detector.camera.CameraModel`). They are
training data only: a label's provenance is a teacher provenance (PRIVILEGED, STATE_LOS
or SIM) and it never enters a WorldView.

:func:`project_label` is the reference projection (M21's ``label_projection.py`` builds
on it); :func:`to_yolo_line` / :func:`read_labels` / :func:`write_labels` give a stable
on-disk format (JSON Lines, plus YOLO text export through a :class:`ClassMap`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.provenance import Provenance
from rsg.core.units import Facing, Vec3

from .camera import AABB, CameraModel
from .class_map import ClassMap, validate_cls_name

TEACHER_PROVENANCES: frozenset[Provenance] = frozenset({Provenance.PRIVILEGED, Provenance.STATE_LOS, Provenance.SIM})


class DetectorLabel(BaseModel):
    """One 2D box label on one recorded frame."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    frame_id: int
    cls: str
    bbox_px: tuple[float, float, float, float]  # x0, y0, x1, y1 (continuous pixels, clipped to the image)
    image_size: tuple[int, int]  # (w, h) of the recorded frame
    provenance: Provenance
    visible_fraction: float | None = Field(default=None, ge=0.0, le=1.0)  # 1 - occlusion, when the teacher knows it
    truncated: bool = False  # cut by the image border or the near plane
    distance: float | None = Field(default=None, ge=0.0)  # camera-to-centre distance (blocks)
    entity_ref: str | None = None  # opaque teacher id (training only; never a run-time input)
    vfov_deg: float | None = None  # camera intrinsics used for the projection
    tags: tuple[str, ...] = ()

    @field_validator("cls")
    @classmethod
    def _cls(cls, v: str) -> str:
        return validate_cls_name(v)

    @field_validator("provenance")
    @classmethod
    def _prov(cls, v: Provenance) -> Provenance:
        if v not in TEACHER_PROVENANCES:
            raise ValueError(f"detector labels come from a teacher ({sorted(p.value for p in TEACHER_PROVENANCES)}), not {v.value!r}")
        return v

    @model_validator(mode="after")
    def _geometry(self) -> "DetectorLabel":
        w, h = self.image_size
        x0, y0, x1, y1 = self.bbox_px
        if w <= 0 or h <= 0:
            raise ValueError("image_size must be positive")
        if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
            raise ValueError(f"bbox {self.bbox_px} must be a non-empty box inside the {w}x{h} image")
        return self

    def normalized_xywh(self) -> tuple[float, float, float, float]:
        """YOLO-style (cx, cy, w, h) normalised to [0, 1]."""
        w, h = self.image_size
        x0, y0, x1, y1 = self.bbox_px
        return ((x0 + x1) / 2 / w, (y0 + y1) / 2 / h, (x1 - x0) / w, (y1 - y0) / h)


def project_label(
    camera: CameraModel,
    eye: Vec3,
    facing: Facing,
    box: AABB,
    *,
    frame_id: int,
    cls: str,
    provenance: Provenance,
    min_size_px: float = 2.0,
    visible_fraction: float | None = None,
    entity_ref: str | None = None,
    tags: tuple[str, ...] = (),
) -> DetectorLabel | None:
    """Project a world AABB through the camera into a label; None if off-screen or too small."""
    proj = camera.project_aabb(eye, facing, box)
    if proj is None:
        return None
    (x0, y0, x1, y1), truncated = proj
    if x1 - x0 < min_size_px or y1 - y0 < min_size_px:
        return None
    return DetectorLabel(
        frame_id=frame_id,
        cls=cls,
        bbox_px=(x0, y0, x1, y1),
        image_size=(camera.width, camera.height),
        provenance=provenance,
        visible_fraction=visible_fraction,
        truncated=truncated,
        distance=eye.distance(box.center()),
        entity_ref=entity_ref,
        vfov_deg=camera.vfov_deg,
        tags=tags,
    )


def to_yolo_line(label: DetectorLabel, class_map: ClassMap) -> str:
    """``"<index> cx cy w h"`` with normalised coordinates; KeyError if the class is not mapped."""
    spec = class_map.by_cls(label.cls)
    if spec is None:
        raise KeyError(f"class {label.cls!r} is not in the class map")
    cx, cy, w, h = label.normalized_xywh()
    return f"{spec.index} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}"


def write_labels(path: Path | str, labels: Iterable[DetectorLabel]) -> int:
    """Write labels as JSON Lines; returns the count written."""
    n = 0
    with Path(path).open("w", encoding="utf-8") as fh:
        for lab in labels:
            fh.write(json.dumps(lab.model_dump(mode="json"), sort_keys=True) + "\n")
            n += 1
    return n


def read_labels(path: Path | str) -> list[DetectorLabel]:
    out: list[DetectorLabel] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(DetectorLabel.model_validate(json.loads(line)))
    return out
