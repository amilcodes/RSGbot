"""Game frame -> the 128x128 RGB uint8 image VPT and STEVE-1 take.

What the models were trained on (OpenAI's ``agent.py`` and the contractor options file):
MineRL renders 640x360 (16:9) and the agent resizes that straight to 128x128 with
``cv2.INTER_LINEAR`` (the authors warn against any other interpolation), so the aspect ratio
is squashed, not cropped. Pixels are RGB, uint8; the model divides by 255 itself.

Our PixelBody frames are BGR (OpenCV order). A frame of the whole window still carries the
macOS title bar on top (56 px on a Retina 1440x900 pt window: 2880x1800 raw vs 2880x1744
content); it is cut off here when the frame says so (``Frame.meta["title_bar_px"]``) or when
the frame is taller than the declared content height by a title bar's worth.

``aspect="squash"`` (default) resizes the whole content as VPT does with 16:9 frames. Our
content is 2880x1744 (1.65:1), a 7% narrower squash than VPT's; ``aspect="crop_16_9"``
centre-crops to 16:9 first, which matches VPT's aspect exactly but cuts ~3.5% off the top and
bottom (part of the hotbar at GUI scale 3), so it is not the default.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

AGENT_RESOLUTION = (128, 128)
MAX_TITLE_BAR_PX = 128  # 64 pt at Retina scale 2 (rsg.shell.window.MAX_TITLE_BAR_PT)


@dataclass(frozen=True)
class PreprocessConfig:
    aspect: Literal["squash", "crop_16_9"] = "squash"
    title_bar_px: int | None = None  # None: from Frame.meta["title_bar_px"] or the content height
    content_height: int | None = None  # the game image height (profile window_height); enables auto title-bar removal
    bgr: bool = True  # PixelBody frames are BGR


def _pixels_and_meta(frame: Any) -> tuple[np.ndarray, dict[str, Any]]:
    if isinstance(frame, np.ndarray):
        return frame, {}
    px = getattr(frame, "pixels", None)
    if not isinstance(px, np.ndarray):
        raise TypeError(f"expected a Frame or an HxWx3 array, got {type(frame).__name__}")
    return px, dict(getattr(frame, "meta", None) or {})


def title_bar_rows(pixels: np.ndarray, meta: dict[str, Any], cfg: PreprocessConfig) -> int:
    """How many top rows are window chrome, not game image."""
    if cfg.title_bar_px is not None:
        return max(0, int(cfg.title_bar_px))
    if meta.get("title_bar_px") is not None:
        return max(0, int(meta["title_bar_px"]))
    if cfg.content_height is not None:
        extra = int(pixels.shape[0]) - int(cfg.content_height)
        if 0 < extra <= MAX_TITLE_BAR_PX:
            return extra
    return 0


def crop_16_9(img: np.ndarray) -> np.ndarray:
    h, w = img.shape[:2]
    target_h = int(round(w * 9 / 16))
    if target_h < h:
        y0 = (h - target_h) // 2
        return img[y0 : y0 + target_h]
    target_w = int(round(h * 16 / 9))
    if target_w < w:
        x0 = (w - target_w) // 2
        return img[:, x0 : x0 + target_w]
    return img


def to_agent_rgb(frame: Any, cfg: PreprocessConfig | None = None) -> np.ndarray:
    """A Frame (or HxWx3 uint8 array) -> (128, 128, 3) uint8 RGB, VPT's exact resize."""
    import cv2  # noqa: PLC0415

    cfg = cfg or PreprocessConfig()
    px, meta = _pixels_and_meta(frame)
    if px.ndim != 3 or px.shape[2] < 3:
        raise ValueError(f"expected an HxWx3 frame, got shape {px.shape}")
    img = px[..., :3]
    top = title_bar_rows(img, meta, cfg)
    if top:
        img = img[top:]
    if cfg.aspect == "crop_16_9":
        img = crop_16_9(img)
    if img.dtype != np.uint8:
        img = np.clip(img, 0, 255).astype(np.uint8)
    if cfg.bgr:
        img = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_BGR2RGB)
    out = cv2.resize(np.ascontiguousarray(img), AGENT_RESOLUTION, interpolation=cv2.INTER_LINEAR)
    return np.ascontiguousarray(out, dtype=np.uint8)
