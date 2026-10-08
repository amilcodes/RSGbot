"""Pure geometry for the primitives (no I/O, unit-tested).

Everything uses the F3 conventions of :mod:`rsg.core.units`: feet positions as the XYZ line
prints them, yaw 0 = south (+Z) increasing clockwise, pitch positive looking down. The
player's eye is the feet position plus the (standing or sneaking) eye height from the facts.

What lives here:

* :class:`Face` (block faces with outward normals) and :class:`BlockFace` (a face of one
  block, the unit of "break this" and "place against this");
* :class:`Heading` (the four horizontal travel directions) with its left-hand side, used by
  staircases, tunnels and bridges;
* the player's footprint, the cells the body occupies, and the cells that count as
  *underfoot* and *overhead* (the hard-safety rule: never break those);
* ray-box intersection that also reports the entry face, so a primitive can check from the
  F3 facing alone that the crosshair hits the intended face before it clicks;
* aim points on a face, visible faces, and a sub-sample peak finder for sweeps;
* detection geometry for skills: the nearest detection, its world bearing, its estimated world
  position, and horizontal / cell gaps (moved here from ``rsg.motor.reflexes.skills``, cleanup A2-6).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Iterable, Sequence

from rsg.core.observation import Detection
from rsg.core.units import BlockPos, Cardinal, Facing, Vec3, cardinal_from_yaw, facing_to, wrap_degrees

if TYPE_CHECKING:
    from .context import MotorContext
    from .sense import Snapshot

EPS = 1e-6


class Face(Enum):
    """A block face and its outward unit normal (dx, dy, dz)."""

    UP = (0, 1, 0)
    DOWN = (0, -1, 0)
    NORTH = (0, 0, -1)
    SOUTH = (0, 0, 1)
    EAST = (1, 0, 0)
    WEST = (-1, 0, 0)

    @property
    def normal(self) -> tuple[int, int, int]:
        return self.value

    @property
    def opposite(self) -> "Face":
        dx, dy, dz = self.value
        return Face((-dx, -dy, -dz))

    @classmethod
    def from_normal(cls, n: tuple[int, int, int]) -> "Face":
        return cls(tuple(int(v) for v in n))

    @classmethod
    def parse(cls, v: "Face | str") -> "Face":
        return v if isinstance(v, Face) else cls[str(v).upper()]


class Heading(Enum):
    """The four horizontal travel directions, with (dx, dz) and the F3 yaw that faces them."""

    SOUTH = (0, 1, 0.0)
    WEST = (-1, 0, 90.0)
    NORTH = (0, -1, 180.0)
    EAST = (1, 0, -90.0)

    @property
    def dx(self) -> int:
        return self.value[0]

    @property
    def dz(self) -> int:
        return self.value[1]

    @property
    def yaw(self) -> float:
        return self.value[2]

    @property
    def face(self) -> Face:
        """The block face that points this way (e.g. WEST -> Face.WEST)."""
        return Face((self.dx, 0, self.dz))

    @property
    def opposite(self) -> "Heading":
        return {Heading.SOUTH: Heading.NORTH, Heading.NORTH: Heading.SOUTH, Heading.EAST: Heading.WEST, Heading.WEST: Heading.EAST}[self]

    @property
    def left(self) -> "Heading":
        """The player's left-hand side when facing this way (facing south, east is on the left)."""
        y = math.radians(self.yaw)
        lx, lz = round(math.cos(y)), round(math.sin(y))
        return Heading.of_delta(int(lx), int(lz))

    @property
    def right(self) -> "Heading":
        return self.left.opposite

    @classmethod
    def of_delta(cls, dx: int, dz: int) -> "Heading":
        for h in cls:
            if h.dx == dx and h.dz == dz:
                return h
        raise ValueError(f"({dx}, {dz}) is not a cardinal step")

    @classmethod
    def from_yaw(cls, yaw: float) -> "Heading":
        return cls.from_cardinal(cardinal_from_yaw(yaw))

    @classmethod
    def from_cardinal(cls, c: Cardinal) -> "Heading":
        return {Cardinal.SOUTH: cls.SOUTH, Cardinal.WEST: cls.WEST, Cardinal.NORTH: cls.NORTH, Cardinal.EAST: cls.EAST}[c]

    @classmethod
    def parse(cls, v: "Heading | Cardinal | str | float | int") -> "Heading":
        if isinstance(v, Heading):
            return v
        if isinstance(v, Cardinal):
            return cls.from_cardinal(v)
        if isinstance(v, (int, float)):
            return cls.from_yaw(float(v))
        return cls[str(v).upper()]

    def step(self, b: BlockPos, n: int = 1, dy: int = 0) -> BlockPos:
        return b.offset(self.dx * n, dy, self.dz * n)


