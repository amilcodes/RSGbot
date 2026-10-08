"""Game frames as model images: the one downscale and the one encoder.

* :func:`prepare_frame` turns a frame (``Frame.pixels`` or a bare array; gray, BGR or BGRA, any
  dtype) into BGR uint8 pixels downscaled to a width (aspect kept, never upscaled), or None.
* :func:`encode_image` encodes BGR pixels as an :class:`~rsg.llm.base.LlmImage` (JPEG at a quality,
  or PNG; base64), or None when it cannot.

Every caller that sends a frame to a model uses these: the Commander packet and Direct (through
``rsg.commander.packet``) and the legacy LLM skill picker (``rsg.arbiter.vision_input``).
"""

from __future__ import annotations

import base64
import logging
from typing import Any

from .base import LlmImage

log = logging.getLogger(__name__)


def prepare_frame(frame: Any, width: int) -> Any | None:
    """BGR uint8 pixels downscaled to ``width`` (never upscaled), or None."""
    if frame is None:
        return None
    try:
        import cv2
        import numpy as np

        px = np.asarray(getattr(frame, "pixels", frame))
        if px.ndim == 2:
            px = cv2.cvtColor(px, cv2.COLOR_GRAY2BGR)
        elif px.ndim == 3 and px.shape[2] == 4:
            px = cv2.cvtColor(px, cv2.COLOR_BGRA2BGR)
        if px.ndim != 3 or px.shape[2] != 3 or px.shape[0] < 2 or px.shape[1] < 2:
            return None
        if px.dtype != np.uint8:
            px = np.clip(px, 0, 255).astype(np.uint8)
        h, w = px.shape[:2]
        if w > width:
            px = cv2.resize(px, (width, max(1, int(round(h * width / w)))), interpolation=cv2.INTER_AREA)
        return px
    except Exception as exc:  # noqa: BLE001 - a frame that cannot be prepared is simply not sent
        log.debug("frame not prepared for the model: %r", exc)
        return None


def encode_image(px: Any, *, quality: int = 80, label: str = "", fmt: str = "jpeg") -> LlmImage | None:
    """BGR uint8 pixels as a base64 JPEG (``quality``) or PNG (``fmt="png"``) :class:`LlmImage`, or None."""
    try:
        import cv2

        if fmt == "png":
            ok, buf = cv2.imencode(".png", px)
            media = "image/png"
        else:
            ok, buf = cv2.imencode(".jpg", px, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
            media = "image/jpeg"
        if not ok:
            return None
        h, w = px.shape[:2]
        return LlmImage(media_type=media, data_b64=base64.b64encode(buf.tobytes()).decode("ascii"), width=int(w), height=int(h), label=label)
    except Exception as exc:  # noqa: BLE001 - an image that cannot be encoded is simply not sent
        log.warning("frame not encoded for the model: %r", exc)
        return None


__all__ = ["encode_image", "prepare_frame"]
