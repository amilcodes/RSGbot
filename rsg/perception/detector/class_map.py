"""Class-map schema for the learned detector (shared by inference and training, M21).

A class map file (YAML or JSON, ``models.detector_class_map_path``) tells the runtime how
to read a model's outputs::

    version: 1
    game_version: "1.16.1"
    input_size: [640, 384]          # model input (w, h); frames are letterboxed into it
    output_format: yolo_v8           # (1, 4 + nc, N) cx, cy, w, h, class scores
    score_threshold: 0.35
    nms_iou: 0.5
    classes:
      - {index: 0, cls: entity.minecraft.blaze, entity: blaze}
      - {index: 1, cls: hazard.lava, hazard: lava}
      - {index: 2, cls: hitbox.dragon.head}

``cls`` is the namespaced ``Detection.cls``. ``entity`` names the entity whose height
(from facts) turns a box height into a distance. ``hazard`` maps a class onto a
``HazardKind`` so the hazard channel can use learned hazards too.
"""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.observation import HazardKind
from rsg.core.version import GAME_VERSION

CLASS_PREFIXES: tuple[str, ...] = ("entity.", "item.", "hazard.", "hitbox.", "structure.", "biome.", "block.", "eye_of_ender")
"""Allowed ``Detection.cls`` namespaces (see rsg.core.observation.Detection)."""


def validate_cls_name(cls: str) -> str:
    if cls != cls.lower() or " " in cls or not cls:
        raise ValueError(f"class name {cls!r} must be lower-case without spaces")
    if not any(cls == p or cls.startswith(p) for p in CLASS_PREFIXES):
        raise ValueError(f"class name {cls!r} must start with one of {CLASS_PREFIXES}")
    return cls


class OutputFormat(StrEnum):
    YOLO_V8 = "yolo_v8"  # (1, 4 + nc, N): cx, cy, w, h (input px), then per-class scores
    XYXY_SCORE_CLASS = "xyxy_score_class"  # (N, 6): x0, y0, x1, y1 (input px), score, class index


class ClassSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=0)
    cls: str
    entity: str | None = None  # entity name for height facts (distance from box height)
    hazard: HazardKind | None = None  # learned hazard classes also feed the hazard channel
    min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    tags: tuple[str, ...] = ()

    @field_validator("cls")
    @classmethod
    def _cls(cls, v: str) -> str:
        return validate_cls_name(v)


class ClassMap(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = 1
    game_version: str = GAME_VERSION
    input_size: tuple[int, int] = (640, 384)
    output_format: OutputFormat = OutputFormat.YOLO_V8
    score_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    nms_iou: float = Field(default=0.5, gt=0.0, le=1.0)
    input_rgb: bool = True  # model expects RGB (frames are BGR)
    classes: tuple[ClassSpec, ...]

    @field_validator("game_version")
    @classmethod
    def _gv(cls, v: str) -> str:
        if v != GAME_VERSION:
            raise ValueError(f"class map is for {v!r}, expected {GAME_VERSION!r}")
        return v

    @field_validator("input_size")
    @classmethod
    def _size(cls, v: tuple[int, int]) -> tuple[int, int]:
        if v[0] <= 0 or v[1] <= 0:
            raise ValueError("input_size must be positive")
        return v

    @model_validator(mode="after")
    def _indices(self) -> "ClassMap":
        if not self.classes:
            raise ValueError("a class map lists at least one class")
        idx = sorted(c.index for c in self.classes)
        if idx != list(range(len(idx))):
            raise ValueError(f"class indices must be unique and contiguous from 0, got {idx}")
        names = [c.cls for c in self.classes]
        if len(set(names)) != len(names):
            raise ValueError("class names must be unique")
        return self

    @property
    def num_classes(self) -> int:
        return len(self.classes)

    def by_index(self, index: int) -> ClassSpec:
        for c in self.classes:
            if c.index == index:
                return c
        raise KeyError(f"no class with index {index}")

    def by_cls(self, cls: str) -> ClassSpec | None:
        for c in self.classes:
            if c.cls == cls:
                return c
        return None

    def threshold_for(self, index: int) -> float:
        spec = self.by_index(index)
        return spec.min_score if spec.min_score is not None else self.score_threshold

    # -- io -----------------------------------------------------------------------------------
    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "ClassMap":
        return cls.model_validate(data)

    @classmethod
    def load(cls, path: Path | str) -> "ClassMap":
        p = Path(path)
        text = p.read_text(encoding="utf-8")
        data = json.loads(text) if p.suffix.lower() == ".json" else yaml.safe_load(text)
        if not isinstance(data, dict):
            raise ValueError(f"{p}: a class map is a mapping")
        return cls.from_mapping(data)

    def dump_yaml(self) -> str:
        return yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False)
