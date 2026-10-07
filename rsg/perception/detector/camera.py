"""The client's pinhole camera model, re-exported for the perception detectors.

The model is pure geometry over :mod:`rsg.core.units` and lives in :mod:`rsg.calculators.camera`
so the eye calculators (which may not import perception) share the same definition as the
detectors, trackers and vision cues (moved 2026-10-07, docs/DECISIONS.md). Import it from either
path; there is one implementation.
"""

from __future__ import annotations

from rsg.calculators.camera import AABB, NEAR_PLANE, CameraModel, ViewOffsets, camera_basis, direction_angles

__all__ = ["AABB", "NEAR_PLANE", "CameraModel", "ViewOffsets", "camera_basis", "direction_angles"]
