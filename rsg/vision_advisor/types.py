"""Value types of the vision advisor: frames sent to Claude, goals, targets, answers.

Coordinates: every :class:`SpotTarget` carries **frame pixels** (x right, y down, origin at the
top-left of the captured frame, the same pixels ``Body.aim_at_screen`` takes) and, when the
frame's facing and FOV are known, the absolute **world look direction** of that pixel (F3 yaw /
pitch through the camera model), so a skill can aim with a closed-loop ``look_to`` even after
the camera turned to another view.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
import logging
from typing import Any, Iterable, Mapping

import numpy as np

from rsg.core.units import Facing

Rect = tuple[int, int, int, int]
"""``(x, y, w, h)`` in frame pixels (the PixelView exclusion-rect convention)."""


class TargetClass(StrEnum):
    """What the spotter may report. A request names the classes it wants; nothing else is accepted."""

    TREE_TRUNK = "tree_trunk"
    STONE = "stone"
    ORE = "ore"
    GRAVEL = "gravel"
    WATER = "water"
    LAVA = "lava"
    CAVE_OPENING = "cave_opening"
    MOB = "mob"
    STRUCTURE = "structure"
    WAYPOINT = "waypoint"
    PIT = "pit"
    CLIFF_EDGE = "cliff_edge"


HAZARD_CLASSES: frozenset[TargetClass] = frozenset({TargetClass.PIT, TargetClass.CLIFF_EDGE, TargetClass.LAVA})
"""Classes a walking skill avoids (lava is both a resource and a hazard)."""

CLASS_DESCRIPTIONS: dict[TargetClass, str] = {
    TargetClass.TREE_TRUNK: "a tree trunk: the vertical column of log blocks (oak, birch, spruce, jungle, acacia or dark oak bark) under the leaves. Point at a visible bark face of the trunk, never at the leaves.",
    TargetClass.STONE: "exposed natural stone (smooth grey stone; also andesite, diorite, granite) on a hillside, cliff, cave wall or ravine wall. Not cobblestone structures.",
    TargetClass.ORE: "an ore block: stone with coloured specks. subtype = coal, iron, gold, redstone, lapis, diamond or emerald.",
    TargetClass.GRAVEL: "gravel: grey speckled loose blocks, often on beaches, river beds and cave floors.",
    TargetClass.WATER: "a water surface (river, lake, ocean, pond).",
    TargetClass.LAVA: "lava: bright orange-yellow glowing liquid, still or flowing. Point at the lava surface itself.",
    TargetClass.CAVE_OPENING: "a dark cave mouth or a hole in the ground or a hillside that leads underground.",
    TargetClass.MOB: "a living mob. subtype = its type (cow, pig, sheep, chicken, zombie, skeleton, creeper, spider, enderman, iron_golem, villager ...).",
    TargetClass.STRUCTURE: "a generated structure. subtype = village, ruined_portal, shipwreck, desert_temple, jungle_temple, igloo, buried_treasure or other.",
    TargetClass.WAYPOINT: "a point on safe walkable ground the player should walk toward to make progress on the goal (for example toward trees or a hillside seen in the distance). Prefer open flat ground; never water, lava or a drop.",
    TargetClass.PIT: "a hole, ravine or pit in the ground the player could fall into (a drop of three blocks or more).",
    TargetClass.CLIFF_EDGE: "the edge of a drop of three blocks or more (cliff, terrace, ravine rim).",
}


@dataclass(frozen=True)
class VisionFrame:
    """One captured game frame as the spotter sees it.

    ``bgr`` is the frame's pixels (H x W x 3, uint8, OpenCV order). ``masks`` are frame rects
    the spotter may never select (the hotbar / HUD strip; never the 3D view). ``facing`` and
    ``fov_deg`` are the F3 facing read from this same capture and the vertical FOV in force:
    with both, targets get absolute world look directions."""

    frame_id: int | None
    bgr: np.ndarray = field(repr=False)
    masks: tuple[Rect, ...] = ()
    facing: Facing | None = None
    fov_deg: float | None = None
    label: str = ""
    meta: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def size(self) -> tuple[int, int]:
        h, w = self.bgr.shape[:2]
        return int(w), int(h)

    def in_frame(self, x: float, y: float) -> bool:
        w, h = self.size
        return math.isfinite(x) and math.isfinite(y) and 0.0 <= x < w and 0.0 <= y < h

    def masked(self, x: float, y: float) -> bool:
        return any(rx <= x < rx + rw and ry <= y < ry + rh for rx, ry, rw, rh in self.masks)

    def with_view(self, facing: Facing | None, fov_deg: float | None, label: str = "") -> "VisionFrame":
        return VisionFrame(self.frame_id, self.bgr, self.masks, facing, fov_deg, label or self.label, self.meta)


@dataclass(frozen=True)
class ImageMap:
    """How one sent image maps back to its frame: ``frame_px = origin + image_px / scale``."""

    index: int
    view: int  # index of the VisionFrame it was cut from
    x0: float
    y0: float
    scale: float  # image pixels per frame pixel
    width: int  # image size as sent
    height: int
    zoom: bool = False

    def to_frame(self, x: float, y: float) -> tuple[float, float]:
        return self.x0 + x / self.scale, self.y0 + y / self.scale

    def contains(self, x: float, y: float) -> bool:
        return math.isfinite(x) and math.isfinite(y) and 0.0 <= x < self.width and 0.0 <= y < self.height


@dataclass(frozen=True)
class SpotGoal:
    """What to look for. ``key`` identifies the goal for caching (same frames + same key -> cached)."""

    text: str
    classes: tuple[TargetClass, ...]
    key: str = ""
    max_targets: int = 6

    def cache_key(self) -> str:
        return self.key or f"{self.text}|{','.join(c.value for c in self.classes)}|{self.max_targets}"


@dataclass(frozen=True)
class SpotTarget:
    cls: TargetClass
    view: int  # which VisionFrame the target is on
    x: float  # frame pixels of that view
    y: float
    confidence: float
    rationale: str = ""
    subtype: str | None = None
    distance_blocks: float | None = None  # the model's estimate (never trusted for a cell; only for walking leads)
    world: Facing | None = None  # absolute look direction of the pixel (None when the view's facing / FOV were unknown)

    def label(self) -> str:
        sub = f"/{self.subtype}" if self.subtype else ""
        d = f" ~{self.distance_blocks:.0f}b" if self.distance_blocks is not None else ""
        return f"{self.cls.value}{sub}@v{self.view}({self.x:.0f},{self.y:.0f}) {self.confidence:.2f}{d}"


class SpotStatus(StrEnum):
    OK = "ok"  # the model answered; targets may be empty (it saw none)
    INVALID = "invalid"  # unparseable / schema-invalid answer: no targets (never repaired)
    REFUSED = "refused"
    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"
    USAGE_LIMIT = "usage_limit"
    BUDGET = "budget"  # per-decision call budget spent: not asked
    UNAVAILABLE = "unavailable"  # no client / disabled / cooling down / realtime tier: not asked
    NO_FRAME = "no_frame"


@dataclass(frozen=True)
class SpotResult:
    status: SpotStatus
    targets: tuple[SpotTarget, ...] = ()
    scene: str = ""
    rejected: int = 0  # targets the model gave that failed validation (out of frame, masked, wrong class ...)
    frame_ids: tuple[int | None, ...] = ()
    detail: str = ""
    cached: bool = False
    latency_ms: float = 0.0
    model: str | None = None
    view_sizes: tuple[tuple[int, int], ...] = ()  # frame size of each view (for screen fractions)

    @property
    def answered(self) -> bool:
        """The model looked and answered validly (an empty target list then means it saw none)."""
        return self.status is SpotStatus.OK

    def of(self, *classes: TargetClass) -> list[SpotTarget]:
        want = set(classes)
        return [t for t in self.targets if t.cls in want]

    def summary(self, limit: int = 6) -> str:
        if not self.answered:
            return f"{self.status.value}: {self.detail}"[:200]
        if not self.targets:
            return f"none seen ({self.scene})"[:200] if self.scene else "none seen"
        return "; ".join(t.label() for t in self.targets[:limit])


class Answer(StrEnum):
    YES = "yes"
    NO = "no"
    UNSURE = "unsure"


@dataclass(frozen=True)
class Assessment:
    """A yes/no situational check. ``status`` other than OK means the model was not (validly)
    asked: the answer is then UNSURE and the caller must treat it as unknown."""

    answer: Answer
    confidence: float = 0.0
    rationale: str = ""
    status: SpotStatus = SpotStatus.OK
    detail: str = ""
    cached: bool = False

    @property
    def answered(self) -> bool:
        return self.status is SpotStatus.OK

    @property
    def yes(self) -> bool:
        return self.answered and self.answer is Answer.YES

    @property
    def no(self) -> bool:
        return self.answered and self.answer is Answer.NO


def target_field(t: Any, *names: str) -> Any:
    """The first non-None of ``names`` on a target (a mapping or an object), or None."""
    for n in names:
        if isinstance(t, Mapping):
            if n in t and t[n] is not None:
                return t[n]
        else:
            v = getattr(t, n, None)
            if v is not None:
                return v
    return None


def spotter_targets(spotter: Any) -> list[Any]:
    """The spotter's latest targets (empty when there is no spotter or it has none): anything with
    ``latest_targets()`` (or ``targets``); shared by the Commander packet and the legacy picker's SPOTTER block."""
    if spotter is None:
        return []
    try:
        fn = getattr(spotter, "latest_targets", None)
        got = fn() if callable(fn) else getattr(spotter, "targets", spotter)
        if got is None or isinstance(got, (str, bytes)):
            return []
        return list(got) if isinstance(got, Iterable) else []
    except Exception:  # noqa: BLE001 - a broken spotter is reported as "no targets"
        logging.getLogger(__name__).debug("spotter targets unavailable", exc_info=True)
        return []


__all__ = [
    "spotter_targets",
    "target_field",
    "Answer",
    "Assessment",
    "CLASS_DESCRIPTIONS",
    "HAZARD_CLASSES",
    "ImageMap",
    "Rect",
    "SpotGoal",
    "SpotResult",
    "SpotStatus",
    "SpotTarget",
    "TargetClass",
    "VisionFrame",
]
