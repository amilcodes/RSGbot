"""Pinhole camera model of the 1.16.1 client: world points to frame pixels and back.

Used to turn line-of-sight state into the same screen-space quantities pixel perception reports
(``Detection.bbox_px``, ``center_px``, ``yaw_offset_deg``, ``pitch_offset_deg``), to invert a pixel
target into a look direction (``aim_at_screen`` on state and hybrid bodies), and to project teacher
labels onto mirror-client frames.

Angles are F3 degrees (rsg.core.units): yaw 0 = south (+Z), clockwise; pitch positive = down. The
vanilla FOV option is the VERTICAL field of view; the horizontal one follows from the aspect ratio.
"""

import math
from dataclasses import dataclass

from rsg.core.units import Facing, Vec3

NEAR_PLANE = 0.05


@dataclass(frozen=True)
class CameraModel:
    fov_deg: float  # vertical FOV (the options value)
    width: int  # frame width in pixels
    height: int

    @property
    def aspect(self) -> float:
        return self.width / self.height

    @property
    def tan_y(self) -> float:
        return math.tan(math.radians(self.fov_deg) / 2.0)

    @property
    def tan_x(self) -> float:
        return self.tan_y * self.aspect

    @property
    def horizontal_fov_deg(self) -> float:
        return math.degrees(2.0 * math.atan(self.tan_x))


@dataclass(frozen=True)
class Basis:
    forward: tuple[float, float, float]
    right: tuple[float, float, float]
    up: tuple[float, float, float]


def basis(facing: Facing) -> Basis:
    """Camera basis for an F3 facing. ``right`` is the player's right hand (west when facing south)."""
    f = facing.direction()
    y = math.radians(facing.yaw)
    r = (-math.cos(y), 0.0, -math.sin(y))
    fx, fy, fz = f.x, f.y, f.z
    u = (r[1] * fz - r[2] * fy, r[2] * fx - r[0] * fz, r[0] * fy - r[1] * fx)
    return Basis((fx, fy, fz), r, u)


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def to_camera(eye: Vec3, facing: Facing, p: Vec3) -> tuple[float, float, float]:
    """(x right, y up, z forward) of ``p`` in the camera frame."""
    b = basis(facing)
    d = (p.x - eye.x, p.y - eye.y, p.z - eye.z)
    return _dot(d, b.right), _dot(d, b.up), _dot(d, b.forward)


def project(cam: CameraModel, eye: Vec3, facing: Facing, p: Vec3) -> tuple[float, float] | None:
    """Frame pixel (x right, y down) of ``p``; None when it lies behind the near plane."""
    x, y, z = to_camera(eye, facing, p)
    if z <= NEAR_PLANE:
        return None
    px = cam.width / 2.0 * (1.0 + (x / z) / cam.tan_x)
    py = cam.height / 2.0 * (1.0 - (y / z) / cam.tan_y)
    return px, py


def angular_offsets(eye: Vec3, facing: Facing, p: Vec3) -> tuple[float, float]:
    """(yaw offset, pitch offset) in degrees of ``p`` from the crosshair.

    Yaw offset positive = right of the crosshair (clockwise); pitch offset positive = below it.
    """
    x, y, z = to_camera(eye, facing, p)
    return math.degrees(math.atan2(x, z)), -math.degrees(math.atan2(y, math.hypot(x, z)))


def box_corners(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> list[Vec3]:
    return [Vec3(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]


def project_box(cam: CameraModel, eye: Vec3, facing: Facing, corners: list[Vec3]) -> tuple[int, int, int, int] | None:
    """Screen bbox (x0, y0, x1, y1) of the visible part of a box, clipped to the frame."""
    pts = [q for q in (project(cam, eye, facing, c) for c in corners) if q is not None]
    if not pts:
        return None
    xs = [q[0] for q in pts]
    ys = [q[1] for q in pts]
    x0 = max(0.0, min(xs))
    y0 = max(0.0, min(ys))
    x1 = min(float(cam.width), max(xs))
    y1 = min(float(cam.height), max(ys))
    if x1 <= x0 or y1 <= y0:
        return None
    return int(math.floor(x0)), int(math.floor(y0)), int(math.ceil(x1)), int(math.ceil(y1))


def pixel_to_facing(cam: CameraModel, facing: Facing, px: float, py: float) -> Facing:
    """Facing that puts frame pixel (px, py) under the crosshair (inverse of :func:`project`)."""
    b = basis(facing)
    sx = (px / (cam.width / 2.0) - 1.0) * cam.tan_x
    sy = (1.0 - py / (cam.height / 2.0)) * cam.tan_y
    d = tuple(b.forward[i] + sx * b.right[i] + sy * b.up[i] for i in range(3))
    n = math.sqrt(_dot(d, d))
    dx, dy, dz = d[0] / n, d[1] / n, d[2] / n
    yaw = math.degrees(math.atan2(-dx, dz))
    pitch = -math.degrees(math.asin(max(-1.0, min(1.0, dy))))
    return Facing(yaw, pitch)