@dataclass(frozen=True)
class BlockFace:
    """One face of one block: what a break targets, and what a placement clicks against."""

    block: BlockPos
    face: Face

    @property
    def adjacent(self) -> BlockPos:
        """The cell a block placed against this face would occupy."""
        dx, dy, dz = self.face.normal
        return self.block.offset(dx, dy, dz)

    def center(self, inset: float = 0.0) -> Vec3:
        """Centre of the face, pulled ``inset`` blocks into the block (keeps rays on this block)."""
        dx, dy, dz = self.face.normal
        return Vec3(self.block.x + 0.5 + dx * (0.5 - inset), self.block.y + 0.5 + dy * (0.5 - inset), self.block.z + 0.5 + dz * (0.5 - inset))

    def aim_points(self, inset: float = 0.02, spread: float = 0.3, *, bias_up: float = 0.0) -> list[Vec3]:
        """Centre first, then four points ``spread`` from it within the face plane.

        ``bias_up`` shifts side-face points up (positive) or down (negative) along Y, e.g. to
        aim at the lower half of a bridge block's side face.
        """
        c = self.center(inset)
        dx, dy, dz = self.face.normal
        if dy != 0:
            axes = ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0))
        elif dx != 0:
            axes = ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        else:
            axes = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        base = Vec3(c.x, c.y + (bias_up if dy == 0 else 0.0), c.z)
        pts = [base]
        for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ox = (axes[0][0] * a + axes[1][0] * b) * spread
            oy = (axes[0][1] * a + axes[1][1] * b) * spread
            oz = (axes[0][2] * a + axes[1][2] * b) * spread
            pts.append(Vec3(base.x + ox, base.y + oy, base.z + oz))
        return pts


# --- the player's body ---------------------------------------------------------------------------------------


def eye_position(feet: Vec3, eye_height: float) -> Vec3:
    return Vec3(feet.x, feet.y + eye_height, feet.z)


def footprint_columns(feet: Vec3, width: float) -> set[tuple[int, int]]:
    """Block columns (x, z) the player's hitbox overlaps (touching an edge does not count)."""
    h = width / 2.0
    xs = range(math.floor(feet.x - h + EPS), math.floor(feet.x + h - EPS) + 1)
    zs = range(math.floor(feet.z - h + EPS), math.floor(feet.z + h - EPS) + 1)
    return {(x, z) for x in xs for z in zs}


def body_cells(feet: Vec3, width: float, height: float) -> set[BlockPos]:
    """Cells the player's hitbox occupies."""
    ys = range(math.floor(feet.y + EPS), math.floor(feet.y + height - EPS) + 1)
    return {BlockPos(x, y, z) for (x, z) in footprint_columns(feet, width) for y in ys}


def underfoot_cells(feet: Vec3, width: float) -> set[BlockPos]:
    """Cells that carry the player: below every footprint column (and the feet cell of a slab or a jump)."""
    ys = {math.floor(feet.y - 1e-3), math.floor(feet.y + EPS) - 1}
    return {BlockPos(x, y, z) for (x, z) in footprint_columns(feet, width) for y in ys}


def overhead_cells(feet: Vec3, width: float, height: float) -> set[BlockPos]:
    """Cells directly above the head in every footprint column."""
    y = math.floor(feet.y + height - EPS) + 1
    return {BlockPos(x, y, z) for (x, z) in footprint_columns(feet, width)}


def feet_block(feet: Vec3) -> BlockPos:
    return BlockPos(math.floor(feet.x), math.floor(feet.y + 1e-3), math.floor(feet.z))


def cell_feet_center(cell: BlockPos) -> Vec3:
    """Where the feet stand when centred in ``cell`` (on the block below it)."""
    return Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5)


