"""The rsg-practice mod's auto-label stream (``rsg-practice/labels@1``) as detector labels.

The mod (``mods/rsg-practice``, PROTOCOL.md section 8) projects every labelled entity and
block with the frame's own rendered matrices (FOV changes, view bobbing and hurt tilt
included) and streams one :class:`PracticeLabelFrame` per labelled frame, either as pushes
on the ``labels`` channel or as JSON Lines in ``<gamedir>/rsg-practice/labels/``.

This module is the pure half of that integration:

* :class:`PracticeLabelFrame` / :class:`PracticeBox` parse a label message (unknown fields
  ignored, as the protocol requires; ``null`` stays ``None``);
* :func:`box_detector_class` takes the mod's per-box ``det_cls`` (PROTOCOL.md 8.1), falling
  back to the shared table of ``rsg.training.label_classes`` for older mod builds;
* :func:`labels_from_practice_frame` scales framebuffer boxes to the capture resolution
  (Retina framebuffers are twice the window) and emits PRIVILEGED ``DetectorLabel``s;
* :func:`decode_frame_tag` / :func:`draw_frame_tag` handle the optional 32-pixel frame tag
  used for exact frame matching;
* :func:`projection_residuals` re-projects block boxes with our camera model and reports
  the IoU against the mod's boxes, a drift check for the runtime camera model.

The transport (socket session, subscription, file tailing) is behind
:class:`rsg.training.label_source.LabelSource`.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.provenance import Provenance
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.boxes import iou
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.perception.detector.class_map import validate_cls_name
from rsg.perception.detector.labels import DetectorLabel

from .label_classes import PRACTICE_LABEL_CLASSES, detector_class

LABELS_SCHEMA = "rsg-practice/labels@1"
FRAME_TAG_BITS = 32

PRACTICE_CLASS_MAP: dict[str, str | None] = PRACTICE_LABEL_CLASSES
"""Mod wire class -> ``Detection.cls`` template; the mod's own ``label_classes.json`` table.

Used only for boxes WITHOUT a ``det_cls`` field (mod builds older than PROTOCOL.md 8.1);
when the mod sends ``det_cls`` that value wins (see :func:`box_detector_class`).
"""

AMBIGUOUS_SKIPS: frozenset[str] = frozenset({"visibility_unknown"})
"""Skip reasons that leave a possibly visible object unlabelled: such a frame is no clean negative."""

BOOL_TAG_ATTRS: frozenset[str] = frozenset({"baby", "caged", "source", "eye", "charged", "angry"})


class PracticeCamera(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    pos: tuple[float, float, float] | None = None
    yaw: float | None = None
    pitch: float | None = None
    fov: float | None = None  # the rendered vertical FOV (degrees) of this frame (sprint / effects included)
    fov_setting: float | None = None  # 8.1: the options-screen FOV (70 normally, 30 for eye alignment)
    third_person: bool | None = None


class PracticeBox(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    cls: str
    id: int | None = None
    uuid: str | None = None
    block: str | None = None
    pos: tuple[float, float, float] | None = None
    bbox: tuple[float, float, float, float] | None = None
    bbox_clipped: tuple[float, float, float, float] | None = None
    depth: float | None = None
    vis: float | None = Field(default=None, ge=0.0, le=1.0)
    attrs: dict[str, Any] = Field(default_factory=dict)
    det_cls: str | None = None  # the mod's detector class (8.1); null = excluded by the mod. Absent on old builds
    truncated: bool | None = None  # 8.1: cut by the screen edge
    near_clipped: bool | None = None  # 8.1: cut by the near plane

    @property
    def has_det_cls(self) -> bool:
        """True when the mod sent the ``det_cls`` field at all (even as null)."""
        return "det_cls" in self.model_fields_set


class PracticeLabelFrame(BaseModel):
    """One ``rsg-practice/labels@1`` message (the ``msg`` of a labels push, or one file line)."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    schema_id: str = Field(alias="schema")
    frame: int
    wall_ms: int | None = None
    mono_ns: int | None = None
    client_tick: int | None = None
    tick_delta: float | None = None
    server_tick: int | None = None
    fb: tuple[int, int]
    window: tuple[int, int] | None = None
    gui_scale: float | None = None  # 8.1: the actual scale factor (a double)
    camera: PracticeCamera | None = None
    screen: Any = None
    hud_hidden: bool | None = None
    paused: bool | None = None
    dropped: int = 0
    boxes: tuple[PracticeBox, ...] = ()

    @field_validator("schema_id")
    @classmethod
    def _schema(cls, v: str) -> str:
        if v != LABELS_SCHEMA:
            raise ValueError(f"unsupported label schema {v!r} (expected {LABELS_SCHEMA!r})")
        return v

    @field_validator("fb")
    @classmethod
    def _fb(cls, v: tuple[int, int]) -> tuple[int, int]:
        if v[0] <= 0 or v[1] <= 0:
            raise ValueError("framebuffer size must be positive")
        return v

    @classmethod
    def from_push(cls, push: dict[str, Any]) -> "PracticeLabelFrame":
        """Accept either a full ``{"type":"push","ch":"labels","msg":{...}}`` frame or a bare message."""
        if push.get("type") == "push":
            if push.get("ch") != "labels":
                raise ValueError(f"not a labels push: channel {push.get('ch')!r}")
            return cls.model_validate(push["msg"])
        return cls.model_validate(push)


