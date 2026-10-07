"""Sub-pixel position of a thrown eye of ender on a (paused) frame, and its exact bearing.

Flag: OFF by default (used only by the precise-eye path, ``docs/BOT_ADVANTAGES.md`` item 1).

How the 1.16.1 client draws the eye (``FlyingItemEntityRenderer``, scale 1, item display
``ground``): a camera-facing billboard, rotated by the camera's own rotation so it is PARALLEL
to the image plane, 16 x 16 texels at 1/32 block per texel (ground scale 0.5), centred 2/16
block above the entity position along the camera's up vector, texture not mirrored (texture
left on the viewer's left). A parallel plane projects by a pure similarity, so the texel grid
appears axis-aligned on screen with ``s = focal_px / (32 * depth)`` pixels per texel.

The eye entity spawns at the player's feet x/z and flies along the straight line toward its
target, so the ray from the camera (same x/z) through the ENTITY position has the target's
bearing. The visible sprite is NOT centred on the entity: the ender-eye texture spans texel
columns 2..14 (centroid 8.5, quad centre 8.0) and the quad sits 4 texels above the entity.
Ignoring that is a half-texel bias (0.09 degree at 10 blocks). :func:`register_sprite`
corrects it from the template's row extents.

Precision: every texel row's left and right edges give one estimate of the quad centre; their
robust median is good to about 0.1 pixel on a 100-pixel sprite (0.002 degree at FOV 30 on a
1744-pixel-tall frame). The honest sigma reported here covers only the registration; the
camera-model and ledger terms are added by :mod:`rsg.calculators.precise_eye`.

The template comes from the user's own client jar at run time (``JarAssetSource.item_texture``,
docs/LICENSING.md); tests use a synthetic disc of the same footprint (:func:`disc_template`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from rsg.core.units import Facing, Vec3
from .camera import CameraModel, camera_basis, direction_angles

TEXELS = 16
TEXEL_BLOCKS = 1.0 / 32.0  # ground display scale 0.5 x 1/16 block
QUAD_LIFT_BLOCKS = 2.0 / 16.0  # ground display translation [0, 2, 0] / 16, along the camera's up
QUAD_CENTRE_TEXEL = TEXELS / 2.0


@dataclass(frozen=True)
class SpriteTemplate:
    """Opaque footprint of the item texture (``alpha[row, col]``, row 0 at the top)."""

    alpha: np.ndarray
    mirrored: bool = False
    rows: tuple[int, ...] = field(init=False)
    extents: dict[int, tuple[float, float]] = field(init=False)  # row -> [a, b) continuous texel columns

    def __post_init__(self) -> None:
        a = np.asarray(self.alpha).astype(bool)
        if a.shape != (TEXELS, TEXELS):
            raise ValueError("template must be 16 x 16")
        if self.mirrored:
            a = a[:, ::-1]
        object.__setattr__(self, "alpha", a)
        ext: dict[int, tuple[float, float]] = {}
        for r in range(TEXELS):
            cols = np.nonzero(a[r])[0]
            if cols.size:
                ext[r] = (float(cols.min()), float(cols.max() + 1))
        if not ext:
            raise ValueError("empty template")
        object.__setattr__(self, "rows", tuple(sorted(ext)))
        object.__setattr__(self, "extents", ext)

    @property
    def row_span(self) -> tuple[int, int]:
        """[first, last + 1) opaque rows."""
        return self.rows[0], self.rows[-1] + 1

    @property
    def col_span(self) -> tuple[float, float]:
        return min(a for a, _ in self.extents.values()), max(b for _, b in self.extents.values())

    @classmethod
    def from_rgba(cls, rgba: np.ndarray, *, min_alpha: int = 128, mirrored: bool = False) -> "SpriteTemplate":
        arr = np.asarray(rgba)
        if arr.ndim != 3 or arr.shape[2] < 4:
            raise ValueError("expected an RGBA texture")
        return cls(arr[:TEXELS, :TEXELS, 3] >= min_alpha, mirrored=mirrored)


def disc_template(cx: float = 8.5, cy: float = 8.5, r: float = 6.6) -> SpriteTemplate:
    """A synthetic round sprite (our own shape) with the ender eye's footprint: columns and rows
    2..14, centroid 8.5. Used by the tests and the Monte Carlo; the live path uses the jar's."""
    yy, xx = np.mgrid[0:TEXELS, 0:TEXELS]
    return SpriteTemplate(((xx + 0.5 - cx) ** 2 + (yy + 0.5 - cy) ** 2) <= r * r)