COLUMN_FIT_MARGIN = 0.05
"""Blocks the hitbox keeps inside the cell's column under :func:`column_fit_tol`."""


def column_fit_tol(width: float, margin: float = COLUMN_FIT_MARGIN) -> float:
    """Arrival tolerance around a cell's centre that keeps the whole hitbox (``width`` wide)
    inside that cell's column. A walk that steps off a support INTO a column (off a pillar, down
    a water column) must use it: with a looser tolerance the walk can stop with the hitbox still
    over the support's edge, so the player stays up (or lands beside the water). The continuous
    gait (2026-10-06) brakes on the goal instead of gliding past it, which made the old 0.3-0.4
    tolerances leave the player standing on pillar tops (2026-10-07, DECISIONS)."""
    return max(0.0, 0.5 - width / 2.0 - margin)


def horizontal_distance(a: Vec3, b: Vec3) -> float:
    return math.hypot(a.x - b.x, a.z - b.z)


# --- rays and faces --------------------------------------------------------------------------------------------------


def ray_box(origin: Vec3, direction: Vec3, lo: Vec3, hi: Vec3) -> tuple[float, Face] | None:
    """Slab-method ray/box test. Returns (entry distance along the unit ray, entry face) or None.

    A ray starting inside the box returns None (no entry face).
    """
    n = direction.length()
    if n < EPS:
        return None
    d = (direction.x / n, direction.y / n, direction.z / n)
    o = (origin.x, origin.y, origin.z)
    lows = (lo.x, lo.y, lo.z)
    highs = (hi.x, hi.y, hi.z)
    t_near, t_far = -math.inf, math.inf
    face: Face | None = None
    for axis in range(3):
        if abs(d[axis]) < EPS:
            if o[axis] < lows[axis] or o[axis] > highs[axis]:
                return None
            continue
        t1 = (lows[axis] - o[axis]) / d[axis]
        t2 = (highs[axis] - o[axis]) / d[axis]
        entering_low = t1 < t2
        tn, tf = (t1, t2) if entering_low else (t2, t1)
        if tn > t_near:
            t_near = tn
            normal = [0, 0, 0]
            normal[axis] = -1 if entering_low else 1
            face = Face.from_normal((normal[0], normal[1], normal[2]))
        t_far = min(t_far, tf)
        if t_near > t_far:
            return None
    if t_far < 0 or t_near < 0 or face is None:
        return None
    return t_near, face


def block_box(b: BlockPos) -> tuple[Vec3, Vec3]:
    return Vec3(b.x, b.y, b.z), Vec3(b.x + 1, b.y + 1, b.z + 1)


def hit_face(eye: Vec3, facing: Facing, block: BlockPos) -> tuple[float, Face] | None:
    """Where the crosshair ray from ``eye`` along ``facing`` enters ``block`` (full cube)."""
    lo, hi = block_box(block)
    return ray_box(eye, facing.direction(), lo, hi)


def visible_faces(eye: Vec3, block: BlockPos) -> list[Face]:
    """Faces whose outer side the eye is on (only these can be clicked or seen)."""
    out = []
    for f in Face:
        c = BlockFace(block, f).center()
        dx, dy, dz = f.normal
        if (eye.x - c.x) * dx + (eye.y - c.y) * dy + (eye.z - c.z) * dz > EPS:
            out.append(f)
    return out


def distance_to_block(eye: Vec3, block: BlockPos) -> float:
    """Distance from the eye to the nearest point of the block's cube."""
    lo, hi = block_box(block)
    cx = min(max(eye.x, lo.x), hi.x)
    cy = min(max(eye.y, lo.y), hi.y)
    cz = min(max(eye.z, lo.z), hi.z)
    return math.dist((eye.x, eye.y, eye.z), (cx, cy, cz))


def aim_candidates(eye: Vec3, block: BlockPos, *, faces: Iterable[Face] | None = None, inset: float = 0.02) -> list[tuple[Face, Vec3]]:
    """Aim points on the visible faces of ``block``, nearest face first, centre point first."""
    fs = list(faces) if faces is not None else visible_faces(eye, block)
    fs.sort(key=lambda f: math.dist((eye.x, eye.y, eye.z), _xyz(BlockFace(block, f).center())))
    out: list[tuple[Face, Vec3]] = []
    for f in fs:
        for p in BlockFace(block, f).aim_points(inset=inset):
            out.append((f, p))
    return out


