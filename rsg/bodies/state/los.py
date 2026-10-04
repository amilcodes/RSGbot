"""Python mirror of the bridge's line-of-sight geometry (``bridge/mineflayer/lib/los.mjs``).

Same algorithms, same tie-breaking, same Mineflayer conventions (radians, yaw 0 = north, CCW,
pitch up-positive), so a teacher's full-state labels can be LOS-annotated offline, the in-process
fake bridge can filter honestly, and both implementations are checked against the shared fixture
``bridge/mineflayer/test/fixtures/los_cases.json`` and against each other on random cases.

A classifier maps a voxel to ``Cell(kind, name)`` (kind ``pass`` / ``mark`` / ``stop``) or None
when the voxel is not loaded (rays end there and segments are not clear: fail closed).
"""

import math
from dataclasses import dataclass
from typing import Callable, Literal

PASS = "pass"
MARK = "mark"
STOP = "stop"
EPS = 1e-9

Vec = tuple[float, float, float]
Box = tuple[float, float, float, float, float, float]


@dataclass(frozen=True)
class Cell:
    kind: Literal["pass", "mark", "stop"]
    name: str


Classifier = Callable[[int, int, int], Cell | None]


@dataclass(frozen=True)
class Hit:
    x: int
    y: int
    z: int
    name: str
    face: str | None
    dist: float


@dataclass(frozen=True)
class RayResult:
    hit: Hit | None
    marks: tuple[Hit, ...]
    exit: Literal["hit", "range", "below", "unloaded"]
    dist: float


@dataclass(frozen=True)
class CameraBasisMf:
    f: Vec
    r: Vec
    u: Vec


@dataclass(frozen=True)
class Tangents:
    tx: float
    ty: float


def view_direction(yaw: float, pitch: float) -> Vec:
    cp = math.cos(pitch)
    return (-math.sin(yaw) * cp, math.sin(pitch), -math.cos(yaw) * cp)


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _norm(a: Vec) -> Vec:
    n = math.sqrt(_dot(a, a))
    return (a[0] / n, a[1] / n, a[2] / n) if n > 0 else (0.0, 0.0, 0.0)


def camera_basis(yaw: float, pitch: float) -> CameraBasisMf:
    f = view_direction(yaw, pitch)
    r = (math.cos(yaw), 0.0, -math.sin(yaw))
    u = (r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0])
    return CameraBasisMf(f, r, u)


def frustum_tangents(vfov_deg: float, aspect: float) -> Tangents:
    ty = math.tan(math.radians(vfov_deg) / 2.0)
    return Tangents(ty * aspect, ty)


def to_camera(eye: Vec, b: CameraBasisMf, p: Vec) -> Vec:
    d = _sub(p, eye)
    return (_dot(d, b.r), _dot(d, b.u), _dot(d, b.f))


def point_in_frustum(eye: Vec, b: CameraBasisMf, p: Vec, tan: Tangents, near: float = 0.05) -> bool:
    x, y, z = to_camera(eye, b, p)
    if z <= near:
        return False
    return abs(x) <= z * tan.tx + EPS and abs(y) <= z * tan.ty + EPS