def practice_cls_to_detection(cls: str, attrs: dict[str, Any] | None = None, *, block: str | None = None) -> str | None:
    """Map a mod wire class onto ``Detection.cls`` as the mod's table does; None when not learned.

    This is the fallback for boxes without ``det_cls``; ``block`` fills the ``{block}``
    template (chest kinds: ``block.minecraft.barrel`` ...).
    """
    return detector_class(cls, block=block, attrs=attrs)[0]


def box_detector_class(box: PracticeBox) -> tuple[str | None, str | None]:
    """``(det_cls, None)`` for a box, or ``(None, reason)``.

    The mod's own ``det_cls`` wins when the field is present: a null value means the mod
    excluded the box from detector training (``excluded_by_mod``); an invalid name is
    ``invalid_det_cls``. Older builds without the field fall back to the shared table.
    """
    if box.has_det_cls:
        if box.det_cls is None:
            return None, "excluded_by_mod"
        try:
            return validate_cls_name(box.det_cls), None
        except ValueError:
            return None, "invalid_det_cls"
    cls, reason = detector_class(box.cls, block=box.block, attrs=box.attrs)
    return cls, (None if cls is not None else ("excluded_by_mod" if reason == "excluded" else reason))


class PracticeLabelFilter(BaseModel):
    """Which frames and boxes of the stream become training labels."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_visible_fraction: float = Field(default=0.05, ge=0.0, le=1.0)
    require_visibility: bool = True  # drop boxes with vis null (occlusion off, or past the mod's max_rays cap)
    min_size_px: float = Field(default=2.0, ge=0.0)
    skip_screens: bool = True  # a GUI hides the world behind it
    skip_paused: bool = True
    skip_third_person: bool = True
    skip_hud_hidden: bool = True  # runtime frames always show the HUD
    aspect_tolerance: float = Field(default=0.01, ge=0.0)


class PracticeConversion(BaseModel):
    model_config = ConfigDict(frozen=True)

    labels: tuple[DetectorLabel, ...]
    skipped: dict[str, int] = Field(default_factory=dict)
    frame_skipped: str | None = None  # reason when the whole frame was skipped

    @property
    def ambiguous(self) -> bool:
        """Some box was dropped although its object may be visible: not a clean negative frame."""
        return any(self.skipped.get(k, 0) for k in AMBIGUOUS_SKIPS)

    @property
    def labelled(self) -> bool:
        """The frame's labels are complete (possibly zero boxes): usable as detector ground truth."""
        return self.frame_skipped is None and not self.ambiguous


def _bump(d: dict[str, int], k: str) -> None:
    d[k] = d.get(k, 0) + 1


def labels_from_practice_frame(
    frame: PracticeLabelFrame,
    *,
    frame_id: int,
    capture_size: tuple[int, int],
    flt: PracticeLabelFilter | None = None,
) -> PracticeConversion:
    """Convert one label frame into labels on a captured frame of ``capture_size`` (w, h).

    ``frame_id`` is the id of the CAPTURED frame the label frame was aligned to (see
    ``rsg.training.label_source.FrameAligner``), not the mod's render counter.
    """
    flt = flt or PracticeLabelFilter()
    cw, ch = capture_size
    if cw <= 0 or ch <= 0:
        raise ValueError("capture size must be positive")
    fw, fh = frame.fb
    if abs(cw / ch - fw / fh) > flt.aspect_tolerance * (fw / fh):
        raise ValueError(f"capture {cw}x{ch} and framebuffer {fw}x{fh} differ in aspect; crop the capture to the viewport first")
    if flt.skip_third_person and frame.camera is not None and frame.camera.third_person:
        return PracticeConversion(labels=(), frame_skipped="third_person")
    if flt.skip_screens and frame.screen is not None:
        return PracticeConversion(labels=(), frame_skipped="screen_open")
    if flt.skip_paused and frame.paused:
        return PracticeConversion(labels=(), frame_skipped="paused")
    if flt.skip_hud_hidden and frame.hud_hidden:
        return PracticeConversion(labels=(), frame_skipped="hud_hidden")
    sx, sy = cw / fw, ch / fh
    vfov = frame.camera.fov if frame.camera is not None else None
    out: list[DetectorLabel] = []
    skipped: dict[str, int] = {}
    for box in frame.boxes:
        cls, reason = box_detector_class(box)
        if cls is None:
            _bump(skipped, reason or "unmapped_class")
            continue
        src = box.bbox_clipped or box.bbox
        if src is None:
            _bump(skipped, "no_box")
            continue
        x0, y0 = max(0.0, src[0] * sx), max(0.0, src[1] * sy)
        x1, y1 = min(float(cw), src[2] * sx), min(float(ch), src[3] * sy)
        if x1 - x0 < flt.min_size_px or y1 - y0 < flt.min_size_px:
            _bump(skipped, "too_small")
            continue
        if box.vis is None:
            if flt.require_visibility:
                _bump(skipped, "visibility_unknown")
                continue
        elif box.vis <= 0.0 or box.vis < flt.min_visible_fraction:
            _bump(skipped, "occluded")
            continue
        truncated = (
            bool(box.truncated or box.near_clipped)
            if box.truncated is not None or box.near_clipped is not None
            else box.bbox is not None and box.bbox_clipped is not None and tuple(box.bbox) != tuple(box.bbox_clipped)
        )
        ref = box.uuid if box.uuid is not None else (str(box.id) if box.id is not None else None)
        tags = tuple(sorted(k for k, v in box.attrs.items() if k in BOOL_TAG_ATTRS and v is True))
        out.append(
            DetectorLabel(
                frame_id=frame_id,
                cls=cls,
                bbox_px=(x0, y0, x1, y1),
                image_size=(cw, ch),
                provenance=Provenance.PRIVILEGED,
                visible_fraction=box.vis,
                truncated=truncated,
                distance=box.depth if box.depth is not None and box.depth >= 0 else None,
                entity_ref=ref,
                vfov_deg=vfov,
                tags=tags,
            )
        )
    return PracticeConversion(labels=tuple(out), skipped=skipped)


