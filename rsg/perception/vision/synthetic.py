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


def draw_look_line(
    img: np.ndarray,
    camera: CameraModel,
    eye: Vec3,
    facing: Facing,
    start: Vec3,
    look_yaw: float = 0.0,
    look_pitch: float = 0.0,
    *,
    thickness: int = 2,
) -> None:
    """The blue F3+B look line: 2 blocks from the entity's eye along its look direction."""
    d = Facing(look_yaw, look_pitch).direction()
    end = Vec3(start.x + 2 * d.x, start.y + 2 * d.y, start.z + 2 * d.z)
    seg = camera.project_segment(eye, facing, start, end)
    if seg is not None:
        cv2.line(img, _pt(seg[0]), _pt(seg[1]), BLUE, thickness)


def draw_box_hitbox(
    img: np.ndarray,
    camera: CameraModel,
    eye: Vec3,
    facing: Facing,
    box: AABB,
    *,
    look_yaw: float | None = 0.0,
    look_pitch: float = 0.0,
    thickness: int = 2,
) -> AABB:
    """A non-living entity's F3+B drawing for an arbitrary AABB (clouds, the dragon's main box):
    the white box and the blue look line from 0.85 x its height (the default eye height)."""
    draw_aabb(img, camera, eye, facing, box, WHITE, thickness)
    if look_yaw is not None:
        cx, cz = (box.lo.x + box.hi.x) / 2, (box.lo.z + box.hi.z) / 2
        start = Vec3(cx, box.lo.y + 0.85 * (box.hi.y - box.lo.y), cz)
        draw_look_line(img, camera, eye, facing, start, look_yaw, look_pitch, thickness=thickness)
    return box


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
    look_pitch: float = 0.0,
    thickness: int = 2,
    look_line: bool = True,
) -> AABB:
    """White AABB, red eye-height box (living entities) and blue look line, as F3+B draws them.

    Every entity gets the blue look line (from its eye: ``eye_height``, or 0.85 x the height
    for non-living entities), towards ``look_yaw`` (default 0: south). ``look_line=False``
    leaves it out (a degenerate look line pointing at the camera).
    """
    box = AABB.entity(feet, width, height)
    draw_aabb(img, camera, eye, facing, box, WHITE, thickness)
    y = feet.y + (eye_height if eye_height is not None else 0.85 * height)
    if eye_height is not None:
        hw = width / 2
        eb = AABB(Vec3(feet.x - hw, y - 0.01, feet.z - hw), Vec3(feet.x + hw, y + 0.01, feet.z + hw))
        draw_aabb(img, camera, eye, facing, eb, RED, thickness)
    if look_line:
        draw_look_line(img, camera, eye, facing, Vec3(feet.x, y, feet.z), look_yaw if look_yaw is not None else 0.0, look_pitch, thickness=thickness)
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


# --- texture-mapped scenes (textures are passed in: procedural, or read from the user's jar at test time) ---


def procedural_texture(hsv_ranges: Sequence[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]], *, size: int = 16, seed: int = 0, weights: Sequence[float] | None = None) -> np.ndarray:
    """A ``size`` x ``size`` RGBA texture whose texels are drawn from HSV boxes (OpenCV units).

    Stands in for a block texture with the given colour statistics (no Mojang data).
    """
    rng = np.random.default_rng(seed)
    k = len(hsv_ranges)
    p = None if weights is None else np.asarray(weights, dtype=np.float64) / float(np.sum(weights))
    idx = rng.choice(k, size=(size, size), p=p)
    hsv = np.zeros((size, size, 3), np.uint8)
    for i, (hr, sr, vr) in enumerate(hsv_ranges):
        sel = idx == i
        n = int(sel.sum())
        hsv[sel, 0] = rng.uniform(hr[0], hr[1], n).round().astype(np.uint8)
        hsv[sel, 1] = rng.uniform(sr[0], sr[1], n).round().astype(np.uint8)
        hsv[sel, 2] = rng.uniform(vr[0], vr[1], n).round().astype(np.uint8)
    rgb = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB)
    return np.concatenate([rgb, np.full((size, size, 1), 255, np.uint8)], axis=2)


