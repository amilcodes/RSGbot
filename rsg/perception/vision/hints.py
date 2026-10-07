"""View hints: what a scene detector needs to know about the camera besides the pixels.

An ObservationSource receives only ``(frame, stamp)``. Bearings need the FOV in force,
absolute bearings need the camera facing, ground distances need the camera pitch and the
player's eye height, and hitbox / structure detectors behave differently per dimension.
The pixel body (M07) supplies these through a :data:`HintProvider` (for example from the
latest F3 reading and the FOV it set itself); without one they come from documented
``Frame.meta`` keys, and anything missing stays ``None`` (the detectors then report
relative bearings only, or UNKNOWN distances; they never guess).

The FOV in particular must come per frame from the body (it switches between
``client.fov_normal`` and ``client.fov_alignment``): a FOV that only comes from a
configured default is flagged ``fov_assumed`` and every detection carries the tag
``fov_assumed``, because a wrong FOV silently scales every bearing.

``Frame.meta`` keys read by :func:`hints_from_frame`:

    perception.fov_deg        float   effective vertical FOV in force for this frame
    perception.facing         Facing | (yaw, pitch)   camera facing (F3 convention)
    perception.position       Vec3 | (x, y, z)        player FEET position (F3 XYZ)
    perception.dimension      Dimension | str
    perception.hitboxes_on    bool    F3+B hitboxes are toggled on
    perception.scene_visible  bool    False while a GUI screen covers the 3D view
    perception.exclude_rects  [(x, y, w, h), ...]  overlay regions to ignore (F3 text, HUD, chat)
    perception.sneaking       bool    the body holds the sneak key (camera at the sneaking eye height)
    perception.debug_screen   bool    the F3 debug screen is shown (the axis gizmo replaces the crosshair)
    perception.lava_cells     [(x, y, z), ...]  lava cells read on the F3 "Targeted Fluid" line this visit
                              (exact; set only while the facing is valid and the player is still)
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable

from rsg.core.observation import Frame
from rsg.core.units import Dimension, Facing, Vec3

Rect = tuple[int, int, int, int]  # x, y, w, h in frame pixels

META_FOV = "perception.fov_deg"
META_FACING = "perception.facing"
META_POSITION = "perception.position"
META_DIMENSION = "perception.dimension"
META_HITBOXES = "perception.hitboxes_on"
META_SCENE_VISIBLE = "perception.scene_visible"
META_EXCLUDE = "perception.exclude_rects"
META_SNEAKING = "perception.sneaking"
META_DEBUG_SCREEN = "perception.debug_screen"
META_LAVA_CELLS = "perception.lava_cells"


@dataclass(frozen=True)
class ViewHints:
    """Per-frame camera context for scene detectors. ``None`` means unknown."""

    fov_deg: float | None = None
    facing: Facing | None = None
    position: Vec3 | None = None  # feet, as F3 XYZ
    dimension: Dimension | None = None
    gui_scale: int | None = None
    hitboxes_on: bool | None = None
    scene_visible: bool | None = None
    exclude_rects: tuple[Rect, ...] = field(default_factory=tuple)
    sneaking: bool | None = None  # None: unknown -> hazard distances use the smaller (sneaking) eye height
    debug_screen: bool | None = None  # None: unknown -> the F3 axis gizmo region is masked for coloured lines
    fov_assumed: bool = False  # True when fov_deg is a configured default, not a per-frame value
    lava_cells: tuple[tuple[int, int, int], ...] = ()  # F3-verified lava cells (targeted fluid), most recent first

    def with_(self, **kw: Any) -> "ViewHints":
        return replace(self, **kw)

    def eye_position(self, eye_height: float | None) -> Vec3 | None:
        if self.position is None or eye_height is None:
            return None
        return Vec3(self.position.x, self.position.y + eye_height, self.position.z)


HintProvider = Callable[[Frame | None], ViewHints]


def _facing(v: Any) -> Facing | None:
    if v is None or isinstance(v, Facing):
        return v
    if isinstance(v, (tuple, list)) and len(v) == 2:
        return Facing(float(v[0]), float(v[1]))
    raise TypeError(f"{META_FACING} must be a Facing or (yaw, pitch), got {type(v).__name__}")


def _vec(v: Any) -> Vec3 | None:
    if v is None or isinstance(v, Vec3):
        return v
    if isinstance(v, (tuple, list)) and len(v) == 3:
        return Vec3(float(v[0]), float(v[1]), float(v[2]))
    raise TypeError(f"{META_POSITION} must be a Vec3 or (x, y, z), got {type(v).__name__}")


def _dim(v: Any) -> Dimension | None:
    if v is None or isinstance(v, Dimension):
        return v
    return Dimension(str(v))


def _cell(v: Any) -> tuple[int, int, int]:
    if hasattr(v, "x") and hasattr(v, "y") and hasattr(v, "z"):
        return (int(v.x), int(v.y), int(v.z))
    if isinstance(v, (tuple, list)) and len(v) == 3:
        return (int(v[0]), int(v[1]), int(v[2]))
    raise TypeError(f"{META_LAVA_CELLS} entries must be a block position or (x, y, z), got {type(v).__name__}")


def hints_from_frame(frame: Frame | None, defaults: ViewHints | None = None) -> ViewHints:
    """Merge ``defaults`` with the ``perception.*`` keys of ``frame.meta`` (meta wins)."""
    base = defaults or ViewHints()
    if frame is None:
        return base
    m = frame.meta
    rects = m.get(META_EXCLUDE)
    fov_in_meta = m.get(META_FOV) is not None
    return ViewHints(
        fov_deg=float(m[META_FOV]) if fov_in_meta else base.fov_deg,
        facing=_facing(m.get(META_FACING)) if m.get(META_FACING) is not None else base.facing,
        position=_vec(m.get(META_POSITION)) if m.get(META_POSITION) is not None else base.position,
        dimension=_dim(m.get(META_DIMENSION)) if m.get(META_DIMENSION) is not None else base.dimension,
        gui_scale=frame.gui_scale if frame.gui_scale is not None else base.gui_scale,
        hitboxes_on=bool(m[META_HITBOXES]) if m.get(META_HITBOXES) is not None else base.hitboxes_on,
        scene_visible=bool(m[META_SCENE_VISIBLE]) if m.get(META_SCENE_VISIBLE) is not None else base.scene_visible,
        exclude_rects=tuple(tuple(int(x) for x in r) for r in rects) if rects is not None else base.exclude_rects,  # type: ignore[misc]
        sneaking=bool(m[META_SNEAKING]) if m.get(META_SNEAKING) is not None else base.sneaking,
        debug_screen=bool(m[META_DEBUG_SCREEN]) if m.get(META_DEBUG_SCREEN) is not None else base.debug_screen,
        fov_assumed=False if fov_in_meta else base.fov_assumed,
        lava_cells=tuple(_cell(c) for c in m[META_LAVA_CELLS]) if m.get(META_LAVA_CELLS) else base.lava_cells,
    )


class StaticHints:
    """A HintProvider with fixed defaults, overridden per frame by ``Frame.meta``."""

    def __init__(self, defaults: ViewHints | None = None) -> None:
        self.defaults = defaults or ViewHints()

    def __call__(self, frame: Frame | None) -> ViewHints:
        return hints_from_frame(frame, self.defaults)
