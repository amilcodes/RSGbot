"""Frames for the vision advisor: where they come from and how they are sent.

* :class:`FrameProvider` - ``frame_for(frame_id)`` returns the frame of a capture the skill just
  made (matched by id: a frame from another capture is never used for this one's facing).
  :class:`LastFrameProvider` wraps a body's ``last_frame``; :func:`pixel_frame_provider` binds it
  to a PixelBody with the HUD strip as the mask (the F3 text columns are not masked: they
  overlap the sky and the 3D view; the model is told to ignore them instead).
* :class:`GameFrameKeeper` - a perception-pump check that keeps the body's newest **in-game**
  frame, so a pause screen (the policy decides inside a think pause) or a GUI never replaces the
  picture of the world a decision is about (the runner stack builds one for every policy).
* :func:`encode_views` - downscales each frame to ``width`` (aspect kept, INTER_AREA), encodes
  JPEG or PNG, optionally adds a zoomed centre crop per view, and returns the
  :class:`~rsg.llm.base.LlmImage` list with the :class:`~rsg.vision_advisor.types.ImageMap` that
  maps image pixels back to frame pixels.
* :func:`mark_point` - a copy of a frame with a ring drawn at a point (for ``assess`` questions
  about "this point").
"""

from __future__ import annotations

import base64
import logging
import time
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

import cv2
import numpy as np

from rsg.core.observation import Frame
from rsg.llm.base import LlmImage

from .types import ImageMap, Rect, VisionFrame

log = logging.getLogger(__name__)

MARK_COLOUR_BGR = (255, 0, 255)  # magenta ring: never a natural Minecraft colour


@runtime_checkable
class FrameProvider(Protocol):
    def frame_for(self, frame_id: int | None) -> VisionFrame | None: ...


class LastFrameProvider:
    """Frames from a callable returning the body's latest :class:`~rsg.core.observation.Frame`.

    ``frame_for(id)`` returns that frame only when its id matches (``None`` matches any frame
    only when ``strict`` is off). ``masks(frame)`` gives the rects the spotter must never select."""

    def __init__(self, latest: Callable[[], Frame | None], *, masks: Callable[[Frame], Sequence[Rect]] | None = None, strict: bool = True) -> None:
        self._latest = latest
        self._masks = masks
        self.strict = strict

    def latest_frame_id(self) -> int | None:
        """The id of the body's newest frame (None when there is none)."""
        try:
            f = self._latest()
        except Exception:  # noqa: BLE001
            return None
        return getattr(f, "frame_id", None) if f is not None else None

    def frame_for(self, frame_id: int | None) -> VisionFrame | None:
        f = self._latest()
        if f is None or f.pixels is None or getattr(f.pixels, "ndim", 0) != 3:
            return None
        if self.strict and (frame_id is None or f.frame_id != frame_id):
            return None
        return self.from_frame(f)

    def from_frame(self, f: Frame) -> VisionFrame | None:
        """A frame grabbed elsewhere (the instant survey sweep stores one per view) as the spotter
        sees it, with the same masks."""
        if f is None or f.pixels is None or getattr(f.pixels, "ndim", 0) != 3:
            return None
        rects: tuple[Rect, ...] = ()
        if self._masks is not None:
            try:
                rects = tuple(tuple(int(v) for v in r) for r in self._masks(f))  # type: ignore[misc]
            except Exception:  # noqa: BLE001 - a mask failure only loses masking, never the frame
                rects = ()
        return VisionFrame(frame_id=f.frame_id, bgr=f.pixels, masks=rects, meta=dict(f.meta))


def pixel_frame_provider(body: Any) -> LastFrameProvider | None:
    """A provider over a PixelBody (``last_frame`` + its view's GUI scale); None for a body without frames."""
    if body is None or not hasattr(body, "last_frame"):
        return None
    view = getattr(body, "view", None)

    def masks(frame: Frame) -> list[Rect]:
        from rsg.bodies.pixel.view import overlay_exclusion_rects  # lazy: the pixel body is optional

        scale = None
        if view is not None:
            try:
                scale = view.effective_gui_scale()
            except Exception:  # noqa: BLE001
                scale = None
        if not scale:
            from rsg.perception.text.ink import auto_gui_scale

            scale = auto_gui_scale(*frame.size)
        return overlay_exclusion_rects(frame.size, int(scale or 1), f3_visible=False, hud=True)

    return LastFrameProvider(lambda: getattr(body, "last_frame", None), masks=masks)


def _encode(img: np.ndarray, fmt: str, quality: int) -> tuple[str, bytes]:
    if fmt == "png":
        ok, buf = cv2.imencode(".png", img)
        media = "image/png"
    else:
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        media = "image/jpeg"
    if not ok:
        raise ValueError("frame encoding failed")
    return media, bytes(buf)


