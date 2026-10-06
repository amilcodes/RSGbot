"""Hazard coverage: WHERE a hazard reading actually looked, so "nothing seen" is never "clear".

A frame shows one view frustum. The hazard detectors (classical colour cues, and the
learned detector when configured) can only vouch for the part of the surroundings that
projects onto usable pixels: inside the frame (minus a border margin), not under a GUI
overlay (HUD, F3 columns, chat, toasts, container panels: the same ``keep`` mask the
detectors run on) and not inside a region they reported as a hazard. Everything else
(behind or beside the player, below the frame bottom, under the hotbar, beyond the trusted
range) is UNKNOWN, never clear.

:class:`HazardCoverage` holds that screen-space mask with the camera intrinsics, the hazard
kinds actually checked (lava / fire / magma by colour, void edges only with a calibrated void
model, drops only with a learned ``hazard.drop`` class) and the confidence that nothing of
those kinds was missed inside the mask. It answers geometric questions for any camera facing
the caller supplies (normally the F3 facing read from the SAME frame, which is exact, rather
than the one-frame-old facing hint): :meth:`HazardCoverage.sees` (is this world point in the
verified part of the view?) and :meth:`HazardCoverage.locate` (where on the ground is a
reported region's nearest point?).

:class:`HazardScan` is the HAZARDS channel payload: a plain ``tuple[HazardObservation, ...]``
(so every consumer of ``CHANNEL_PAYLOAD`` keeps working) that also carries its coverage. A
payload without a coverage attribute (the state and sim bodies) keeps the old meaning: the
producer vouches for its whole range.

Terrain occlusion is not modelled (that needs depth): a point "seen" may lie behind a wall,
which shows the wall, not lava. Lava hidden behind terrain is not exposed to the player; a
break that exposes it brings it into view (the motor re-checks after every break).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import numpy as np

from rsg.core.observation import HazardKind, HazardObservation
from rsg.core.units import Facing, Vec3

from ..detector.camera import NEAR_PLANE, CameraModel, camera_basis

CLASSICAL_KINDS: frozenset[HazardKind] = frozenset({HazardKind.LAVA, HazardKind.FIRE, HazardKind.MAGMA})
"""Kinds the weights-free colour cues check (each only when its colour model exists)."""


@dataclass(frozen=True)
class CoverageRegion:
    """Pixel facts of one reported hazard region (so a consumer can place it with an exact facing)."""

    kind: HazardKind
    nearest_px: tuple[float, float]
    bbox: tuple[float, float, float, float]
    plane_above_feet: float = 0.0  # the plane its ground distance is measured to (a lower bound for lava)
    touches_bottom: bool = False  # continues out of view towards the player
    located: bool = True  # False for lava particles: a bearing only, no ground point
    confidence: float = 0.0


@dataclass(frozen=True, eq=False)
class HazardCoverage:
    """The verified part of one frame's view (see the module docstring).

    ``mask`` is a boolean grid (True = verified) of ``cell_px``-pixel cells over the
    ``camera`` viewport; ``camera=None`` (FOV unknown) verifies nothing.
    """

    kinds: frozenset[HazardKind]
    confidence: float
    camera: CameraModel | None
    mask: np.ndarray | None = None
    cell_px: int = 8
    border_px: float = 0.0
    max_distance: float = 16.0
    regions: tuple[CoverageRegion, ...] = ()
    detail: str | None = None
    facing_hint: Facing | None = None

    # -- construction ----------------------------------------------------------------------------------------
    @classmethod
    def nothing(cls, reason: str, kinds: Iterable[HazardKind] = ()) -> "HazardCoverage":
        """A coverage that verifies no point (FOV unknown, no usable pixels)."""
        return cls(kinds=frozenset(kinds), confidence=0.0, camera=None, detail=reason)

    @classmethod
    def from_keep(
        cls,
        camera: CameraModel | None,
        keep: np.ndarray | None,
        *,
        kinds: Iterable[HazardKind],
        confidence: float,
        holes: Sequence[tuple[float, float, float, float]] = (),
        hole_pad_px: float = 0.0,
        cell_px: int = 8,
        border_frac: float = 0.02,
        erode_cells: int = 1,
        max_distance: float = 16.0,
        regions: Sequence[CoverageRegion] = (),
        detail: str | None = None,
        facing_hint: Facing | None = None,
    ) -> "HazardCoverage":
        """Coverage from the detectors' usable-pixel mask (``keep``: 255 = usable, None = all).

        ``holes`` (x0, y0, x1, y1) are reported hazard regions: their pixels (padded by
        ``hole_pad_px``) are hazard, not "clear". A cell counts only when ALL its pixels are
        usable, and the result is eroded by ``erode_cells`` so a point next to an overlay edge
        (where a region could be cut below the detectors' minimum area) is not verified.
        """
        if camera is None:
            return cls.nothing(detail or "FOV unknown: no point of the view can be placed", kinds)
        w, h = camera.width, camera.height
        c = max(1, int(cell_px))
        gh, gw = -(-h // c), -(-w // c)
        usable = np.ones((h, w), bool) if keep is None else (np.asarray(keep)[:h, :w] > 0)
        if usable.shape != (h, w):  # a mask smaller than the frame: the rest is unusable
            full = np.zeros((h, w), bool)
            full[: usable.shape[0], : usable.shape[1]] = usable
            usable = full
        for x0, y0, x1, y1 in holes:
            xa, ya = max(0, int(math.floor(x0 - hole_pad_px))), max(0, int(math.floor(y0 - hole_pad_px)))
            xb, yb = min(w, int(math.ceil(x1 + hole_pad_px))), min(h, int(math.ceil(y1 + hole_pad_px)))
            if xb > xa and yb > ya:
                usable[ya:yb, xa:xb] = False
        pad = np.zeros((gh * c, gw * c), bool)
        pad[:h, :w] = usable
        grid = pad.reshape(gh, c, gw, c).all(axis=(1, 3))
        for _ in range(max(0, int(erode_cells))):
            g = grid.copy()
            g[1:, :] &= grid[:-1, :]
            g[:-1, :] &= grid[1:, :]
            g[:, 1:] &= grid[:, :-1]
            g[:, :-1] &= grid[:, 1:]
            grid = g
        return cls(
            kinds=frozenset(kinds),
            confidence=float(max(0.0, min(1.0, confidence))),
            camera=camera,
            mask=grid,
            cell_px=c,
            border_px=float(border_frac) * min(w, h),
            max_distance=float(max_distance),
            regions=tuple(regions),
            detail=detail,
            facing_hint=facing_hint,
        )

    # -- queries ---------------------------------------------------------------------------------------------
    @property
    def empty(self) -> bool:
        return self.camera is None or self.mask is None or not bool(self.mask.any())

    def checks(self, *kinds: HazardKind) -> bool:
        """All of ``kinds`` were looked for inside the verified area."""
        return all(k in self.kinds for k in kinds)

    def fraction_verified(self) -> float:
        """Share of the viewport that is verified (diagnostics)."""
        return 0.0 if self.mask is None or self.camera is None else float(self.mask.mean())

    def project(self, eye: Vec3, facing: Facing, points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(u, v, depth) of world points (N x 3) for a camera at ``eye`` facing ``facing``; depth <= near plane is behind."""
        cam = self.camera
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        if cam is None:
            n = len(pts)
            return np.zeros(n), np.zeros(n), np.zeros(n)
        fwd, right, up = (np.asarray(v, dtype=np.float64) for v in camera_basis(facing))
        d = pts - np.array([eye.x, eye.y, eye.z])
        x = d @ right
        y = -(d @ up)
        z = d @ fwd
        f = cam.focal_px
        safe = np.where(z > NEAR_PLANE, z, 1.0)
        return cam.cx + f * x / safe, cam.cy + f * y / safe, z

    def sees_many(self, eye: Vec3, facing: Facing, points: np.ndarray) -> np.ndarray:
        """Per point: inside the verified part of the view (in frame, unobstructed, within range, not a hazard region)."""
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        out = np.zeros(len(pts), bool)
        cam, mask = self.camera, self.mask
        if cam is None or mask is None or not len(pts):
            return out
        u, v, z = self.project(eye, facing, pts)
        b = self.border_px
        horiz = np.hypot(pts[:, 0] - eye.x, pts[:, 2] - eye.z)
        ok = (z > NEAR_PLANE) & (u >= b) & (u < cam.width - b) & (v >= b) & (v < cam.height - b) & (horiz <= self.max_distance)
        if ok.any():
            gi = np.clip((v[ok] // self.cell_px).astype(int), 0, mask.shape[0] - 1)
            gj = np.clip((u[ok] // self.cell_px).astype(int), 0, mask.shape[1] - 1)
            out[np.nonzero(ok)[0]] = mask[gi, gj]
        return out

    def sees(self, eye: Vec3, facing: Facing, point: Vec3) -> bool:
        return bool(self.sees_many(eye, facing, np.array([[point.x, point.y, point.z]]))[0])

    def verifies(self, eye: Vec3, facing: Facing, point: Vec3, *kinds: HazardKind) -> bool:
        """``point`` is verified free of every one of ``kinds`` (each must have been checked)."""
        return self.checks(*kinds) and self.sees(eye, facing, point)

    def locate(self, region: CoverageRegion, eye: Vec3, facing: Facing, eye_height: float) -> Vec3 | None:
        """Ground point of ``region``'s nearest pixel for an exact camera facing (None: unlocated).

        The plane is ``region.plane_above_feet`` above the feet (a lower bound for lava: the
        point is never farther than the surface). A region that continues below the frame
        is placed right at the feet along its bearing (it may be adjacent). Regions without a
        ground point (particles, a nearest point above that plane's horizon) are None.
        """
        cam = self.camera
        if cam is None or not region.located:
            return None
        u, v = region.nearest_px
        if region.touches_bottom:
            off = cam.pixel_to_offsets(u, v, facing)
            yaw = math.radians(facing.yaw + off.yaw_offset_deg)
            return Vec3(eye.x - 0.3 * math.sin(yaw), eye.y - eye_height, eye.z + 0.3 * math.cos(yaw))
        drop = eye_height - region.plane_above_feet
        if drop <= 0:
            return None
        return cam.ground_point(eye, u, v, facing, drop)


class HazardScan(tuple):  # type: ignore[type-arg]
    """``tuple[HazardObservation, ...]`` that also carries its :class:`HazardCoverage`.

    Equality, iteration, indexing and ``isinstance(x, tuple)`` behave as for the plain tuple,
    so channel consumers that ignore coverage see the same payload as before.
    """

    coverage: HazardCoverage | None

    def __new__(cls, items: Iterable[HazardObservation] = (), coverage: HazardCoverage | None = None) -> "HazardScan":
        obj = super().__new__(cls, tuple(items))
        obj.coverage = coverage
        return obj

    def __getnewargs__(self) -> tuple[Any, ...]:  # copy / pickle keep the items; __dict__ restores the coverage
        return (tuple(self),)

    def __repr__(self) -> str:
        cov = self.coverage
        tag = "no coverage" if cov is None else f"coverage {sorted(k.value for k in cov.kinds)} conf {cov.confidence:.2f}"
        return f"HazardScan({tuple.__repr__(self)}, {tag})"


def coverage_of(value: Any) -> HazardCoverage | None:
    """The coverage a HAZARDS payload carries (None for a plain tuple: the producer vouches for its whole range)."""
    cov = getattr(value, "coverage", None)
    return cov if isinstance(cov, HazardCoverage) else None


__all__ = ["CLASSICAL_KINDS", "CoverageRegion", "HazardCoverage", "HazardScan", "coverage_of"]