def jar_template(assets: object, item: str = "ender_eye") -> SpriteTemplate | None:
    """The eye's footprint from the user's jar (``JarAssetSource``); None if unavailable."""
    fn = getattr(assets, "item_texture", None)
    if fn is None:
        return None
    rgba = fn(item)
    return None if rgba is None else SpriteTemplate.from_rgba(rgba)


# --- registration -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SpriteFix:
    """Where the eye ENTITY is on the frame (continuous pixel coordinates)."""

    entity_px: tuple[float, float]
    quad_center_px: tuple[float, float]
    px_per_texel: float
    sigma_px: float  # 1-sigma of the horizontal entity position (registration only)
    rows_used: int
    texel_rows_used: int
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.rows_used > 0 and not any(w.startswith("refuse:") for w in self.warnings)


def _largest_component(m: np.ndarray) -> np.ndarray:
    try:
        import cv2

        n, labels, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8), connectivity=8)
        if n <= 1:
            return np.zeros_like(m, dtype=bool)
        k = 1 + int(np.argmax(stats[1:, 4]))
        return labels == k
    except ImportError:  # pragma: no cover - cv2 is a hard dependency of perception
        return m.astype(bool)


def register_sprite(
    mask: np.ndarray,
    template: SpriteTemplate,
    *,
    origin: tuple[float, float] = (0.0, 0.0),
    frame_size: tuple[int, int] | None = None,
    min_rows: int = 6,
    boundary_guard_texel: float = 0.15,
) -> SpriteFix:
    """Fit the template's texel grid to an eye mask (``mask[y, x]`` in [0, 1], a crop whose
    top-left pixel is ``origin`` in frame coordinates) and return the entity's pixel position.

    Fractional mask values at a row's end pixels are read as edge coverage. Rows within
    ``boundary_guard_texel`` of a texel-row boundary are skipped (their extent is ambiguous).
    A sprite touching the crop or frame border is refused (clipped)."""
    w = np.clip(np.asarray(mask, dtype=float), 0.0, 1.0)
    comp = _largest_component(w >= 0.5)
    warnings: list[str] = []
    if not comp.any():
        return SpriteFix((math.nan, math.nan), (math.nan, math.nan), math.nan, math.inf, 0, 0, ("refuse: empty mask",))
    ys, xs = np.nonzero(comp)
    h, wd = comp.shape
    if ys.min() == 0 or xs.min() == 0 or ys.max() == h - 1 or xs.max() == wd - 1:
        warnings.append("refuse: sprite touches the crop border (clipped or crop too small)")
    if frame_size is not None:
        fx0, fy0 = origin
        if fx0 + xs.min() <= 0 or fy0 + ys.min() <= 0 or fx0 + xs.max() >= frame_size[0] - 1 or fy0 + ys.max() >= frame_size[1] - 1:
            warnings.append("refuse: sprite touches the frame border")
    r0, r1 = template.row_span
    top, bottom = float(ys.min()), float(ys.max() + 1)
    sy = (bottom - top) / float(r1 - r0)
    if sy < 1.5:
        warnings.append("refuse: sprite too small for sub-pixel registration (< 1.5 px per texel)")
    # every opaque run's ends are texel-column boundaries: boundary column c sits at pixel
    # qu + (c - 8) * s. Rows sharing a boundary column share its rounding, so the fit uses one
    # (median) position per unique boundary column, then least squares for (qu, s).
    edges: dict[float, list[float]] = {}
    rows_used = 0
    tex_rows: set[int] = set()
    for y in range(int(top), int(bottom)):
        t = (y + 0.5 - top) / sy  # texel rows from the top of the opaque span
        r = r0 + int(math.floor(t))
        frac = t - math.floor(t)
        if r not in template.extents or frac < boundary_guard_texel or frac > 1.0 - boundary_guard_texel:
            continue
        row = comp[y]
        cols = np.nonzero(row)[0]
        if cols.size == 0:
            continue
        lft, rgt = int(cols.min()), int(cols.max())
        if np.count_nonzero(row[lft : rgt + 1]) < 0.6 * (rgt + 1 - lft):
            continue  # a broken row (occluder inside): skip rather than trust its ends
        # edge = boundary of the >= 0.5 run, moved by the partial coverage on either side of it
        left = lft + (1.0 - w[y, lft]) - (w[y, lft - 1] if lft > 0 else 0.0)
        right = rgt + w[y, rgt] + (w[y, rgt + 1] if rgt + 1 < wd else 0.0)
        a, b = template.extents[r]
        edges.setdefault(a, []).append(left)
        edges.setdefault(b, []).append(right)
        rows_used += 1
        tex_rows.add(r)
    if rows_used < min_rows or len(tex_rows) < 3 or len(edges) < 4:
        warnings.append(f"refuse: only {rows_used} usable rows over {len(tex_rows)} texel rows ({len(edges)} boundary columns)")
        if len(edges) < 2:
            return SpriteFix((math.nan, math.nan), (math.nan, math.nan), sy, math.inf, rows_used, len(tex_rows), tuple(warnings))
    cols_tx = np.array(sorted(edges))
    pos = np.array([float(np.median(edges[c])) for c in cols_tx])
    X = np.stack([np.ones_like(cols_tx), cols_tx - QUAD_CENTRE_TEXEL], axis=1)
    keep = np.ones(cols_tx.size, dtype=bool)
    for _ in range(2):  # fit, drop boundary columns more than max(1 px, 3 robust sigma) off, refit
        coef, *_ = np.linalg.lstsq(X[keep], pos[keep], rcond=None)
        res = pos - X @ coef
        scale = max(1.0, 3.0 * 1.4826 * float(np.median(np.abs(res[keep]))))
        new_keep = np.abs(res) <= scale
        if new_keep.sum() < 3 or np.array_equal(new_keep, keep):
            break
        keep = new_keep
    coef, *_ = np.linalg.lstsq(X[keep], pos[keep], rcond=None)
    res = pos[keep] - X[keep] @ coef
    n_k = int(keep.sum())
    cov = np.linalg.pinv(X[keep].T @ X[keep])
    resid_var = float(res @ res) / max(1, n_k - 2) if n_k > 2 else 0.0
    quant_var = (1.0 / 12.0) if float(np.mean(w[comp])) > 0.98 else (0.25 / 12.0)  # binary edges: U(+-0.5 px)
    sigma = math.sqrt(max(resid_var, quant_var) * float(cov[0, 0]))
    if n_k < cols_tx.size:
        warnings.append(f"dropped {cols_tx.size - n_k} boundary columns as outliers (occlusion?)")
    cx_local = float(coef[0])
    sx = float(coef[1])
    if sx > 0 and abs(sx / sy - 1.0) > 0.08:
        warnings.append(f"texel aspect {sx / sy:.3f} (expected 1): wrong template or a partial sprite")
    rows_used_out = rows_used
    quad_cy_local = top + (QUAD_CENTRE_TEXEL - r0) * sy
    ent_cy_local = quad_cy_local + (QUAD_LIFT_BLOCKS / TEXEL_BLOCKS) * sy
    ox, oy = origin
    return SpriteFix(
        entity_px=(ox + cx_local, oy + ent_cy_local),
        quad_center_px=(ox + cx_local, oy + quad_cy_local),
        px_per_texel=sy,
        sigma_px=sigma,
        rows_used=rows_used_out,
        texel_rows_used=len(tex_rows),
        warnings=tuple(warnings),
    )


