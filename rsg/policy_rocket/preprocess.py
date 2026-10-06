"""PixelBody frames -> ROCKET-3's inputs: the 224x224 RGB view, and the goal view plus its mask.

ROCKET-3 was trained in MineStudio, which renders 640x360 (16:9) and squashes that straight to
224x224 with ``cv2.INTER_LINEAR`` (paper Appendix D) -- the same squash VPT uses at 128x128. So
this reuses :mod:`rsg.policy_vpt.preprocess` (title-bar removal from ``Frame.meta`` or the
declared content height, the optional 16:9 centre crop, BGR->RGB) and only changes the output
size.

The goal mask has to line up with the goal image pixel for pixel, so SAM 2 runs on the *whole*
frame (the pixels the spotter answered about, title bar included) and the same crop is then
applied to both the image and the mask (:func:`goal_view`). The mask is resized with
``INTER_NEAREST`` so it stays binary.

Accepted frames: an ``HxWx3`` BGR array, an :class:`rsg.core.observation.Frame` (``pixels``),
or an :class:`rsg.vision_advisor.types.VisionFrame` (``bgr``).
"""

from __future__ import annotations

from typing import Any

import numpy as np

from rsg.policy_vpt.preprocess import PreprocessConfig, crop_16_9, title_bar_rows

OBS_SIZE = 224


def pixels_and_meta(frame: Any) -> tuple[np.ndarray, dict[str, Any]]:
    """(BGR pixels, meta) of an array, a Frame or a VisionFrame."""
    if isinstance(frame, np.ndarray):
        return frame, {}
    for attr in ("pixels", "bgr"):
        px = getattr(frame, attr, None)
        if isinstance(px, np.ndarray):
            return px, dict(getattr(frame, "meta", None) or {})
    raise TypeError(f"expected a Frame, a VisionFrame or an HxWx3 array, got {type(frame).__name__}")


def frame_id_of(frame: Any) -> int | None:
    v = getattr(frame, "frame_id", None)
    return int(v) if isinstance(v, (int, np.integer)) else None


def content_window(shape: tuple[int, ...], meta: dict[str, Any], cfg: PreprocessConfig) -> tuple[int, int, int, int]:
    """``(y0, y1, x0, x1)`` of the game image inside a frame: title bar cut, then the optional 16:9 crop."""
    h, w = int(shape[0]), int(shape[1])
    top = title_bar_rows(np.empty((h, 1, 1), np.uint8), meta, cfg)
    y0, y1, x0, x1 = top, h, 0, w
    if cfg.aspect == "crop_16_9":
        probe = np.empty((y1 - y0, x1 - x0, 1), np.uint8)
        c = crop_16_9(probe)
        ch, cw = c.shape[:2]
        dy, dx = ((y1 - y0) - ch) // 2, ((x1 - x0) - cw) // 2
        y0, y1, x0, x1 = y0 + dy, y0 + dy + ch, x0 + dx, x0 + dx + cw
    return y0, y1, x0, x1


def _rgb_crop(px: np.ndarray, win: tuple[int, int, int, int], bgr: bool) -> np.ndarray:
    import cv2  # noqa: PLC0415

    if px.ndim != 3 or px.shape[2] < 3:
        raise ValueError(f"expected an HxWx3 frame, got shape {px.shape}")
    y0, y1, x0, x1 = win
    img = px[y0:y1, x0:x1, :3]
    if img.dtype != np.uint8:
        img = np.clip(img, 0, 255).astype(np.uint8)
    img = np.ascontiguousarray(img)
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB) if bgr else img


def to_rocket_rgb(frame: Any, cfg: PreprocessConfig | None = None) -> np.ndarray:
    """A frame -> (224, 224, 3) uint8 RGB, MineStudio's squash with INTER_LINEAR."""
    import cv2  # noqa: PLC0415

    cfg = cfg or PreprocessConfig()
    px, meta = pixels_and_meta(frame)
    img = _rgb_crop(px, content_window(px.shape, meta, cfg), cfg.bgr)
    return np.ascontiguousarray(cv2.resize(img, (OBS_SIZE, OBS_SIZE), interpolation=cv2.INTER_LINEAR), dtype=np.uint8)


def full_rgb(frame: Any, cfg: PreprocessConfig | None = None) -> np.ndarray:
    """The whole frame as RGB (what SAM 2 segments; pixel coordinates unchanged)."""
    cfg = cfg or PreprocessConfig()
    px, _ = pixels_and_meta(frame)
    return _rgb_crop(px, (0, px.shape[0], 0, px.shape[1]), cfg.bgr)


def goal_view(frame: Any, mask: np.ndarray, cfg: PreprocessConfig | None = None) -> tuple[np.ndarray, np.ndarray, float]:
    """(goal RGB 224x224 uint8, goal mask 224x224 uint8 {0,1}, fraction of the game image the mask covers).

    ``mask`` is (H, W) over the whole frame (same shape as the frame's pixels)."""
    import cv2  # noqa: PLC0415

    cfg = cfg or PreprocessConfig()
    px, meta = pixels_and_meta(frame)
    if mask.shape[:2] != px.shape[:2]:
        raise ValueError(f"mask {mask.shape[:2]} does not match the frame {px.shape[:2]}")
    win = content_window(px.shape, meta, cfg)
    rgb = cv2.resize(_rgb_crop(px, win, cfg.bgr), (OBS_SIZE, OBS_SIZE), interpolation=cv2.INTER_LINEAR)
    y0, y1, x0, x1 = win
    m = np.ascontiguousarray(mask[y0:y1, x0:x1].astype(np.uint8))
    frac = float(m.mean()) if m.size else 0.0
    m224 = cv2.resize(m, (OBS_SIZE, OBS_SIZE), interpolation=cv2.INTER_NEAREST)
    return np.ascontiguousarray(rgb, dtype=np.uint8), (m224 > 0).astype(np.uint8), frac


def downscale_for_sam(rgb: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    """``(image, scale)`` with the longer side at most ``max_side`` (INTER_AREA); scale = new / old.

    SAM 2 resizes every image to 1024 internally, so a Retina 2880x1800 frame gains nothing from
    full resolution and costs a large host-side copy and transform."""
    import cv2  # noqa: PLC0415

    h, w = rgb.shape[:2]
    s = min(1.0, float(max_side) / float(max(h, w)))
    if s >= 1.0:
        return rgb, 1.0
    out = cv2.resize(rgb, (max(1, int(round(w * s))), max(1, int(round(h * s)))), interpolation=cv2.INTER_AREA)
    return out, s


def upscale_mask(mask: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    import cv2  # noqa: PLC0415

    if mask.shape[:2] == tuple(shape):
        return mask.astype(bool)
    return cv2.resize(mask.astype(np.uint8), (int(shape[1]), int(shape[0])), interpolation=cv2.INTER_NEAREST) > 0
