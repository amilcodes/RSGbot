"""3-D block item icons as the 1.16.1 client draws them in GUI slots.

``ItemRenderer.renderGuiItemModel`` draws a block item (a model with cube elements, e.g.
``block/cube_all`` under ``block/block``) in 3-D at *screen* resolution:

* **Transform.** GUI matrix: translate to the slot centre, ``scale(1, -1, 1)`` (model y up is
  screen up), ``scale(16)``; then the model's ``display.gui`` transform (``block/block``:
  rotation ``[30, 225, 0]`` applied as ``Rx * Ry * Rz``, translation ``[0, 0, 0]``, scale
  ``0.625``) and ``translate(-0.5, -0.5, -0.5)``. Orthographic, so a full cube spans
  ``10 * sqrt(2)`` GUI units across and shows its ``up``, ``east`` (screen left) and ``north``
  (screen right) faces.
* **Texels.** The block atlas is bound with ``setFilter(false, false)``: nearest sampling, no
  mipmaps. At GUI scale ``s`` a texel covers ``0.625 * s`` pixels, so texel edges do not line
  up with GUI units: icons are compared at native pixel resolution (:func:`render_block_gui`).
* **Lighting** (``DiffuseLighting.enableGuiDepthLighting`` -> ``setupGui3DDiffuseLighting``):
  fixed-function GL lighting with two directional lights ``(0.2, 1, -0.7)`` and
  ``(-0.2, 1, 0.7)`` (normalised) under the light matrix
  ``Ry(62) Rx(185.5) diag(1, -1, 1) Ry(-22.5) Rx(135)``, ambient 0.4, diffuse 0.6 per light,
  flat shading, clamped to 1. Face normals reach eye space through the GUI rotation and the
  ``scale(1, -1, 1)`` flip. Result: top 0.928, left (east) 0.696, right (north) 0.400.
* **Lightmap.** Items are drawn at full light (``0xF000F0``); the lightmap's brightest entry
  is ``0.99`` (its final ``lerp`` towards 0.75 by 0.04), which multiplies every item colour
  (flat sprites included).

Measured on a live 1.16.1 client at GUI scale 3 (oak planks in the hotbar, 2026-10-06): face
factors top 0.912, left 0.687, right 0.397 against the predicted 0.919, 0.689, 0.396, mean
absolute pixel error 0.5 over the whole icon. Per-machine deviations (another lighting
driver, a resource pack) are calibrated by :func:`fit_block_shading` from frames of known
inventories and stored in :class:`~rsg.perception.hud.icons.BlockProjection`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Mapping

import numpy as np

if TYPE_CHECKING:
    from .icons import BlockProjection
    from .textures import TextureSource

ICON = 16
DIRECTIONS = ("down", "up", "north", "south", "west", "east")

GUI_LIGHTS: tuple[tuple[float, float, float], tuple[float, float, float]] = ((0.2, 1.0, -0.7), (-0.2, 1.0, 0.7))
"""``DiffuseLighting`` light directions (before the GUI light matrix)."""
GUI_AMBIENT = 0.4
GUI_DIFFUSE = 0.6
LIGHTMAP_FULL = 0.99
"""Brightest lightmap entry (``LightmapTextureManager``: ``lerp(0.75, 0.04)`` of a clamped 1.0)."""
ALPHA_CUTOFF = 0.1 * 255.0
"""``RenderSystem.defaultAlphaFunc``: texels with alpha <= 0.1 are discarded."""


def rot_x(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], np.float64)


def rot_y(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], np.float64)


def rot_z(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], np.float64)


def euler_rotation(rotation: Iterable[float]) -> np.ndarray:
    """``new Quaternion(x, y, z, true)`` as a matrix: ``Rx(x) Ry(y) Rz(z)``."""
    x, y, z = (float(v) for v in rotation)
    return rot_x(x) @ rot_y(y) @ rot_z(z)


_FLIP_Y = np.diag([1.0, -1.0, 1.0])
GUI_LIGHT_MATRIX = rot_y(62.0) @ rot_x(185.5) @ _FLIP_Y @ rot_y(-22.5) @ rot_x(135.0)


def _unit(v: Iterable[float]) -> np.ndarray:
    a = np.asarray(tuple(v), np.float64)
    return a / np.linalg.norm(a)


GUI_LIGHT_DIRS: tuple[np.ndarray, np.ndarray] = (GUI_LIGHT_MATRIX @ _unit(GUI_LIGHTS[0]), GUI_LIGHT_MATRIX @ _unit(GUI_LIGHTS[1]))


def gui_light(rotation: np.ndarray, normal: Iterable[float]) -> float:
    """Fixed-function GUI lighting factor (0..1, before the lightmap) of a model-space face normal."""
    n = _FLIP_Y @ rotation @ np.asarray(tuple(normal), np.float64)
    norm = float(np.linalg.norm(n))
    if norm <= 0:
        return GUI_AMBIENT
    n = n / norm
    lit = GUI_AMBIENT + GUI_DIFFUSE * sum(max(0.0, float(n @ l)) for l in GUI_LIGHT_DIRS)
    return min(1.0, lit)


# -- model -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FaceTexture:
    texture: np.ndarray  # RGBA uint8 (H, W, 4), frame 0 of an animated strip
    uv: tuple[float, float, float, float] | None = None  # (u1, v1, u2, v2) in 0..16; None = from the element bounds
    rotation: int = 0  # 0 / 90 / 180 / 270


@dataclass(frozen=True)
class BlockElement:
    frm: tuple[float, float, float]
    to: tuple[float, float, float]
    faces: Mapping[str, FaceTexture]


@dataclass(frozen=True)
class GuiDisplay:
    rotation: tuple[float, float, float] = (30.0, 225.0, 0.0)
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)  # model units (1/16 block)
    scale: tuple[float, float, float] = (0.625, 0.625, 0.625)


@dataclass(frozen=True)
class BlockModel:
    """The cuboid elements of a block item model with resolved face textures, and its GUI display."""

    elements: tuple[BlockElement, ...]
    display: GuiDisplay | None = None  # None: the projection's default (``block/block``)
    unsupported: tuple[str, ...] = field(default_factory=tuple)  # model features ignored (element rotation, tints)

    @classmethod
    def cube(cls, faces: Mapping[str, np.ndarray], display: GuiDisplay | None = None) -> "BlockModel":
        """A full cube with default UVs (``block/cube``)."""
        return cls((BlockElement((0.0, 0.0, 0.0), (16.0, 16.0, 16.0), {k: FaceTexture(v) for k, v in faces.items()}),), display)


def _first_frame(tex: np.ndarray) -> np.ndarray:
    from .textures import to_rgba

    t = to_rgba(tex)
    h, w = t.shape[:2]
    return t[:w] if h > w else t


def _ns(ref: str) -> str:
    return ref.split(":", 1)[1] if ":" in ref else ref


def block_model_from_chain(textures: "TextureSource", chain: list[dict[str, Any]], merged: Mapping[str, str]) -> BlockModel | None:
    """A :class:`BlockModel` from an item model's parent chain (child first) and its merged texture variables."""
    elements: list[dict[str, Any]] | None = None
    display: dict[str, Any] | None = None
    for m in chain:
        if elements is None and m.get("elements"):
            elements = m["elements"]
        gui = (m.get("display") or {}).get("gui")
        if display is None and gui is not None:
            display = gui
    if not elements:
        return None
    out: list[BlockElement] = []
    unsupported: list[str] = []
    for el in elements:
        try:
            frm = tuple(float(v) for v in el["from"])
            to = tuple(float(v) for v in el["to"])
        except (KeyError, TypeError, ValueError):
            continue
        if el.get("rotation"):
            unsupported.append("element rotation")
        faces: dict[str, FaceTexture] = {}
        for face, spec in (el.get("faces") or {}).items():
            if face not in DIRECTIONS:
                continue
            ref = str(spec.get("texture", ""))
            seen = 0
            while ref.startswith("#") and seen < 8:
                ref = merged.get(ref[1:], "")
                seen += 1
            if not ref or ref.startswith("#"):
                continue
            tex = textures.texture(_ns(ref))
            if tex is None:
                continue
            if "tintindex" in spec:
                unsupported.append("tinted face")
            uv = spec.get("uv")
            uvt = tuple(float(v) for v in uv) if isinstance(uv, (list, tuple)) and len(uv) == 4 else None
            faces[face] = FaceTexture(_first_frame(tex), uvt, int(spec.get("rotation", 0)) % 360)  # type: ignore[arg-type]
        if faces:
            out.append(BlockElement(frm, to, faces))  # type: ignore[arg-type]
    if not out:
        return None
    disp = None
    if display is not None:
        disp = GuiDisplay(
            tuple(float(v) for v in display.get("rotation", (0, 0, 0))),  # type: ignore[arg-type]
            tuple(float(v) for v in display.get("translation", (0, 0, 0))),  # type: ignore[arg-type]
            tuple(float(v) for v in display.get("scale", (1, 1, 1))),  # type: ignore[arg-type]
        )
    return BlockModel(tuple(out), disp, tuple(dict.fromkeys(unsupported)))