def box_in_frustum(eye: Vec, b: CameraBasisMf, box: Box, tan: Tangents, near: float = 0.05) -> bool:
    x0, y0, z0, x1, y1, z1 = box
    if x0 <= eye[0] <= x1 and y0 <= eye[1] <= y1 and z0 <= eye[2] <= z1:
        return True
    corners = [to_camera(eye, b, (x, y, z)) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    planes: tuple[Callable[[Vec], float], ...] = (
        lambda c: c[2] - near,
        lambda c: c[2] * tan.tx - c[0],
        lambda c: c[2] * tan.tx + c[0],
        lambda c: c[2] * tan.ty - c[1],
        lambda c: c[2] * tan.ty + c[1],
    )
    return not any(all(plane(c) < 0 for c in corners) for plane in planes)


_FACES = {
    0: {1: "west", -1: "east"},
    1: {1: "down", -1: "up"},
    2: {1: "north", -1: "south"},
}


def raycast(origin: Vec, direction: Vec, max_dist: float, classify: Classifier, min_y: float = -math.inf) -> RayResult:
    """Voxel traversal (Amanatides & Woo) with the bridge's tie-breaking (x, then y, then z)."""
    d = _norm(direction)
    cell = [math.floor(origin[0]), math.floor(origin[1]), math.floor(origin[2])]
    step = [1 if v > 0 else -1 if v < 0 else 0 for v in d]
    t_delta = [abs(1.0 / v) if v != 0 else math.inf for v in d]
    t_max: list[float] = []
    for i in range(3):
        o, v, c = origin[i], d[i], math.floor(origin[i])
        if v > 0:
            t_max.append((c + 1 - o) / v)
        elif v < 0:
            t_max.append((c - o) / v)
        else:
            t_max.append(math.inf)
    t = 0.0
    face: str | None = None
    marks: list[Hit] = []
    seen: set[tuple[int, int, int]] = set()
    for _ in range(100000):
        if t > max_dist:
            break
        x, y, z = cell
        if y < min_y:
            return RayResult(None, tuple(marks), "below", t)
        cls = classify(x, y, z)
        if cls is None:
            return RayResult(None, tuple(marks), "unloaded", t)
        if cls.kind == STOP:
            return RayResult(Hit(x, y, z, cls.name, face, t), tuple(marks), "hit", t)
        if cls.kind == MARK and (x, y, z) not in seen:
            seen.add((x, y, z))
            marks.append(Hit(x, y, z, cls.name, face, t))
        if t_max[0] <= t_max[1] and t_max[0] <= t_max[2]:
            axis = 0
        elif t_max[1] <= t_max[2]:
            axis = 1
        else:
            axis = 2
        cell[axis] += step[axis]
        t = t_max[axis]
        t_max[axis] += t_delta[axis]
        face = _FACES[axis][step[axis]]
    return RayResult(None, tuple(marks), "range", max_dist)


def segment_clear(a: Vec, b: Vec, classify: Classifier) -> bool:
    delta = _sub(b, a)
    dist = math.sqrt(_dot(delta, delta))
    if dist < EPS:
        return True
    r = raycast(a, delta, dist, classify)
    if r.exit == "unloaded":
        return False
    return not (r.hit is not None and r.hit.dist < dist - EPS)


def entity_box(pos: Vec, width: float, height: float) -> Box:
    w = width / 2.0
    return (pos[0] - w, pos[1], pos[2] - w, pos[0] + w, pos[1] + height, pos[2] + w)


def sample_points(box: Box) -> list[Vec]:
    c = ((box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2)
    pts = [c]
    for x in (box[0], box[3]):
        for y in (box[1], box[4]):
            for z in (box[2], box[5]):
                pts.append((c[0] + (x - c[0]) * 0.9, c[1] + (y - c[1]) * 0.9, c[2] + (z - c[2]) * 0.9))
    return pts


def within_entity_render_distance(eye: Vec, pos: Vec, width: float, height: float, base: float, scaling: float) -> bool:
    avg = (width + height + width) / 3.0
    if not math.isfinite(avg):
        avg = 1.0
    limit = avg * base * scaling
    d = _sub(pos, eye)
    return _dot(d, d) < limit * limit


@dataclass(frozen=True)
class Visibility:
    in_frustum: bool
    in_range: bool
    visible_fraction: float


def entity_visibility(
    eye: Vec,
    b: CameraBasisMf,
    tan: Tangents,
    pos: Vec,
    width: float,
    height: float,
    base: float,
    scaling: float,
    classify: Classifier,
    max_distance: float | None = None,
) -> Visibility:
    box = entity_box(pos, width, height)
    in_frustum = box_in_frustum(eye, b, box, tan)
    d = _sub(pos, eye)
    in_range = within_entity_render_distance(eye, pos, width, height, base, scaling) and (
        max_distance is None or math.sqrt(_dot(d, d)) <= max_distance
    )
    if not in_frustum or not in_range:
        return Visibility(in_frustum, in_range, 0.0)
    pts = sample_points(box)
    clear = sum(1 for p in pts if point_in_frustum(eye, b, p, tan) and segment_clear(eye, p, classify))
    return Visibility(in_frustum, in_range, clear / len(pts))


def grid_ray(b: CameraBasisMf, tan: Tangents, i: int, j: int, grid_w: int, grid_h: int) -> Vec:
    sx = (((i + 0.5) / grid_w) * 2 - 1) * tan.tx
    sy = (1 - ((j + 0.5) / grid_h) * 2) * tan.ty
    return _norm(tuple(b.f[k] + sx * b.r[k] + sy * b.u[k] for k in range(3)))  # type: ignore[arg-type]


@dataclass(frozen=True)
class SurfaceBlock:
    pos: tuple[int, int, int]
    name: str
    face: str | None
    distance: float


@dataclass(frozen=True)
class Surface:
    blocks: tuple[SurfaceBlock, ...]
    truncated: bool
    void_rays: tuple[tuple[Vec, float], ...]


def visible_surface(
    eye: Vec,
    b: CameraBasisMf,
    tan: Tangents,
    classify: Classifier,
    *,
    grid_w: int,
    grid_h: int,
    max_dist: float,
    budget: int,
    min_y: float = -math.inf,
) -> Surface:
    by_key: dict[tuple[int, int, int], SurfaceBlock] = {}
    voids: list[tuple[Vec, float]] = []
    for j in range(grid_h):
        for i in range(grid_w):
            direction = grid_ray(b, tan, i, j, grid_w, grid_h)
            r = raycast(eye, direction, max_dist, classify, min_y)
            found = list(r.marks) + ([r.hit] if r.hit is not None else [])
            for h in found:
                key = (h.x, h.y, h.z)
                prev = by_key.get(key)
                if prev is None or h.dist < prev.distance:
                    by_key[key] = SurfaceBlock(key, h.name, h.face, h.dist)
            if r.exit == "below":
                voids.append((direction, r.dist))
    # Distances are quantised to 1e-9 for ordering so libm ulp differences cannot flip ties (as in los.mjs).
    blocks = sorted(by_key.values(), key=lambda s: (math.floor(s.distance * 1e9 + 0.5), s.pos[0], s.pos[1], s.pos[2]))
    return Surface(tuple(blocks[:budget]), len(blocks) > budget, tuple(voids))
