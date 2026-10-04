"""Post-processing into ``Detection``: bearings from FOV and frame geometry, distances from facts.

:func:`make_detection` is the single place a pixel box becomes a ``Detection``: bearing
of a reference point (default: box centre) through :class:`CameraModel` (perspective,
vertical FOV), the absolute F3 yaw when the camera facing is known, and the tag
``pitch_assumed_level`` when the camera pitch was unknown.

:class:`DetectionPostprocessor` turns a learned detector's :class:`RawDetection`s into
Detections: per-class score thresholds and NMS from the :class:`ClassMap`, bearing via the
camera, and distance from the box's angular height and the entity height FACT named by
the class spec (``None`` when the fact is missing or the box is cut by the frame edge).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from rsg.core.observation import Detection
from rsg.core.units import Facing

from .boxes import Box, clip_box, nms
from .camera import CameraModel
from .class_map import ClassMap
from .entity_sizes import EntitySizeTable

LEVEL_TAG = "pitch_assumed_level"
LEARNED_TAG = "learned"


@dataclass(frozen=True, slots=True)
class RawDetection:
    """One model output box in FRAME pixels (after undoing the letterbox)."""

    bbox: Box
    score: float
    class_index: int


def make_detection(
    cls: str,
    bbox: Box,
    camera: CameraModel | None,
    facing: Facing | None,
    *,
    confidence: float,
    distance: float | None = None,
    tags: tuple[str, ...] = (),
    point: tuple[float, float] | None = None,
) -> Detection:
    """Detection with bearings from the camera model (``point`` defaults to the box centre)."""
    x0, y0, x1, y1 = bbox
    u, v = point if point is not None else ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    yaw_off = pitch_off = world_yaw = None
    extra: tuple[str, ...] = ()
    if camera is not None:
        off = camera.pixel_to_offsets(u, v, facing)
        yaw_off, pitch_off, world_yaw = off.yaw_offset_deg, off.pitch_offset_deg, off.world_yaw
        if off.assumed_level:
            extra = (LEVEL_TAG,)
    return Detection(
        cls=cls,
        bbox_px=(int(math.floor(x0)), int(math.floor(y0)), int(math.ceil(x1)), int(math.ceil(y1))),
        center_px=(float(u), float(v)),
        yaw_offset_deg=yaw_off,
        pitch_offset_deg=pitch_off,
        world_yaw=world_yaw,
        distance_est=distance,
        confidence=max(0.0, min(1.0, float(confidence))),
        tags=tuple(dict.fromkeys((*tags, *extra))),
    )


class DetectionPostprocessor:
    """RawDetection -> Detection for one class map."""

    def __init__(self, class_map: ClassMap, sizes: EntitySizeTable | None = None) -> None:
        self.class_map = class_map
        self.sizes = sizes

    def __call__(
        self, raw: Sequence[RawDetection], frame_size: tuple[int, int], camera: CameraModel | None, facing: Facing | None
    ) -> list[Detection]:
        w, h = frame_size
        kept: list[RawDetection] = []
        for r in raw:
            if r.class_index < 0 or r.class_index >= self.class_map.num_classes:
                continue
            if r.score < self.class_map.threshold_for(r.class_index):
                continue
            b = clip_box(r.bbox, w, h)
            if b is None:
                continue
            kept.append(RawDetection(b, r.score, r.class_index))
        out: list[Detection] = []
        by_cls: dict[int, list[RawDetection]] = {}
        for r in kept:
            by_cls.setdefault(r.class_index, []).append(r)
        for idx, group in sorted(by_cls.items()):
            spec = self.class_map.by_index(idx)
            keep = nms([g.bbox for g in group], [g.score for g in group], self.class_map.nms_iou)
            for k in keep:
                r = group[k]
                dist = None
                touches_edge = r.bbox[1] <= 0.5 or r.bbox[3] >= h - 0.5
                if spec.entity and self.sizes is not None and camera is not None and not touches_edge:
                    height = self.sizes.height(spec.entity)
                    if height is not None:
                        cx = (r.bbox[0] + r.bbox[2]) / 2.0
                        dist = camera.distance_from_vertical_extent(cx, r.bbox[1], r.bbox[3], height, facing)
                out.append(
                    make_detection(
                        spec.cls, r.bbox, camera, facing, confidence=r.score, distance=dist, tags=(LEARNED_TAG, *spec.tags)
                    )
                )
        return out
