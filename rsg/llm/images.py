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


COMPASS = ((0.0, "S"), (45.0, "SW"), (90.0, "W"), (135.0, "NW"), (180.0, "N"), (-135.0, "NE"), (-90.0, "E"), (-45.0, "SE"))
"""Minecraft F3 yaw -> compass point (yaw 0 faces south, 90 west, 180 north, -90 east)."""


def compass(yaw: float) -> str:
    def gap(a: float) -> float:
        return abs((yaw - a + 180.0) % 360.0 - 180.0)

    return min(COMPASS, key=lambda c: gap(c[0]))[1]


def stitch_views(views: list[tuple[Any, float, float, str]], *, tile_px: int = 720, cols: int = 2, per_image: int = 4, current_yaw: float | None = None) -> list[tuple[Any, list[str]]]:
    """Scan views ``(frame, yaw, pitch, note)`` tiled ``cols`` wide, ``per_image`` per picture, each tile labelled in the
    pixels with its number, compass point, yaw and pitch (and the note); the tile nearest ``current_yaw`` is framed and
    marked as the way the player faces. Returns ``(bgr, tile labels)`` per picture. A 2 x 2 grid of 720 px tiles is
    about 1.17 MP, within what the models take without shrinking (the user 2026-10-12: one compact image per scan
    instead of eight, so long runs keep their history)."""
    import cv2
    import numpy as np

    tiles: list[tuple[Any, str]] = []
    near = None
    if current_yaw is not None and views:
        near = min(range(len(views)), key=lambda i: abs((views[i][1] - current_yaw + 180.0) % 360.0 - 180.0))
    for i, (frame, yaw, pitch, note) in enumerate(views):
        px = prepare_frame(frame, tile_px)
        if px is None:
            continue
        h, w = px.shape[:2]
        if w < tile_px:
            px = cv2.resize(px, (tile_px, max(1, int(round(h * tile_px / w)))), interpolation=cv2.INTER_LINEAR)
        px = px.copy()
        label = f"{i + 1}: {compass(yaw)} yaw {yaw:.0f} pitch {pitch:.0f}" + (" | YOU FACE THIS WAY" if i == near else "")
        band = max(24, px.shape[0] // 14)
        cv2.rectangle(px, (0, 0), (px.shape[1], band), (0, 0, 0), -1)
        cv2.putText(px, label, (8, int(band * 0.72)), cv2.FONT_HERSHEY_SIMPLEX, band / 40.0, (255, 255, 255), max(1, band // 16), cv2.LINE_AA)
        color = (0, 220, 255) if i == near else (255, 255, 255)
        cv2.rectangle(px, (0, 0), (px.shape[1] - 1, px.shape[0] - 1), color, 4 if i == near else 2)
        tiles.append((px, label + (f" | {note}" if note else "")))
    out: list[tuple[Any, list[str]]] = []
    for start in range(0, len(tiles), per_image):
        group = tiles[start:start + per_image]
        th = max(t[0].shape[0] for t in group)
        rows = []
        for r in range(0, len(group), cols):
            row = [t[0] if t[0].shape[0] == th else cv2.copyMakeBorder(t[0], 0, th - t[0].shape[0], 0, 0, cv2.BORDER_CONSTANT) for t in group[r:r + cols]]
            while len(row) < cols:
                row.append(np.zeros_like(row[0]))
            rows.append(np.hstack(row))
        out.append((np.vstack(rows), [t[1] for t in group]))
    return out