def texture_frame(rgba: np.ndarray, index: int = 0) -> np.ndarray:
    """Frame ``index`` of an animated (vertical strip) texture; a square texture is returned as is."""
    w = rgba.shape[1]
    n = max(1, rgba.shape[0] // w)
    i = index % n
    return rgba[i * w : (i + 1) * w]


def _shade_rgba(rgba: np.ndarray, shade: float) -> tuple[np.ndarray, np.ndarray]:
    rgb = np.clip(rgba[..., :3].astype(np.float32) * shade, 0, 255).astype(np.uint8)
    alpha = rgba[..., 3] if rgba.shape[2] == 4 else np.full(rgba.shape[:2], 255, np.uint8)
    return rgb[..., ::-1].copy(), alpha  # BGR


def fill_world_quad_texture(
    img: np.ndarray,
    camera: CameraModel,
    eye: Vec3,
    facing: Facing,
    corners: Sequence[Vec3],
    rgba: np.ndarray,
    *,
    tiles: tuple[int, int] = (1, 1),
    shade: float = 1.0,
) -> bool:
    """Texture-map a world quad (corners in order) with ``rgba`` tiled ``tiles`` times, nearest texels.

    ``shade`` multiplies the colour (the renderer's face shading: 1.0 top, 0.8 / 0.6 sides).
    Transparent texels leave the background. False when the quad is not fully in front.
    """
    pts = []
    for c in corners:
        p = camera.project_point(eye, facing, c)
        if p is None:
            return False
        pts.append([p[0], p[1]])
    bgr, alpha = _shade_rgba(rgba, shade)
    th, tw = bgr.shape[:2]
    big = np.tile(bgr, (tiles[1], tiles[0], 1))
    big_a = np.tile(alpha, (tiles[1], tiles[0]))
    H, W = big.shape[:2]
    src = np.array([[0, 0], [W, 0], [W, H], [0, H]], dtype=np.float32)
    dst = np.array(pts, dtype=np.float32)
    M = cv2.getPerspectiveTransform(src, dst)
    h, w = img.shape[:2]
    warped = cv2.warpPerspective(big, M, (w, h), flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT)
    wa = cv2.warpPerspective(big_a, M, (w, h), flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    poly = np.zeros((h, w), np.uint8)
    cv2.fillPoly(poly, [dst.round().astype(np.int32)], 255)
    sel = (poly > 0) & (wa >= 128)
    img[sel] = warped[sel]
    return bool(sel.any())


def draw_texture_rect(img: np.ndarray, rect: tuple[int, int, int, int], rgba: np.ndarray, *, shade: float = 1.0, tiles: tuple[int, int] = (1, 1)) -> None:
    """Screen-aligned texture (nearest texels, alpha cut-out) into ``rect`` = (x, y, w, h)."""
    x, y, w, h = rect
    bgr, alpha = _shade_rgba(rgba, shade)
    bgr = np.tile(bgr, (tiles[1], tiles[0], 1))
    alpha = np.tile(alpha, (tiles[1], tiles[0]))
    tex = cv2.resize(bgr, (w, h), interpolation=cv2.INTER_NEAREST)
    a = cv2.resize(alpha, (w, h), interpolation=cv2.INTER_NEAREST)
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    sub = img[y0:y1, x0:x1]
    t = tex[y0 - y : y1 - y, x0 - x : x1 - x]
    sel = a[y0 - y : y1 - y, x0 - x : x1 - x] >= 128
    sub[sel] = t[sel]


# --- GUI overlays (procedural glyphs and layouts; vanilla GUI geometry, no Mojang bitmaps) -----------------

F3_GREY = (224, 224, 224)
TEXT_WHITE = (255, 255, 255)


def _glyph(rng: np.random.Generator) -> np.ndarray:
    w = int(rng.integers(3, 6))
    g = rng.integers(0, 2, size=(7, w)).astype(bool)
    g[0, :] |= rng.integers(0, 2, size=w).astype(bool)
    g[:, 0] |= True  # every glyph has a stem so it is a connected-ish stroke shape
    g[int(rng.integers(0, 7)), w - 1] = True  # and ink in its last column (glyph widths are measured that way)
    return g


def draw_text_line(
    img: np.ndarray,
    x_gui: int,
    y_gui: int,
    n_chars: int,
    gui_scale: int,
    *,
    colour: tuple[int, int, int] = F3_GREY,
    shadow: bool = False,
    background: tuple[tuple[int, int, int], float] | None = ((80, 80, 80), 0.5647),
    seed: int = 0,
    word_len: int = 6,
) -> tuple[int, int, int, int]:
    """A line of procedural 5x7 glyphs at GUI position (``x_gui``, ``y_gui``), drawn like the client.

    ``background`` = (RGB, alpha) is the translucent box behind it (F3: #505050 at 0x90/255;
    chat: black at 0.5); ``shadow`` adds the #3F3F3F drop shadow of white text. Returns the
    background box (x, y, w, h) in frame px. Colours are RGB.
    """
    rng = np.random.default_rng(seed)
    gs = max(1, int(gui_scale))
    glyphs = []
    for i in range(n_chars):
        glyphs.append(None if (i + 1) % (word_len + 1) == 0 and i < n_chars - 1 else _glyph(rng))
    width = sum(4 if g is None else g.shape[1] + 1 for g in glyphs)
    bx0, by0 = (x_gui - 1) * gs, (y_gui - 1) * gs
    bw, bh = (width + 2) * gs, 9 * gs
    H, W = img.shape[:2]
    if background is not None:
        (r, g_, b), a = background
        sl = img[max(0, by0) : min(H, by0 + bh), max(0, bx0) : min(W, bx0 + bw)]
        sl[:] = np.clip(sl.astype(np.float32) * (1 - a) + np.array([b, g_, r], np.float32) * a, 0, 255).astype(np.uint8)
    cx = x_gui
    bgr = (colour[2], colour[1], colour[0])
    sh = tuple(int(c) // 4 for c in bgr)
    for g in glyphs:
        if g is None:
            cx += 4
            continue
        ys, xs = np.nonzero(g)
        for yy, xx in zip(ys, xs):
            px, py = (cx + xx) * gs, (y_gui + yy) * gs
            if shadow:
                img[py + gs : py + 2 * gs, px + gs : px + 2 * gs] = sh
        for yy, xx in zip(ys, xs):
            px, py = (cx + xx) * gs, (y_gui + yy) * gs
            img[py : py + gs, px : px + gs] = bgr
        cx += g.shape[1] + 1
    return (bx0, by0, bw, bh)


def draw_f3_columns(img: np.ndarray, gui_scale: int, *, left_lines: int = 18, right_lines: int = 10, seed: int = 0) -> list[tuple[int, int, int, int]]:
    """F3 text columns: grey glyph lines on #505050 boxes, left from x = 2, right-aligned at the right edge."""
    gs = max(1, int(gui_scale))
    sw = -(-img.shape[1] // gs)
    rng = np.random.default_rng(seed)
    boxes = []
    for i in range(left_lines):
        n = int(rng.integers(12, 40))
        boxes.append(draw_text_line(img, 2, 2 + 9 * i, n, gs, seed=seed * 100 + i))
    for i in range(right_lines):
        n = int(rng.integers(10, 28))
        width = n * 5
        boxes.append(draw_text_line(img, max(2, sw - 2 - width), 2 + 9 * i, n, gs, seed=seed * 100 + 50 + i))
    return boxes


def draw_hud(
    img: np.ndarray,
    gui_scale: int,
    *,
    heart_rgb: tuple[int, int, int] = (255, 19, 19),
    food_rgb: Sequence[tuple[int, int, int]] = ((212, 120, 30), (184, 92, 20), (230, 140, 40)),
    seed: int = 0,
) -> None:
    """Stand-in HUD at the vanilla geometry: hotbar (182 x 22), hearts and hunger rows, XP bar.

    The hunger icons default to saturated orange-brown sprites, close to the lava colours,
    so a detector without HUD exclusion would report them.
    """
    gs = max(1, int(gui_scale))
    H, W = img.shape[:2]
    sw, sh = -(-W // gs), -(-H // gs)
    cx = sw // 2

    def rect(x: int, y: int, w: int, h: int, bgr: tuple[int, int, int]) -> None:
        img[max(0, y * gs) : min(H, (y + h) * gs), max(0, x * gs) : min(W, (x + w) * gs)] = bgr

    rect(cx - 91, sh - 22, 182, 22, (93, 93, 93))
    for i in range(9):
        rect(cx - 88 + 20 * i, sh - 19, 16, 16, (19, 37, 39))
    rect(cx - 92, sh - 23, 24, 24, (200, 200, 200))
    rect(cx - 91, sh - 29, 182, 5, (20, 60, 20))
    rng = np.random.default_rng(seed)
    for i in range(10):
        rect(cx - 91 + 8 * i, sh - 39, 8, 8, (0, 0, 0))
        rect(cx - 90 + 8 * i, sh - 38, 6, 6, (heart_rgb[2], heart_rgb[1], heart_rgb[0]))
        rect(cx + 82 - 8 * i, sh - 39, 8, 8, (0, 0, 0))
        for yy in range(6):
            for xx in range(6):
                c = food_rgb[int(rng.integers(0, len(food_rgb)))]
                rect(cx + 83 - 8 * i + xx, sh - 38 + yy, 1, 1, (c[2], c[1], c[0]))


def draw_toast(img: np.ndarray, gui_scale: int, *, slot: int = 0, icon_rgba: np.ndarray | None = None) -> tuple[int, int, int, int]:
    """A 160 x 32 toast at the top-right: one-GUI-px black outline, grey border, light interior, an icon."""
    gs = max(1, int(gui_scale))
    H, W = img.shape[:2]
    sw = -(-W // gs)
    x0, y0 = sw - 160, 32 * slot
    px0, py0 = x0 * gs, y0 * gs
    img[py0 : py0 + 32 * gs, px0 : min(W, px0 + 160 * gs)] = (0, 0, 0)
    img[py0 + gs : py0 + 31 * gs, px0 + gs : min(W, px0 + 159 * gs)] = (170, 170, 170)
    img[py0 + 3 * gs : py0 + 29 * gs, px0 + 3 * gs : min(W, px0 + 157 * gs)] = (222, 222, 222)
    if icon_rgba is not None:
        draw_texture_rect(img, (px0 + 8 * gs, py0 + 8 * gs, 16 * gs, 16 * gs), icon_rgba)
    return (px0, py0, W - px0, 32 * gs)


def draw_container_panel(img: np.ndarray, gui_scale: int, *, icon_rgba: np.ndarray | None = None) -> tuple[int, int, int, int]:
    """A 176 x 166 #C6C6C6 container panel in the screen centre with 16 x 16 slots, an icon in one."""
    gs = max(1, int(gui_scale))
    H, W = img.shape[:2]
    sw, sh = -(-W // gs), -(-H // gs)
    x0, y0 = sw // 2 - 88, sh // 2 - 83
    img[:] = (img.astype(np.float32) * 0.25 + 4).astype(np.uint8)  # the dimmed world behind a screen
    img[y0 * gs : (y0 + 166) * gs, x0 * gs : (x0 + 176) * gs] = (198, 198, 198)
    for r in range(3):
        for c in range(9):
            sx, sy = x0 + 8 + 18 * c, y0 + 84 + 18 * r
            img[sy * gs : (sy + 16) * gs, sx * gs : (sx + 16) * gs] = (139, 139, 139)
    if icon_rgba is not None:
        draw_texture_rect(img, ((x0 + 8) * gs, (y0 + 84) * gs, 16 * gs, 16 * gs), icon_rgba)
    return (x0 * gs, y0 * gs, 176 * gs, 166 * gs)
