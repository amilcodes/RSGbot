"""rsg.perception.detector (M05): learned detector interface, post-processing, tracking, sources.

Modules:

    camera        perspective camera model: pixel <-> bearing, world -> pixel, distances
    boxes         IoU / NMS helpers
    entity_sizes  entity hitbox sizes from the FactBase (never literals)
    class_map     ClassMap / ClassSpec schema for learned models
    labels        DetectorLabel schema shared with rsg.training (M21) + reference projection
    postprocess   RawDetection -> Detection (bearings, distances); make_detection
    runtime       Detector protocol, OnnxDetector / TorchDetector (placeholders), pre/post-processing
    tracker       IoUTracker with ego-motion compensation
    sources       DetectionSource, HazardSource, EyeTrackSource, build_detector_sources

The ObservationSources (``sources``) are imported lazily: ``from rsg.perception.detector
import DetectionSource`` works, without importing the vision package at module import.
"""

from typing import Any

from .boxes import iou, nms
from .camera import AABB, CameraModel, ViewOffsets
from .class_map import ClassMap, ClassSpec, OutputFormat
from .entity_sizes import EntitySize, EntitySizeTable
from .labels import DetectorLabel, project_label, read_labels, to_yolo_line, write_labels
from .postprocess import DetectionPostprocessor, RawDetection, make_detection
from .runtime import Detector, OnnxDetector, TorchDetector, build_detector, detector_health
from .tracker import IoUTracker, Track, class_family, ego_shift_px

_LAZY = {
    "DetectionSource",
    "HazardSource",
    "EyeTrackSource",
    "DetectorSources",
    "DetectorSourceConfig",
    "SharedPerception",
    "build_detector_sources",
    "build_colour_book",
    "perception_detector_health",
}


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        from . import sources

        return getattr(sources, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AABB",
    "CameraModel",
    "ClassMap",
    "ClassSpec",
    "DetectionPostprocessor",
    "Detector",
    "DetectorLabel",
    "EntitySize",
    "EntitySizeTable",
    "IoUTracker",
    "OnnxDetector",
    "OutputFormat",
    "RawDetection",
    "TorchDetector",
    "Track",
    "ViewOffsets",
    "build_detector",
    "class_family",
    "detector_health",
    "ego_shift_px",
    "iou",
    "make_detection",
    "nms",
    "project_label",
    "read_labels",
    "to_yolo_line",
    "write_labels",
    *sorted(_LAZY),
]