def _xyz(v: Vec3) -> tuple[float, float, float]:
    return (v.x, v.y, v.z)


def facing_toward(eye: Vec3, point: Vec3, fallback_yaw: float = 0.0) -> Facing:
    """F3 facing from ``eye`` toward ``point``; straight up or down keeps ``fallback_yaw``."""
    if math.hypot(point.x - eye.x, point.z - eye.z) < 1e-9:
        if abs(point.y - eye.y) < 1e-9:
            raise ValueError("facing undefined for coincident points")
        return Facing(fallback_yaw, -90.0 if point.y > eye.y else 90.0)
    return facing_to(eye, point)


def angular_error(a: Facing, b: Facing) -> tuple[float, float]:
    """(yaw error, pitch error) taking ``a`` to ``b``, shortest way round in yaw."""
    return wrap_degrees(b.yaw - a.yaw), b.pitch - a.pitch


# --- sweeps ----------------------------------------------------------------------------------------------------------


def parabolic_peak(xs: Sequence[float], ys: Sequence[float | None]) -> tuple[float, float] | None:
    """Peak (x, y) of sampled values: the centre of a flat-topped maximum, otherwise a
    three-point parabolic refinement around the single maximum.

    ``xs`` must be evenly spaced (angles of a sweep, unwrapped); ``None`` values are skipped.
    """
    pts = [(x, float(y)) for x, y in zip(xs, ys) if y is not None]
    if not pts:
        return None
    top = max(p[1] for p in pts)
    i = next(k for k, p in enumerate(pts) if p[1] == top)
    j = i
    while j + 1 < len(pts) and pts[j + 1][1] == top:
        j += 1
    if j > i:
        return (pts[i][0] + pts[j][0]) / 2.0, top
    x1, y1 = pts[i]
    if 0 < i < len(pts) - 1:
        x0, y0 = pts[i - 1]
        x2, y2 = pts[i + 1]
        denom = y0 - 2 * y1 + y2
        if abs(denom) > EPS and abs((x2 - x1) - (x1 - x0)) < 1e-6:
            off = 0.5 * (y0 - y2) / denom
            off = max(-0.5, min(0.5, off))
            step = x1 - x0
            return x1 + off * step, y1 - 0.25 * (y0 - y2) * off
    return x1, y1


# -- detection geometry (skills) -----------------------------------------------------------------------------------


def nearest(dets: list[Detection]) -> Detection | None:
    with_d = [d for d in dets if d.distance_est is not None]
    if with_d:
        return min(with_d, key=lambda d: d.distance_est)  # type: ignore[arg-type,return-value]
    return dets[0] if dets else None


def bearing_of(snap: "Snapshot", d: Detection) -> float | None:
    if d.world_yaw is not None:
        return d.world_yaw
    if d.yaw_offset_deg is not None and snap.facing is not None:
        return wrap_degrees(snap.facing.yaw + d.yaw_offset_deg)
    return None


def estimate_position(mc: "MotorContext", snap: "Snapshot", d: Detection) -> Vec3 | None:
    """World position of a detection from the eye, its bearing, pitch offset and distance."""
    pos, f = snap.position, snap.facing
    if pos is None or f is None or d.distance_est is None:
        return None
    yaw = bearing_of(snap, d)
    if yaw is None:
        return None
    pitch = f.pitch + (d.pitch_offset_deg or 0.0)
    eye = mc.eye(pos)
    dv = Facing(yaw, pitch).direction()
    return Vec3(eye.x + dv.x * d.distance_est, eye.y + dv.y * d.distance_est, eye.z + dv.z * d.distance_est)


def horizontal_gap(feet: Vec3, point: Vec3) -> float:
    return math.hypot(point.x - feet.x, point.z - feet.z)


def cell_gap(feet: Vec3, point: Vec3) -> float:
    """Horizontal gap from the feet to the block cell containing ``point``."""
    cx, cz = math.floor(point.x), math.floor(point.z)
    gx = max(cx - feet.x, 0.0, feet.x - (cx + 1))
    gz = max(cz - feet.z, 0.0, feet.z - (cz + 1))
    return math.hypot(gx, gz)