# -- rendering ---------------------------------------------------------------------------------------------------


def _face_frame(face: str, f: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, tuple[float, float, float, float]]:
    """(normal, corner at texture (0, 0), full u edge, full v edge, default uv) of an element face.

    The texture is laid out as seen from outside the face; the default UVs are the client's
    ``ModelElement.getRotatedMatrix`` (position-derived).
    """
    fx, fy, fz = f
    tx, ty, tz = t
    if face == "up":
        return np.array([0, 1, 0.0]), np.array([fx, ty, fz]), np.array([tx - fx, 0, 0.0]), np.array([0, 0, tz - fz]), (fx, fz, tx, tz)
    if face == "down":
        return np.array([0, -1, 0.0]), np.array([fx, fy, tz]), np.array([tx - fx, 0, 0.0]), np.array([0, 0, fz - tz]), (fx, 16 - tz, tx, 16 - fz)
    if face == "north":
        return np.array([0, 0, -1.0]), np.array([tx, ty, fz]), np.array([fx - tx, 0, 0.0]), np.array([0, fy - ty, 0.0]), (16 - tx, 16 - ty, 16 - fx, 16 - fy)
    if face == "south":
        return np.array([0, 0, 1.0]), np.array([fx, ty, tz]), np.array([tx - fx, 0, 0.0]), np.array([0, fy - ty, 0.0]), (fx, 16 - ty, tx, 16 - fy)
    if face == "west":
        return np.array([-1.0, 0, 0]), np.array([fx, ty, fz]), np.array([0, 0, tz - fz]), np.array([0, fy - ty, 0.0]), (fz, 16 - ty, tz, 16 - fy)
    # east
    return np.array([1.0, 0, 0]), np.array([tx, ty, tz]), np.array([0, 0, fz - tz]), np.array([0, fy - ty, 0.0]), (16 - tz, 16 - ty, 16 - fz, 16 - fy)


