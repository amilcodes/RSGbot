"""Axis-aligned 2D box helpers (x0, y0, x1, y1) in frame pixels: IoU, NMS, clipping."""

from __future__ import annotations

from typing import Sequence

import numpy as np

Box = tuple[float, float, float, float]


def box_area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def iou(a: Box, b: Box) -> float:
    """Intersection over union of two boxes; 0 for disjoint or degenerate boxes."""
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    union = box_area(a) + box_area(b) - inter
    return inter / union if union > 0 else 0.0


def iou_matrix(a: Sequence[Box], b: Sequence[Box]) -> np.ndarray:
    """|a| x |b| IoU matrix (vectorised)."""
    if not a or not b:
        return np.zeros((len(a), len(b)), dtype=np.float64)
    A = np.asarray(a, dtype=np.float64)[:, None, :]
    B = np.asarray(b, dtype=np.float64)[None, :, :]
    ix0 = np.maximum(A[..., 0], B[..., 0])
    iy0 = np.maximum(A[..., 1], B[..., 1])
    ix1 = np.minimum(A[..., 2], B[..., 2])
    iy1 = np.minimum(A[..., 3], B[..., 3])
    inter = np.clip(ix1 - ix0, 0, None) * np.clip(iy1 - iy0, 0, None)
    area_a = np.clip(A[..., 2] - A[..., 0], 0, None) * np.clip(A[..., 3] - A[..., 1], 0, None)
    area_b = np.clip(B[..., 2] - B[..., 0], 0, None) * np.clip(B[..., 3] - B[..., 1], 0, None)
    union = area_a + area_b - inter
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(union > 0, inter / union, 0.0)
    return out


def nms(boxes: Sequence[Box], scores: Sequence[float], iou_threshold: float) -> list[int]:
    """Greedy non-maximum suppression; returns kept indices in descending score order."""
    order = sorted(range(len(boxes)), key=lambda i: -scores[i])
    keep: list[int] = []
    for i in order:
        if all(iou(boxes[i], boxes[k]) < iou_threshold for k in keep):
            keep.append(i)
    return keep


def clip_box(b: Box, width: int, height: int) -> Box | None:
    x0, y0 = max(0.0, b[0]), max(0.0, b[1])
    x1, y1 = min(float(width), b[2]), min(float(height), b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def int_box(b: Box) -> tuple[int, int, int, int]:
    """Integer pixel box (floor of the low corner, ceil of the high corner)."""
    return int(np.floor(b[0])), int(np.floor(b[1])), int(np.ceil(b[2])), int(np.ceil(b[3]))


def box_center(b: Box) -> tuple[float, float]:
    return (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