def _resize(img: np.ndarray, width: int) -> tuple[np.ndarray, float]:
    h, w = img.shape[:2]
    if w <= width:
        return img, 1.0
    scale = width / float(w)
    out = cv2.resize(img, (width, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    return out, scale


def encode_views(
    views: Sequence[VisionFrame],
    *,
    width: int,
    fmt: str = "jpeg",
    quality: int = 80,
    zoom_crop: float | None = None,
    labels: Sequence[str] | None = None,
) -> tuple[list[LlmImage], list[ImageMap]]:
    """Encode every view (downscaled to ``width``) and, with ``zoom_crop`` (a fraction of the
    frame, e.g. 0.4), a centre crop of each view upscaled to at most ``width`` as an extra image."""
    images: list[LlmImage] = []
    maps: list[ImageMap] = []
    for v, frame in enumerate(views):
        small, scale = _resize(frame.bgr, width)
        media, data = _encode(small, fmt, quality)
        h, w = small.shape[:2]
        idx = len(images)
        what = (labels[v] if labels is not None and v < len(labels) else frame.label) or f"view {v}"
        images.append(LlmImage(media_type=media, data_b64=base64.b64encode(data).decode("ascii"), width=w, height=h, label=f"image {idx}: {what} ({w}x{h} px, the whole view)"))
        maps.append(ImageMap(index=idx, view=v, x0=0.0, y0=0.0, scale=scale, width=w, height=h))
        if zoom_crop is not None and 0.05 <= zoom_crop < 1.0:
            fw, fh = frame.size
            cw, ch = int(fw * zoom_crop), int(fh * zoom_crop)
            x0, y0 = (fw - cw) // 2, (fh - ch) // 2
            crop = frame.bgr[y0 : y0 + ch, x0 : x0 + cw]
            cscale = min(2.0, width / float(cw))  # at most `width` wide, never more than 2x magnified
            interp = cv2.INTER_LINEAR if cscale > 1.0 else cv2.INTER_AREA
            crop = cv2.resize(crop, (max(1, int(round(cw * cscale))), max(1, int(round(ch * cscale)))), interpolation=interp)
            media, data = _encode(crop, fmt, quality)
            zh, zw = crop.shape[:2]
            idx = len(images)
            images.append(LlmImage(media_type=media, data_b64=base64.b64encode(data).decode("ascii"), width=zw, height=zh, label=f"image {idx}: zoomed centre of {what} ({zw}x{zh} px)"))
            maps.append(ImageMap(index=idx, view=v, x0=float(x0), y0=float(y0), scale=cscale, width=zw, height=zh, zoom=True))
    return images, maps


def mark_point(frame: VisionFrame, x: float, y: float) -> VisionFrame:
    """A copy of ``frame`` with a magenta ring at frame pixel (x, y) (the "marked point" of a question)."""
    img = frame.bgr.copy()
    w, h = frame.size
    r = max(8, int(round(min(w, h) * 0.02)))
    cv2.circle(img, (int(round(x)), int(round(y))), r, MARK_COLOUR_BGR, thickness=max(2, r // 4))
    return VisionFrame(frame.frame_id, img, frame.masks, frame.facing, frame.fov_deg, frame.label, frame.meta)


CONTAINER_SCREENS = frozenset({"inventory", "crafting_table", "furnace", "chest_small", "chest_large"})
"""Screens the model works in by clicking slots: their frame is served while one is open (never a pause menu)."""
GUI_FRAME_SCREENS = CONTAINER_SCREENS | {"unknown"}
"""Screens whose frame is served while open: the containers, and a screen no reader knows (a villager's trades, an anvil:
live 2026-10-23 RSGW-56, the model had no frame of an open merchant screen for 10+ min and tried key after key blind)."""


class GameFrameKeeper:
    """Perception-pump check that keeps the body's newest in-game frame (never a pause menu), and while an inventory,
    crafting, furnace or chest screen is open, that screen's newest frame (live 2026-10-16 barter practice: shown only
    the last in-game frame, the lean model clicked ~100 inventory slots blind)."""

    def __init__(self, body: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.body = body
        self._clock = clock
        self.frame: Any = None
        self.frame_id: int | None = None
        self.view_at: float | None = None
        self.gui_frame: Any = None
        self.gui_at: float | None = None
        self.kept = 0

    def __call__(self, obs: Any) -> None:
        try:
            frame = getattr(self.body, "last_frame", None)
            if frame is None or getattr(frame, "frame_id", None) != getattr(obs, "frame_id", None):
                return
            screen = None
            try:
                scr = obs.screen.value_or_none()
                screen = getattr(getattr(scr, "screen", None), "value", None)
            except Exception:  # noqa: BLE001 - no screen channel: judged unknown
                screen = None
            if screen == "in_game" or (screen is None and self.frame is None):
                self.frame, self.frame_id, self.view_at = frame, frame.frame_id, self._clock()
                self.gui_frame = self.gui_at = None
                self.kept += 1
            elif screen in GUI_FRAME_SCREENS:
                self.gui_frame, self.gui_at = frame, self._clock()
        except Exception:  # noqa: BLE001 - a pump check must never break a capture
            log.debug("frame keeper failed", exc_info=True)

    def latest(self) -> tuple[Any, float | None]:
        """``(frame, age_s)``: an open container screen's frame when newer than the last in-game one, else the in-game
        frame; ``(None, None)`` before the first."""
        if self.gui_frame is not None and self.gui_at is not None and (self.view_at is None or self.gui_at >= self.view_at):
            return self.gui_frame, max(0.0, self._clock() - self.gui_at)
        if self.frame is None or self.view_at is None:
            return None, None
        return self.frame, max(0.0, self._clock() - self.view_at)


__all__ = ["FrameProvider", "GUI_FRAME_SCREENS", "GameFrameKeeper", "LastFrameProvider", "MARK_COLOUR_BGR", "encode_views", "mark_point", "pixel_frame_provider"]
