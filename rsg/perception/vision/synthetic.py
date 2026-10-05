"""Procedural test scenes for the classical detectors (no Mojang assets, never used at run time).

Geometry goes through the same :class:`CameraModel` as the detectors, so a test can draw
an entity hitbox at a known world position and check the recovered bearing and distance.
Colours are synthetic palettes chosen by the tests.
"""

from __future__ import annotations

from typing import Any, Sequence

import cv2
import numpy as np

from rsg.core.observation import Frame
from rsg.core.units import Facing, Vec3

from ..detector.camera import AABB, CameraModel

WHITE = (255, 255, 255)
RED = (0, 0, 255)  # BGR
BLUE = (255, 0, 0)
GREEN_PART = (0, 255, 64)  # BGR of the dragon part colour key


def noise_background(height: int, width: int, *, seed: int = 0, base: tuple[int, int, int] = (55, 55, 62), amp: int = 18, block: int = 8) -> np.ndarray:
    """Blocky low-saturation texture (BGR) standing in for terrain / sky."""
    rng = np.random.default_rng(seed)
    gh, gw = (height + block - 1) // block, (width + block - 1) // block
    tiles = rng.integers(-amp, amp + 1, size=(gh, gw)).astype(np.int16)
    small = np.clip(np.asarray(base, dtype=np.int16)[None, None, :] + tiles[..., None], 0, 255).astype(np.uint8)
    big = cv2.resize(small, (gw * block, gh * block), interpolation=cv2.INTER_NEAREST)
    return np.ascontiguousarray(big[:height, :width])


def uniform(height: int, width: int, bgr: tuple[int, int, int] = (0, 0, 0)) -> np.ndarray:
    img = np.empty((height, width, 3), np.uint8)
    img[:] = bgr
    return img


def _pt(p: tuple[float, float]) -> tuple[int, int]:
    return int(np.floor(p[0])), int(np.floor(p[1]))


def draw_aabb(img: np.ndarray, camera: CameraModel, eye: Vec3, facing: Facing, box: AABB, colour: tuple[int, int, int], thickness: int = 2) -> None:
    for a, b in box.edges():
        seg = camera.project_segment(eye, facing, a, b)
        if seg is not None:
            cv2.line(img, _pt(seg[0]), _pt(seg[1]), colour, thickness, lineType=cv2.LINE_8)


def draw_entity_hitbox(
    img: np.ndarray,
    camera: CameraModel,
    eye: Vec3,
    facing: Facing,
    feet: Vec3,
    width: float,
    height: float,
    *,
    eye_height: float | None = None,
    look_yaw: float | None = None,
    thickness: int = 2,
) -> AABB:
    """White AABB, red eye-height box (living entities) and blue look line, as F3+B draws them."""
    box = AABB.entity(feet, width, height)
    draw_aabb(img, camera, eye, facing, box, WHITE, thickness)
    if eye_height is not None:
        hw = width / 2
        y = feet.y + eye_height
        eb = AABB(Vec3(feet.x - hw, y - 0.01, feet.z - hw), Vec3(feet.x + hw, y + 0.01, feet.z + hw))
        draw_aabb(img, camera, eye, facing, eb, RED, thickness)
        if look_yaw is not None:
            d = Facing(look_yaw, 0.0).direction()
            a = Vec3(feet.x, y, feet.z)
            b = Vec3(feet.x + 2 * d.x, y + 2 * d.y, feet.z + 2 * d.z)
            seg = camera.project_segment(eye, facing, a, b)
            if seg is not None:
                cv2.line(img, _pt(seg[0]), _pt(seg[1]), BLUE, thickness)
    return box


def fill_world_quad(
    img: np.ndarray,
    camera: CameraModel,
    eye: Vec3,
    facing: Facing,
    corners: Sequence[Vec3],
    palette_rgb: Sequence[tuple[int, int, int]],
    *,
    seed: int = 0,
    light: tuple[float, float] = (0.92, 1.0),
    texel: int = 3,
) -> bool:
    """Fill the projected polygon of world ``corners`` with a textured palette. False if not visible."""
    pts = []
    for c in corners:
        p = camera.project_point(eye, facing, c)
        if p is None:
            return False
        pts.append([p[0], p[1]])
    poly = np.array(pts, dtype=np.float32).round().astype(np.int32)
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.fillPoly(mask, [poly], 255)
    if not mask.any():
        return False
    _texture_into(img, mask, palette_rgb, seed=seed, light=light, texel=texel)
    return True


