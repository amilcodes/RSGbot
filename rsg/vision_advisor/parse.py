"""Strict parsing and validation of the spotter's answers. Nothing is ever invented or repaired
beyond the lossless repairs of :func:`rsg.llm.claude_code_client.repair_answer_text` (a code
fence removed, or the single JSON object cut out of surrounding prose).

* A malformed answer (not one JSON object, missing ``targets`` / ``scene``, unknown top-level
  keys) is :class:`ParseError`: the caller reports INVALID and returns **no** targets.
* A malformed *target* (unknown or unrequested class, image index out of range, coordinates
  outside that image or the frame, inside a GUI mask, a non-number, confidence outside [0, 1]
  or below the floor) is dropped and counted in ``rejected``; the other targets stand.
"""

from __future__ import annotations

import json
import math
from typing import Any, Sequence

from rsg.core.units import Facing
from rsg.perception.detector.camera import CameraModel

from .types import Answer, ImageMap, SpotGoal, SpotTarget, TargetClass, VisionFrame

TARGET_KEYS = frozenset({"cls", "subtype", "image", "x", "y", "confidence", "distance_blocks", "rationale"})
SPOT_KEYS = frozenset({"scene", "targets"})
ASSESS_KEYS = frozenset({"answer", "confidence", "rationale"})


class ParseError(ValueError):
    """The answer is not a valid spotter answer (no targets are taken from it)."""


def _load(text: str | None) -> dict[str, Any]:
    from rsg.llm.claude_code_client import repair_answer_text

    fixed, _note = repair_answer_text(text)
    if fixed is None:
        raise ParseError("empty answer")
    try:
        obj = json.loads(fixed)
    except json.JSONDecodeError as exc:
        raise ParseError(f"not JSON: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise ParseError("answer is not a JSON object")
    return obj


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def world_direction(frame: VisionFrame, x: float, y: float) -> Facing | None:
    """The absolute look direction of frame pixel (x, y), or None without the frame's facing / FOV.

    The FOV is the one attached to the view (:meth:`VisionFrame.with_view`), else the FOV the body
    stamped into the frame meta (``perception.fov_deg``); a default is never assumed (110 and 70
    differ by a factor of two in degrees per pixel at the centre)."""
    fov = frame.fov_deg
    if fov is None:
        v = (frame.meta or {}).get("perception.fov_deg")
        fov = float(v) if isinstance(v, (int, float)) else None
    if frame.facing is None or fov is None:
        return None
    w, h = frame.size
    try:
        cam = CameraModel(w, h, float(fov))
    except ValueError:
        return None
    off = cam.pixel_to_offsets(x, y, facing=frame.facing)
    if off.world_yaw is None or off.world_pitch is None:
        return None
    return Facing(off.world_yaw, max(-90.0, min(90.0, off.world_pitch)))


def parse_spot(
    text: str | None,
    goal: SpotGoal,
    views: Sequence[VisionFrame],
    maps: Sequence[ImageMap],
    *,
    min_confidence: float = 0.0,
    dedupe_frac: float = 0.02,
) -> tuple[str, list[SpotTarget], int]:
    """``(scene, targets, rejected)``; :class:`ParseError` when the answer as a whole is invalid."""
    obj = _load(text)
    extra = set(obj) - SPOT_KEYS
    if extra:
        raise ParseError(f"unexpected keys {sorted(extra)}")
    scene = obj.get("scene")
    raw = obj.get("targets")
    if not isinstance(scene, str) or not isinstance(raw, list):
        raise ParseError("'scene' must be a string and 'targets' a list")
    wanted = set(goal.classes)
    by_index = {m.index: m for m in maps}
    rejected = 0
    out: list[SpotTarget] = []
    for item in raw:
        t = _target(item, wanted, by_index, views, min_confidence)
        if t is None:
            rejected += 1
            continue
        out.append(t)
    out.sort(key=lambda t: -t.confidence)
    kept: list[SpotTarget] = []
    for t in out:
        w, _h = views[t.view].size
        near = dedupe_frac * w
        if any(k.cls is t.cls and k.view == t.view and math.hypot(k.x - t.x, k.y - t.y) <= near for k in kept):
            continue
        kept.append(t)
    if len(kept) > goal.max_targets:
        rejected += len(kept) - goal.max_targets
        kept = kept[: goal.max_targets]
    return scene.strip()[:300], kept, rejected


def _target(item: Any, wanted: set[TargetClass], by_index: dict[int, ImageMap], views: Sequence[VisionFrame], min_confidence: float) -> SpotTarget | None:
    if not isinstance(item, dict) or set(item) - TARGET_KEYS:
        return None
    try:
        cls = TargetClass(item.get("cls"))
    except ValueError:
        return None
    if cls not in wanted:
        return None
    idx = item.get("image")
    if isinstance(idx, bool) or not isinstance(idx, int) or idx not in by_index:
        return None
    m = by_index[idx]
    x, y, conf = _num(item.get("x")), _num(item.get("y")), _num(item.get("confidence"))
    if x is None or y is None or conf is None or not 0.0 <= conf <= 1.0 or conf < min_confidence:
        return None
    if not m.contains(x, y):
        return None
    if m.view >= len(views):
        return None
    frame = views[m.view]
    fx, fy = m.to_frame(x, y)
    if not frame.in_frame(fx, fy) or frame.masked(fx, fy):
        return None
    sub = item.get("subtype")
    if sub is not None and not isinstance(sub, str):
        return None
    dist_raw = item.get("distance_blocks")
    dist = _num(dist_raw) if dist_raw is not None else None
    if dist_raw is not None and (dist is None or dist < 0):
        return None
    why = item.get("rationale")
    if not isinstance(why, str):
        return None
    return SpotTarget(
        cls=cls,
        view=m.view,
        x=fx,
        y=fy,
        confidence=conf,
        rationale=" ".join(why.split())[:200],
        subtype=(sub.strip().lower()[:40] or None) if isinstance(sub, str) else None,
        distance_blocks=dist,
        world=world_direction(frame, fx, fy),
    )


def parse_assess(text: str | None) -> tuple[Answer, float, str]:
    obj = _load(text)
    if set(obj) - ASSESS_KEYS:
        raise ParseError(f"unexpected keys {sorted(set(obj) - ASSESS_KEYS)}")
    try:
        ans = Answer(obj.get("answer"))
    except ValueError as exc:
        raise ParseError("answer must be yes, no or unsure") from exc
    conf = _num(obj.get("confidence"))
    why = obj.get("rationale")
    if conf is None or not 0.0 <= conf <= 1.0 or not isinstance(why, str):
        raise ParseError("confidence must be a number in [0, 1] and rationale a string")
    return ans, conf, " ".join(why.split())[:200]


__all__ = ["ParseError", "parse_assess", "parse_spot", "world_direction"]