def bearing_of_pixel(camera: CameraModel, u: float, v: float, yaw: float, pitch: float) -> tuple[float, float]:
    """World (yaw, pitch) of the ray through frame pixel (u, v) from a camera at (yaw, pitch)."""
    d = camera.ray(u, v, Facing(yaw, pitch))
    return direction_angles(*d)


def bearing_sensitivity(camera: CameraModel, u: float, v: float, yaw: float, pitch: float, h: float = 0.25) -> tuple[float, float]:
    """d(bearing)/du and d(bearing)/dv in degrees per pixel at (u, v) (finite differences)."""
    b0 = bearing_of_pixel(camera, u, v, yaw, pitch)[0]
    bu = bearing_of_pixel(camera, u + h, v, yaw, pitch)[0]
    bv = bearing_of_pixel(camera, u, v + h, yaw, pitch)[0]
    wrap = lambda a: (a + 180.0) % 360.0 - 180.0  # noqa: E731
    return wrap(bu - b0) / h, wrap(bv - b0) / h


# --- synthetic rendering (tests and the Monte Carlo) ------------------------------------------------------------


def render_sprite_mask(
    camera: CameraModel,
    cam_pos: Vec3,
    facing: Facing,
    entity: Vec3,
    template: SpriteTemplate,
    *,
    supersample: int = 1,
    pad: int = 6,
) -> tuple[np.ndarray, tuple[int, int]] | None:
    """Rasterise the eye billboard like the client (pixel centres sampled, no anti-aliasing at
    ``supersample=1``; coverage fractions otherwise). Returns (mask crop, crop origin) or None
    when the entity is behind the camera. The template is drawn as given (not re-mirrored)."""
    fwd, right, up = camera_basis(facing)
    q = Vec3(entity.x + up[0] * QUAD_LIFT_BLOCKS, entity.y + up[1] * QUAD_LIFT_BLOCKS, entity.z + up[2] * QUAD_LIFT_BLOCKS)
    pc = camera.project_point(cam_pos, facing, q)
    if pc is None:
        return None
    qu, qv, depth = pc
    s = camera.focal_px * TEXEL_BLOCKS / depth  # pixels per texel (plane parallel to the image)
    half = QUAD_CENTRE_TEXEL * s
    x0 = int(math.floor(qu - half)) - pad
    y0 = int(math.floor(qv - half)) - pad
    x1 = int(math.ceil(qu + half)) + pad
    y1 = int(math.ceil(qv + half)) + pad
    n = max(1, int(supersample))
    offs = (np.arange(n) + 0.5) / n
    xs = x0 + np.arange(x1 - x0)[:, None] + offs[None, :]  # (W, n)
    ys = y0 + np.arange(y1 - y0)[:, None] + offs[None, :]
    tx = (xs - qu) / s + QUAD_CENTRE_TEXEL  # texel column coordinate
    ty = (ys - qv) / s + QUAD_CENTRE_TEXEL
    alpha = template.alpha
    ix = np.floor(tx).astype(int)
    iy = np.floor(ty).astype(int)
    okx = (ix >= 0) & (ix < TEXELS)
    oky = (iy >= 0) & (iy < TEXELS)
    ixc = np.clip(ix, 0, TEXELS - 1)
    iyc = np.clip(iy, 0, TEXELS - 1)
    # cover[y, sy, x, sx]
    cov = alpha[iyc[:, :, None, None], ixc[None, None, :, :]] & oky[:, :, None, None] & okx[None, None, :, :]
    mask = cov.mean(axis=(1, 3))
    return mask.astype(float), (x0, y0)


__all__ = [
    "QUAD_LIFT_BLOCKS",
    "SpriteFix",
    "SpriteTemplate",
    "TEXEL_BLOCKS",
    "bearing_of_pixel",
    "bearing_sensitivity",
    "disc_template",
    "jar_template",
    "register_sprite",
    "render_sprite_mask",
]