# --- frame tag ----------------------------------------------------------------------------------------------


def draw_frame_tag(pixels: np.ndarray, frame: int, scale: int = 1) -> None:
    """Draw the mod's frame tag (32 px, MSB first, white = 1) into ``pixels`` in place.

    ``scale`` is capture pixels per framebuffer pixel. Used to synthesise test frames.
    """
    value = frame & 0xFFFFFFFF
    for i in range(FRAME_TAG_BITS):
        bit = (value >> (FRAME_TAG_BITS - 1 - i)) & 1
        pixels[0:scale, i * scale : (i + 1) * scale] = 255 if bit else 0


def decode_frame_tag(pixels: np.ndarray, scale: float = 1.0, *, tolerance: int = 48) -> int | None:
    """Read the 32-bit frame tag from the top-left row of a captured BGR (or gray) frame.

    ``scale`` is capture pixels per framebuffer pixel and must be at least 1 (a capture
    smaller than the framebuffer blends neighbouring bits and cannot be decoded). Returns
    None when any sampled pixel is not clearly black or white (no tag, or a blurred frame).
    """
    if scale < 1.0:
        return None
    img = np.asarray(pixels)
    if img.ndim == 3:
        img = img.mean(axis=2)
    h, w = img.shape[:2]
    y = int(math.floor(0.5 * scale))
    if y >= h or int(math.floor((FRAME_TAG_BITS - 0.5) * scale)) >= w:
        return None
    value = 0
    for i in range(FRAME_TAG_BITS):
        x = int(math.floor((i + 0.5) * scale))
        v = float(img[y, x])
        if v >= 255 - tolerance:
            bit = 1
        elif v <= tolerance:
            bit = 0
        else:
            return None
        value = (value << 1) | bit
    return value


# --- camera-model drift check ---------------------------------------------------------------------------------


def projection_residuals(frame: PracticeLabelFrame) -> list[float]:
    """IoU between the mod's block boxes and our camera model's projection of the same blocks.

    Only block boxes (``block`` set, integer ``pos``) are checked, in framebuffer pixels,
    from the frame's camera ``pos``/``yaw``/``pitch``/``fov``. View bobbing, sprint FOV and
    hurt tilt make the IoU drop; a persistently low median means the runtime bearing math
    disagrees with the renderer and the calibration must be revisited.
    """
    cam = frame.camera
    if cam is None or cam.pos is None or cam.yaw is None or cam.pitch is None or cam.fov is None:
        return []
    model = CameraModel(frame.fb[0], frame.fb[1], cam.fov)
    eye = Vec3(*cam.pos)
    facing = Facing(cam.yaw, cam.pitch)
    out: list[float] = []
    for box in frame.boxes:
        if box.block is None or box.pos is None or box.bbox_clipped is None:
            continue
        bx, by, bz = (math.floor(v) for v in box.pos)
        proj = model.project_aabb(eye, facing, AABB(Vec3(bx, by, bz), Vec3(bx + 1, by + 1, bz + 1)))
        if proj is None:
            out.append(0.0)
            continue
        out.append(iou(proj[0], tuple(box.bbox_clipped)))  # type: ignore[arg-type]
    return out