def fill_screen_rect(
    img: np.ndarray,
    rect: tuple[int, int, int, int],
    palette_rgb: Sequence[tuple[int, int, int]],
    *,
    seed: int = 0,
    light: tuple[float, float] = (0.92, 1.0),
    texel: int = 3,
) -> None:
    x, y, w, h = rect
    mask = np.zeros(img.shape[:2], np.uint8)
    mask[max(0, y) : y + h, max(0, x) : x + w] = 255
    _texture_into(img, mask, palette_rgb, seed=seed, light=light, texel=texel)


def _texture_into(img: np.ndarray, mask: np.ndarray, palette_rgb: Sequence[tuple[int, int, int]], *, seed: int, light: tuple[float, float], texel: int) -> None:
    if not mask.any():
        return
    x, y, w, h = cv2.boundingRect(mask)
    rng = np.random.default_rng(seed)
    gh, gw = (h + texel - 1) // texel, (w + texel - 1) // texel
    idx = rng.integers(0, len(palette_rgb), size=(gh, gw))
    scale = rng.uniform(light[0], light[1], size=(gh, gw, 1))
    pal = np.asarray(palette_rgb, dtype=np.float32)[:, ::-1]  # -> BGR
    tex = np.clip(pal[idx] * scale, 0, 255).astype(np.uint8)
    tex = cv2.resize(tex, (gw * texel, gh * texel), interpolation=cv2.INTER_NEAREST)[:h, :w]
    sub = img[y : y + h, x : x + w]
    sel = mask[y : y + h, x : x + w] > 0
    sub[sel] = tex[sel]


def draw_sprite(img: np.ndarray, center: tuple[float, float], size: float, palette_rgb: Sequence[tuple[int, int, int]], *, seed: int = 0) -> None:
    """A compact textured blob (item sprite) of diameter ``size`` px."""
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.circle(mask, _pt(center), max(1, int(round(size / 2))), 255, -1)
    _texture_into(img, mask, palette_rgb, seed=seed, light=(0.9, 1.0), texel=2)


def draw_particles(
    img: np.ndarray, center: tuple[float, float], n: int, radius: float, colours_rgb: Sequence[tuple[int, int, int]], *, seed: int = 0, size: int = 2
) -> None:
    rng = np.random.default_rng(seed)
    h, w = img.shape[:2]
    for _ in range(n):
        ang = rng.uniform(0, 2 * np.pi)
        r = rng.uniform(0.3, 1.0) * radius
        x = int(center[0] + r * np.cos(ang))
        y = int(center[1] + r * np.sin(ang))
        c = colours_rgb[int(rng.integers(0, len(colours_rgb)))]
        if 0 <= x < w - size and 0 <= y < h - size:
            img[y : y + size, x : x + size] = (c[2], c[1], c[0])


def make_frame(pixels: np.ndarray, frame_id: int = 1, *, meta: dict[str, Any] | None = None, gui_scale: int | None = 2, wall: float = 0.0) -> Frame:
    return Frame(frame_id=frame_id, pixels=pixels, wall=wall, gui_scale=gui_scale, meta=dict(meta or {}))


def draw_crosshair(img: np.ndarray, gui_scale: int = 2) -> None:
    """The crosshair plus (15 x 15 GUI px, 1 GUI px thick) with inverted colours, as the client draws it."""
    h, w = img.shape[:2]
    cx, cy = w // 2, h // 2
    gs = max(1, int(gui_scale))
    half = (15 * gs) // 2
    t0, t1 = -(gs // 2), gs - gs // 2
    for ys, xs in ((slice(cy + t0, cy + t1), slice(cx - half, cx + half + 1)), (slice(cy - half, cy + half + 1), slice(cx + t0, cx + t1))):
        img[ys, xs] = 255 - img[ys, xs]


def draw_axis_gizmo(img: np.ndarray, gui_scale: int = 2, *, directions: Sequence[tuple[float, float]] = ((1.0, 0.2), (0.0, -1.0), (-0.6, 0.7))) -> None:
    """Stand-in for the F3 axis gizmo: red, green and blue strokes radiating from the centre."""
    h, w = img.shape[:2]
    cx, cy = w // 2, h // 2
    length = 10 * max(1, int(gui_scale))
    for (dx, dy), colour in zip(directions, (RED, (0, 255, 0), BLUE)):
        n = float(np.hypot(dx, dy)) or 1.0
        end = (int(round(cx + length * dx / n)), int(round(cy + length * dy / n)))
        cv2.line(img, (cx, cy), end, colour, 2)
