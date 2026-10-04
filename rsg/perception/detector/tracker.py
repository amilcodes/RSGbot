"""IoU tracker: stable ``track_id``s for detections across frames.

Per class FAMILY, each frame's boxes are matched to live tracks by IoU against the tracks'
PREDICTED boxes (constant pixel velocity, plus the ego-motion shift when the camera turned
between frames), greedily from the highest IoU down, subject to ``iou_threshold``. When
IoU fails (small or fast boxes), a centre-distance fallback matches within
``max_center_jump`` box diagonals of the prediction. Unmatched detections open new
tracks; tracks unseen for more than ``max_age`` frames are dropped. Detections without a
bbox pass through untracked.

Class families: the classical classifier can flip between a generic and a specific class
for the same entity as its aspect crosses a band edge (``hitbox.entity`` <->
``entity.minecraft.enderman``; ``hitbox.head`` <-> ``hitbox.head.enderman``). Matching
therefore runs within a family (:func:`class_family`), where a generic class is compatible
with any specific one but two different specific classes never match. A track keeps the
most specific class it has seen.

Ego-motion: turning the camera by (d_yaw, d_pitch) shifts static content on screen by about
``(-f tan d_yaw, -f tan d_pitch)`` pixels; :func:`ego_shift_px` computes it from two
facings. Track velocities are kept in camera-stabilised terms (the shift is removed before
the velocity update), and unmatched tracks are carried along with the shift, so tracks
survive look-around sweeps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

from rsg.core.observation import Detection
from rsg.core.units import Facing, yaw_delta

from .boxes import Box, iou_matrix
from .camera import CameraModel


@dataclass
class Track:
    track_id: int
    cls: str
    box: Box  # in the latest frame's screen coordinates
    velocity: tuple[float, float] = (0.0, 0.0)  # px per frame, camera-stabilised
    hits: int = 1
    misses: int = 0
    last_frame: int | None = None

    def predicted(self, shift: tuple[float, float]) -> Box:
        dx = self.velocity[0] + shift[0]
        dy = self.velocity[1] + shift[1]
        b = self.box
        return (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy)


def ego_shift_px(camera: CameraModel, prev: Facing | None, cur: Facing | None) -> tuple[float, float]:
    """Screen shift of static content when the camera turns from ``prev`` to ``cur``."""
    if prev is None or cur is None:
        return 0.0, 0.0
    f = camera.focal_px
    dyaw = math.radians(yaw_delta(prev.yaw, cur.yaw))
    dpitch = math.radians(cur.pitch - prev.pitch)
    return -f * math.tan(dyaw), -f * math.tan(dpitch)


GENERIC_CLASSES = frozenset({"hitbox.entity", "hitbox.head"})


def class_family(cls: str) -> str:
    """Matching family of a detection class (generic and specific entity classes share one)."""
    if cls == "hitbox.entity" or cls.startswith("entity.minecraft."):
        return "entity"
    if cls == "hitbox.head" or cls.startswith("hitbox.head."):
        return "head"
    return cls


def compatible(track_cls: str, det_cls: str) -> bool:
    """Same class, or one of the two is the family's generic class."""
    return track_cls == det_cls or track_cls in GENERIC_CLASSES or det_cls in GENERIC_CLASSES