def face_role(rotation: np.ndarray, normal: np.ndarray) -> str:
    """``top`` / ``left`` / ``right`` / ``other``: where a visible face lands on screen."""
    n = rotation @ normal
    if n[1] > 0.5:
        return "top"
    if n[1] < -0.5:
        return "other"
    return "left" if n[0] < 0 else "right"


def render_block_gui(model: BlockModel, proj: "BlockProjection", scale: int, *, with_roles: bool = False) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
    """The icon at native resolution: RGBA float32 ``(16 * scale, 16 * scale, 4)``, alpha 0 or 255.

    Pixel ``(i, j)`` samples the scene at its centre (GL rasterisation), the nearest texel of the
    frontmost face, times the face's light factor (:meth:`BlockProjection.face_factor`), rounded
    as the 8-bit framebuffer stores it. ``with_roles`` also returns an int8 map of the face role
    per pixel (0 none, 1 top, 2 left, 3 right, 4 other) for calibration fits.
    """
    s = max(1, int(scale))
    n = ICON * s
    disp = model.display or GuiDisplay((proj.rot_x_deg, proj.rot_y_deg, 0.0), (0.0, 0.0, 0.0), (proj.scale, proj.scale, proj.scale))
    rot = euler_rotation(disp.rotation)
    lin = rot @ np.diag(np.asarray(disp.scale, np.float64))
    shift = np.asarray(disp.translation, np.float64)  # model units (1/16 block) = GUI units at the GUI's scale(16)
    j = (np.arange(n, dtype=np.float64) + 0.5) / s - ICON / 2
    i = ICON / 2 - (np.arange(n, dtype=np.float64) + 0.5) / s
    X, Y = np.meshgrid(j, i)
    rgb = np.zeros((n, n, 3), np.float32)
    alpha = np.zeros((n, n), np.float32)
    roles = np.zeros((n, n), np.int8)
    depth = np.full((n, n), -np.inf)
    role_code = {"top": 1, "left": 2, "right": 3, "other": 4}
    for el in model.elements:
        f = np.asarray(el.frm, np.float64)
        t = np.asarray(el.to, np.float64)
        for face, ft in el.faces.items():
            normal, corner, eu_m, ev_m, default_uv = _face_frame(face, f, t)
            nr = rot @ normal
            if nr[2] <= 1e-9:
                continue  # back face
            c = lin @ (corner - 8.0) + shift
            eu = lin @ eu_m
            ev = lin @ ev_m
            m = np.array([[eu[0], ev[0]], [eu[1], ev[1]]])
            det = float(np.linalg.det(m))
            if abs(det) < 1e-9:
                continue
            inv = np.linalg.inv(m)
            px, py = X - c[0], Y - c[1]
            a = inv[0, 0] * px + inv[0, 1] * py
            b = inv[1, 0] * px + inv[1, 1] * py
            z = c[2] + a * eu[2] + b * ev[2]
            inside = (a >= 0) & (a < 1) & (b >= 0) & (b < 1) & (z > depth)
            if not inside.any():
                continue
            rot_k = (ft.rotation // 90) % 4
            if rot_k == 1:
                a, b = b, 1 - a
            elif rot_k == 2:
                a, b = 1 - a, 1 - b
            elif rot_k == 3:
                a, b = 1 - b, a
            u1, v1, u2, v2 = ft.uv if ft.uv is not None else default_uv
            u = u1 + a * (u2 - u1)
            v = v1 + b * (v2 - v1)
            tex = ft.texture
            th, tw = tex.shape[:2]
            ti = np.clip(np.floor(v / 16.0 * th).astype(int), 0, th - 1)
            tj = np.clip(np.floor(u / 16.0 * tw).astype(int), 0, tw - 1)
            texel = tex[ti, tj].astype(np.float32)
            sel = inside & (texel[..., 3] > ALPHA_CUTOFF)
            if not sel.any():
                continue
            k = proj.face_factor(rot, normal)
            col = np.floor(texel[..., :3] * k + 0.5)
            rgb[sel] = col[sel]
            alpha[sel] = 255.0
            depth[sel] = z[sel]
            roles[sel] = role_code[face_role(rot, normal)]
    out = np.concatenate([rgb, alpha[..., None]], axis=-1).astype(np.float32)
    return (out, roles) if with_roles else out


def area_average(native: np.ndarray, scale: int) -> np.ndarray:
    """Native-resolution RGBA -> 16 x 16 GUI units: colour averaged over the covered pixels, alpha = coverage."""
    s = max(1, int(scale))
    if s == 1:
        return native.astype(np.float32).copy()
    blocks = native.reshape(ICON, s, ICON, s, 4)
    a = blocks[..., 3] / 255.0
    cover = a.mean(axis=(1, 3))
    with np.errstate(invalid="ignore", divide="ignore"):
        rgb = (blocks[..., :3] * a[..., None]).sum(axis=(1, 3)) / np.maximum(a.sum(axis=(1, 3)), 1e-9)[..., None]
    out = np.zeros((ICON, ICON, 4), np.float32)
    out[..., :3] = np.where(cover[..., None] > 0, rgb, 0.0)
    out[..., 3] = cover * 255.0
    return out


# -- calibration -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ShadingFit:
    """Measured face factors (texture colour -> screen colour) of block icons."""

    top: float | None
    left: float | None
    right: float | None
    pixels: dict[str, int]
    residual: float  # mean absolute per-channel error after the fit (0..255)


def fit_block_shading(samples: Iterable[tuple[BlockModel, np.ndarray, np.ndarray | None]], proj: "BlockProjection", scale: int, *, min_pixels: int = 40) -> ShadingFit:
    """Least-squares face factors from observed icons of known block items.

    ``samples`` are ``(model, observed RGB (16s, 16s, 3), usable mask or None)``: the slot's
    native pixels (practice-mod ground truth names the item) with the count digits and any
    overlay masked out. Each role's factor is ``sum(texel * obs) / sum(texel^2)`` over the
    pixels of that role. Roles with fewer than ``min_pixels`` pixels stay None (not measured).
    """
    from .icons import BlockProjection

    unit = BlockProjection(rot_x_deg=proj.rot_x_deg, rot_y_deg=proj.rot_y_deg, scale=proj.scale, shade_top=1.0, shade_left=1.0, shade_right=1.0, brightness=1.0)
    num = {"top": 0.0, "left": 0.0, "right": 0.0}
    den = {"top": 0.0, "left": 0.0, "right": 0.0}
    cnt = {"top": 0, "left": 0, "right": 0}
    stash: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for model, obs, mask in samples:
        raw, roles = render_block_gui(model, unit, scale, with_roles=True)  # type: ignore[misc]
        ok = raw[..., 3] > 0
        if mask is not None:
            ok &= mask
        ok &= ~np.isnan(obs).any(axis=-1)
        for code, name in ((1, "top"), (2, "left"), (3, "right")):
            sel = ok & (roles == code)
            if not sel.any():
                continue
            a = raw[..., :3][sel].astype(np.float64).ravel()
            b = obs[sel].astype(np.float64).ravel()
            num[name] += float(a @ b)
            den[name] += float(a @ a)
            cnt[name] += int(sel.sum())
        stash.append((raw, roles, obs, ok))
    fac: dict[str, float | None] = {k: (num[k] / den[k] if cnt[k] >= min_pixels and den[k] > 0 else None) for k in num}
    err_sum, err_n = 0.0, 0
    for raw, roles, obs, ok in stash:
        for code, name in ((1, "top"), (2, "left"), (3, "right")):
            k = fac[name]
            sel = ok & (roles == code)
            if k is None or not sel.any():
                continue
            err_sum += float(np.abs(raw[..., :3][sel] * k - obs[sel]).sum())
            err_n += int(sel.sum()) * 3
    return ShadingFit(fac["top"], fac["left"], fac["right"], cnt, err_sum / err_n if err_n else float("nan"))
