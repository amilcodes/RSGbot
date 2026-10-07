"""Pinhole camera model of the 1.16.1 client: pixels <-> view angles <-> world points.

Pure geometry over :mod:`rsg.core.units` (no frames, no perception state), so the perception
detectors and the eye calculators share one model; :mod:`rsg.perception.detector.camera`
re-exports it (moved here 2026-10-07: calculators may not import perception,
``tests/core/test_import_boundaries.py``).

The client renders with a symmetric perspective projection whose FOV option is the
VERTICAL field of view in degrees (70 by default; 30 for eye alignment). The projection
centre is the exact viewport centre, which is where the crosshair sits. With frame
height ``H`` the focal length in pixels is ``f = (H / 2) / tan(vfov / 2)``; the
horizontal FOV follows from the aspect ratio.

Coordinates
    Pixel coordinates are CONTINUOUS: pixel index ``i`` covers ``[i, i + 1)`` and its
    centre is ``i + 0.5``; the crosshair is at ``(W / 2, H / 2)``. Image ``x`` grows to
    the right and ``y`` grows downward (OpenCV order).

    Angles follow ``rsg.core.units`` (F3 convention): yaw in (-180, 180], increasing
    clockwise seen from above; pitch positive looking DOWN. Offsets reported by
    :meth:`CameraModel.pixel_to_offsets` use the ``Detection`` convention: positive yaw
    offset = to the right of the crosshair, positive pitch offset = below it.

Camera basis for a facing (yaw, pitch)::

    forward = Facing.direction()
    right   = (-cos yaw, 0, -sin yaw)          # horizontal, independent of pitch
    up      = right x forward

so a pixel ray is ``forward + x * right - y * up`` with ``(x, y) = ((u - cx) / f, (v - cy) / f)``.

When the camera pitch is unknown, angle conversions fall back to a level camera
(pitch 0) and say so (``assumed_level=True``); the yaw offset is exact for a level camera
and degrades with |pitch|.

Distances
    * :meth:`CameraModel.distance_from_vertical_extent`: a vertical segment of known height
      ``Hb`` at horizontal distance ``D`` satisfies ``tan(dep_bottom) - tan(dep_top) = Hb / D``
      whatever the eye height, where ``dep`` is the depression angle of each end's ray.
    * :meth:`CameraModel.ground_distance`: a ray with depression ``dep > 0`` meets a plane
      ``h`` blocks below the eye at horizontal distance ``h / tan(dep)``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from rsg.core.units import Facing, Vec3, wrap_degrees

NEAR_PLANE = 0.05
"""Near clipping distance (blocks) used when projecting world geometry."""


@dataclass(frozen=True, slots=True)
class AABB:
    """Axis-aligned box in world block coordinates (``lo`` <= ``hi`` component-wise)."""

    lo: Vec3
    hi: Vec3

    def __post_init__(self) -> None:
        if self.lo.x > self.hi.x or self.lo.y > self.hi.y or self.lo.z > self.hi.z:
            raise ValueError("AABB lo must be <= hi on every axis")

    @classmethod
    def entity(cls, feet: Vec3, width: float, height: float) -> "AABB":
        """The hitbox of an entity standing at ``feet`` (square base ``width``, ``height`` tall)."""
        hw = width / 2.0
        return cls(Vec3(feet.x - hw, feet.y, feet.z - hw), Vec3(feet.x + hw, feet.y + height, feet.z + hw))

    @classmethod
    def centered(cls, center: Vec3, sx: float, sy: float, sz: float) -> "AABB":
        return cls(
            Vec3(center.x - sx / 2, center.y - sy / 2, center.z - sz / 2),
            Vec3(center.x + sx / 2, center.y + sy / 2, center.z + sz / 2),
        )

    def corners(self) -> tuple[Vec3, ...]:
        out = []
        for x in (self.lo.x, self.hi.x):
            for y in (self.lo.y, self.hi.y):
                for z in (self.lo.z, self.hi.z):
                    out.append(Vec3(x, y, z))
        return tuple(out)

    def edges(self) -> tuple[tuple[Vec3, Vec3], ...]:
        """The 12 edges as corner pairs (corner index bits: x=4, y=2, z=1)."""
        c = self.corners()
        pairs = []
        for i in range(8):
            for bit in (4, 2, 1):
                j = i | bit
                if j != i:
                    pairs.append((c[i], c[j]))
        return tuple(pairs)

    def center(self) -> Vec3:
        return Vec3((self.lo.x + self.hi.x) / 2, (self.lo.y + self.hi.y) / 2, (self.lo.z + self.hi.z) / 2)


@dataclass(frozen=True, slots=True)
class ViewOffsets:
    """Angular offset of a pixel from the crosshair (Detection convention)."""

    yaw_offset_deg: float
    pitch_offset_deg: float
    world_yaw: float | None  # absolute F3 yaw of the ray when the camera facing is known
    world_pitch: float | None
    assumed_level: bool  # True when the camera pitch was unknown and assumed 0


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def camera_basis(facing: Facing) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """(forward, right, up) unit vectors in world coordinates for an F3 facing."""
    d = facing.direction()
    forward = (d.x, d.y, d.z)
    y = math.radians(facing.yaw)
    right = (-math.cos(y), 0.0, -math.sin(y))
    up = _cross(right, forward)
    return forward, right, up


def direction_angles(dx: float, dy: float, dz: float) -> tuple[float, float]:
    """F3 (yaw, pitch) of a world direction vector."""
    n = math.sqrt(dx * dx + dy * dy + dz * dz)
    if n == 0:
        raise ValueError("zero direction")
    dx, dy, dz = dx / n, dy / n, dz / n
    yaw = wrap_degrees(math.degrees(math.atan2(-dx, dz))) if (dx or dz) else 0.0
    pitch = -math.degrees(math.asin(max(-1.0, min(1.0, dy))))
    return yaw, pitch


@dataclass(frozen=True, slots=True)
class CameraModel:
    """Perspective camera for a ``width`` x ``height`` viewport and a vertical FOV in degrees."""

    width: int
    height: int
    vfov_deg: float

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("viewport size must be positive")
        if not 1.0 <= self.vfov_deg < 179.0:
            raise ValueError("vertical FOV must be in [1, 179) degrees")

    # -- intrinsics -----------------------------------------------------------------------------
    @property
    def focal_px(self) -> float:
        return (self.height / 2.0) / math.tan(math.radians(self.vfov_deg) / 2.0)

    @property
    def cx(self) -> float:
        return self.width / 2.0

    @property
    def cy(self) -> float:
        return self.height / 2.0

    @property
    def hfov_deg(self) -> float:
        return math.degrees(2.0 * math.atan((self.width / 2.0) / self.focal_px))

    def pixel_angle_deg(self) -> float:
        """Angular size of one pixel at the crosshair (degrees)."""
        return math.degrees(math.atan(1.0 / self.focal_px))

    def resized(self, width: int, height: int) -> "CameraModel":
        return CameraModel(width, height, self.vfov_deg)

    # -- pixels -> angles -----------------------------------------------------------------------
    def ray(self, u: float, v: float, facing: Facing | None) -> tuple[float, float, float]:
        """Unit world direction of the ray through pixel (u, v). Level, yaw-0 camera if facing is None."""
        f = self.focal_px
        x = (u - self.cx) / f
        y = (v - self.cy) / f
        fwd, right, up = camera_basis(facing if facing is not None else Facing(0.0, 0.0))
        d = (fwd[0] + x * right[0] - y * up[0], fwd[1] + x * right[1] - y * up[1], fwd[2] + x * right[2] - y * up[2])
        n = math.sqrt(_dot(d, d))
        return d[0] / n, d[1] / n, d[2] / n

    def pixel_to_offsets(self, u: float, v: float, facing: Facing | None = None, pitch: float | None = None) -> ViewOffsets:
        """Angles of pixel (u, v) relative to the crosshair.

        ``facing`` gives the full camera orientation (absolute world angles are returned);
        otherwise ``pitch`` alone (yaw-relative offsets are still exact); otherwise a level
        camera is assumed.
        """
        if facing is not None:
            cam = facing
        elif pitch is not None:
            cam = Facing(0.0, pitch)
        else:
            cam = Facing(0.0, 0.0)
        d = self.ray(u, v, cam)
        yaw, pit = direction_angles(*d)
        yaw_off = wrap_degrees(yaw - cam.yaw)
        pitch_off = pit - cam.pitch
        known = facing is not None
        return ViewOffsets(
            yaw_offset_deg=yaw_off,
            pitch_offset_deg=pitch_off,
            world_yaw=yaw if known else None,
            world_pitch=pit if (known or pitch is not None) else None,
            assumed_level=facing is None and pitch is None,
        )

    def offsets_to_pixel(self, yaw_offset_deg: float, pitch_offset_deg: float, pitch: float = 0.0) -> tuple[float, float] | None:
        """Pixel of the ray at the given offsets from a camera at ``pitch``; None if behind the camera."""
        cam = Facing(0.0, pitch)
        target = Facing(yaw_offset_deg, pitch + pitch_offset_deg).direction()
        return self._project_dir((target.x, target.y, target.z), cam)

    # -- world -> pixels ------------------------------------------------------------------------
    def _project_dir(self, d: tuple[float, float, float], facing: Facing) -> tuple[float, float] | None:
        fwd, right, up = camera_basis(facing)
        z = _dot(d, fwd)
        if z <= 1e-9:
            return None
        f = self.focal_px
        return self.cx + f * _dot(d, right) / z, self.cy - f * _dot(d, up) / z

    def to_camera(self, eye: Vec3, facing: Facing, p: Vec3) -> tuple[float, float, float]:
        """World point -> camera coordinates (x right, y down, z forward), in blocks."""
        fwd, right, up = camera_basis(facing)
        d = (p.x - eye.x, p.y - eye.y, p.z - eye.z)
        return _dot(d, right), -_dot(d, up), _dot(d, fwd)

    def project_point(self, eye: Vec3, facing: Facing, p: Vec3) -> tuple[float, float, float] | None:
        """(u, v, depth) of a world point, or None when it is behind the near plane."""
        x, y, z = self.to_camera(eye, facing, p)
        if z <= NEAR_PLANE:
            return None
        f = self.focal_px
        return self.cx + f * x / z, self.cy + f * y / z, z

    def project_segment(self, eye: Vec3, facing: Facing, a: Vec3, b: Vec3) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """Project a world segment, clipped against the near plane; None if fully behind."""
        ca = self.to_camera(eye, facing, a)
        cb = self.to_camera(eye, facing, b)
        if ca[2] <= NEAR_PLANE and cb[2] <= NEAR_PLANE:
            return None
        if ca[2] <= NEAR_PLANE or cb[2] <= NEAR_PLANE:
            t = (NEAR_PLANE - ca[2]) / (cb[2] - ca[2])
            clip = (ca[0] + t * (cb[0] - ca[0]), ca[1] + t * (cb[1] - ca[1]), NEAR_PLANE)
            if ca[2] <= NEAR_PLANE:
                ca = clip
            else:
                cb = clip
        f = self.focal_px
        return (
            (self.cx + f * ca[0] / ca[2], self.cy + f * ca[1] / ca[2]),
            (self.cx + f * cb[0] / cb[2], self.cy + f * cb[1] / cb[2]),
        )

    def project_aabb(self, eye: Vec3, facing: Facing, box: AABB) -> tuple[tuple[float, float, float, float], bool] | None:
        """Screen bounding box (x0, y0, x1, y1) of a world AABB, clipped to the viewport.

        Returns ``(bbox, truncated)`` or None when the box is behind the camera or off
        screen. ``truncated`` is True when the near plane or the viewport cut the box.
        """
        xs: list[float] = []
        ys: list[float] = []
        near_cut = False
        for a, b in box.edges():
            seg = self.project_segment(eye, facing, a, b)
            if seg is None:
                near_cut = True
                continue
            for (u, v) in seg:
                xs.append(u)
                ys.append(v)
        if not xs:
            return None
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        if x1 <= 0 or y1 <= 0 or x0 >= self.width or y0 >= self.height:
            return None
        cx0, cy0 = max(0.0, x0), max(0.0, y0)
        cx1, cy1 = min(float(self.width), x1), min(float(self.height), y1)
        truncated = near_cut or (cx0, cy0, cx1, cy1) != (x0, y0, x1, y1)
        return (cx0, cy0, cx1, cy1), truncated

    # -- distances ------------------------------------------------------------------------------
    @staticmethod
    def _tan_depression(d: tuple[float, float, float]) -> float | None:
        h = math.hypot(d[0], d[2])
        if h < 1e-9:
            return None
        return -d[1] / h

    def distance_from_vertical_extent(
        self, u: float, v_top: float, v_bottom: float, height_blocks: float, facing: Facing | None = None
    ) -> float | None:
        """Horizontal distance to a vertical segment of known height spanning rows ``v_top``..``v_bottom``.

        Exact for a vertical segment; for a box silhouette it slightly underestimates (the
        top or bottom face adds rows), which errs on the near (safe) side.
        """
        if height_blocks <= 0 or v_bottom <= v_top:
            return None
        cam = facing if facing is not None else Facing(0.0, 0.0)
        t_top = self._tan_depression(self.ray(u, v_top, cam))
        t_bot = self._tan_depression(self.ray(u, v_bottom, cam))
        if t_top is None or t_bot is None or t_bot - t_top <= 1e-9:
            return None
        return height_blocks / (t_bot - t_top)

    def ground_distance(self, u: float, v: float, facing: Facing | None, drop_blocks: float) -> float | None:
        """Horizontal distance at which the ray through (u, v) meets a plane ``drop_blocks`` below the eye.

        Needs the camera pitch (``facing``); returns None for rays at or above the horizon.
        """
        if facing is None or drop_blocks <= 0:
            return None
        t = self._tan_depression(self.ray(u, v, facing))
        if t is None or t <= 1e-6:
            return None
        return drop_blocks / t

    def ground_point(self, eye: Vec3, u: float, v: float, facing: Facing, drop_blocks: float) -> Vec3 | None:
        """World point where the ray through (u, v) meets the plane ``drop_blocks`` below ``eye``."""
        d = self.ray(u, v, facing)
        if d[1] >= -1e-6:
            return None
        t = drop_blocks / -d[1]
        return Vec3(eye.x + t * d[0], eye.y - drop_blocks, eye.z + t * d[2])