def _center(b: Box) -> tuple[float, float]:
    return (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0


@dataclass
class IoUTracker:
    iou_threshold: float = 0.3
    max_age: int = 10
    min_hits: int = 2  # a track is "confirmed" after this many hits
    max_center_jump: float = 0.75  # in predicted-box diagonals, for the fallback match
    velocity_alpha: float = 0.5
    _tracks: list[Track] = field(default_factory=list)
    _next_id: int = 1

    @property
    def tracks(self) -> tuple[Track, ...]:
        return tuple(self._tracks)

    def reset(self) -> None:
        self._tracks.clear()

    def confirmed(self, track_id: int) -> bool:
        return any(t.track_id == track_id and t.hits >= self.min_hits for t in self._tracks)

    def update(
        self, detections: Sequence[Detection], frame_id: int | None = None, shift: tuple[float, float] = (0.0, 0.0)
    ) -> list[Detection]:
        """Assign track ids; returns the detections in input order with ``track_id`` set."""
        out: list[Detection] = list(detections)
        seen: set[int] = set()
        by_fam: dict[str, list[int]] = {}
        for i, d in enumerate(detections):
            if d.bbox_px is not None:
                by_fam.setdefault(class_family(d.cls), []).append(i)

        for fam, idxs in by_fam.items():
            tracks = [t for t in self._tracks if class_family(t.cls) == fam]
            boxes: list[Box] = []
            for i in idxs:
                bb = detections[i].bbox_px
                assert bb is not None
                boxes.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])))
            pred = [t.predicted(shift) for t in tracks]
            allowed = [[compatible(t.cls, detections[i].cls) for t in tracks] for i in idxs]
            match = self._match(boxes, pred, allowed)
            for a, i in enumerate(idxs):
                b = match.get(a)
                cls = detections[i].cls
                if b is None:
                    t = Track(track_id=self._next_id, cls=cls, box=boxes[a], last_frame=frame_id)
                    self._next_id += 1
                    self._tracks.append(t)
                else:
                    t = tracks[b]
                    self._assign(t, boxes[a], frame_id, shift)
                    if cls not in GENERIC_CLASSES:
                        t.cls = cls  # keep the most specific class seen
                seen.add(t.track_id)
                out[i] = detections[i].model_copy(update={"track_id": t.track_id})

        survivors: list[Track] = []
        for t in self._tracks:
            if t.track_id in seen:
                survivors.append(t)
                continue
            t.misses += 1
            if t.misses > self.max_age:
                continue
            dx, dy = t.velocity[0] + shift[0], t.velocity[1] + shift[1]
            t.box = (t.box[0] + dx, t.box[1] + dy, t.box[2] + dx, t.box[3] + dy)
            survivors.append(t)
        self._tracks = survivors
        return out

    def _match(self, boxes: list[Box], pred: list[Box], allowed: list[list[bool]] | None = None) -> dict[int, int]:
        """detection index -> track index (greedy IoU, then centre-distance fallback)."""
        result: dict[int, int] = {}
        if not boxes or not pred:
            return result
        ok = allowed if allowed is not None else [[True] * len(pred) for _ in boxes]
        m = iou_matrix(boxes, pred)
        pairs = sorted(((float(m[a, b]), a, b) for a in range(len(boxes)) for b in range(len(pred)) if ok[a][b]), reverse=True)
        used_t: set[int] = set()
        for score, a, b in pairs:
            if score < self.iou_threshold:
                break
            if a in result or b in used_t:
                continue
            result[a] = b
            used_t.add(b)
        for a in range(len(boxes)):
            if a in result:
                continue
            ca = _center(boxes[a])
            best, best_d = None, math.inf
            for b, p in enumerate(pred):
                if b in used_t or not ok[a][b]:
                    continue
                cb = _center(p)
                diag = math.hypot(p[2] - p[0], p[3] - p[1])
                d = math.hypot(ca[0] - cb[0], ca[1] - cb[1])
                if d <= self.max_center_jump * max(diag, 1.0) and d < best_d:
                    best, best_d = b, d
            if best is not None:
                result[a] = best
                used_t.add(best)
        return result

    def _assign(self, t: Track, box: Box, frame_id: int | None, shift: tuple[float, float]) -> None:
        old_c = _center(t.box)
        new_c = _center(box)
        # Missed frames already carried the box along (velocity + shift), so the residual
        # displacement corrects the velocity estimate for one step.
        resid = (new_c[0] - old_c[0] - shift[0] - t.velocity[0], new_c[1] - old_c[1] - shift[1] - t.velocity[1])
        a = self.velocity_alpha
        t.velocity = (t.velocity[0] + a * resid[0], t.velocity[1] + a * resid[1])
        t.box = box
        t.hits += 1
        t.misses = 0
        t.last_frame = frame_id
