"""Collision, movement integration and ray casts over a :class:`DimStore`.

Movement follows the vanilla order (clip Y, then X, then Z against every solid block box
the swept box touches), with the step-up rule (``step_height``) and the sneaking edge
guard (a sneaking player on the ground does not move to where nothing within
``sneak_edge_drop`` blocks would support it). Ray casts use Amanatides-Woo voxel
traversal; partial-height blocks (beds, end portal frames) use their real box height.
"""

import math
from dataclasses import dataclass
from typing import Callable, Iterator

from .chunks import DimStore

__all__ = ["AABB", "BlockHit", "collide_move", "has_collision", "line_of_sight", "move_entity", "ray_aabb", "raycast_blocks"]

EPS = 1e-7


@dataclass(frozen=True, slots=True)
class AABB:
    minx: float
    miny: float
    minz: float
    maxx: float
    maxy: float
    maxz: float

    @classmethod
    def of_entity(cls, x: float, y: float, z: float, width: float, height: float) -> "AABB":
        h = width / 2.0
        return cls(x - h, y, z - h, x + h, y + height, z + h)

    def offset(self, dx: float, dy: float, dz: float) -> "AABB":
        return AABB(self.minx + dx, self.miny + dy, self.minz + dz, self.maxx + dx, self.maxy + dy, self.maxz + dz)

    def expand_towards(self, dx: float, dy: float, dz: float) -> "AABB":
        return AABB(
            self.minx + min(dx, 0.0),
            self.miny + min(dy, 0.0),
            self.minz + min(dz, 0.0),
            self.maxx + max(dx, 0.0),
            self.maxy + max(dy, 0.0),
            self.maxz + max(dz, 0.0),
        )

    def inflate(self, a: float, b: float | None = None, c: float | None = None) -> "AABB":
        b = a if b is None else b
        c = a if c is None else c
        return AABB(self.minx - a, self.miny - b, self.minz - c, self.maxx + a, self.maxy + b, self.maxz + c)

    def intersects(self, o: "AABB") -> bool:
        return (
            self.minx < o.maxx - EPS
            and self.maxx > o.minx + EPS
            and self.miny < o.maxy - EPS
            and self.maxy > o.miny + EPS
            and self.minz < o.maxz - EPS
            and self.maxz > o.minz + EPS
        )

    def contains(self, x: float, y: float, z: float) -> bool:
        return self.minx <= x <= self.maxx and self.miny <= y <= self.maxy and self.minz <= z <= self.maxz

    @property
    def center(self) -> tuple[float, float, float]:
        return ((self.minx + self.maxx) / 2, (self.miny + self.maxy) / 2, (self.minz + self.maxz) / 2)


def _block_boxes(store: DimStore, box: AABB) -> Iterator[AABB]:
    solid = store.reg.SOLID
    height = store.reg.HEIGHT
    x0, x1 = math.floor(box.minx), math.floor(box.maxx - EPS)
    y0, y1 = math.floor(box.miny), math.floor(box.maxy - EPS)
    z0, z1 = math.floor(box.minz), math.floor(box.maxz - EPS)
    y0 = max(y0, 0)
    y1 = min(y1, store.height - 1)
    for x in range(x0, x1 + 1):
        for z in range(z0, z1 + 1):
            for y in range(y0, y1 + 1):
                b = store.get(x, y, z)
                if solid[b]:
                    yield AABB(x, y, z, x + 1, y + height[b], z + 1)


def has_collision(store: DimStore, box: AABB) -> bool:
    for bb in _block_boxes(store, box):
        if bb.intersects(box):
            return True
    return False


def _clip(boxes: list[AABB], box: AABB, dx: float, dy: float, dz: float) -> tuple[float, float, float]:
    if dy != 0.0:
        for b in boxes:
            if b.maxx > box.minx + EPS and b.minx < box.maxx - EPS and b.maxz > box.minz + EPS and b.minz < box.maxz - EPS:
                if dy > 0 and b.miny >= box.maxy - EPS:
                    dy = min(dy, b.miny - box.maxy)
                elif dy < 0 and b.maxy <= box.miny + EPS:
                    dy = max(dy, b.maxy - box.miny)
        box = box.offset(0.0, dy, 0.0)
    if dx != 0.0:
        for b in boxes:
            if b.maxy > box.miny + EPS and b.miny < box.maxy - EPS and b.maxz > box.minz + EPS and b.minz < box.maxz - EPS:
                if dx > 0 and b.minx >= box.maxx - EPS:
                    dx = min(dx, b.minx - box.maxx)
                elif dx < 0 and b.maxx <= box.minx + EPS:
                    dx = max(dx, b.maxx - box.minx)
        box = box.offset(dx, 0.0, 0.0)
    if dz != 0.0:
        for b in boxes:
            if b.maxy > box.miny + EPS and b.miny < box.maxy - EPS and b.maxx > box.minx + EPS and b.minx < box.maxx - EPS:
                if dz > 0 and b.minz >= box.maxz - EPS:
                    dz = min(dz, b.minz - box.maxz)
                elif dz < 0 and b.maxz <= box.minz + EPS:
                    dz = max(dz, b.maxz - box.minz)
    return dx, dy, dz


def collide_move(store: DimStore, box: AABB, dx: float, dy: float, dz: float) -> tuple[float, float, float]:
    """Clip a displacement against solid blocks (Y, then X, then Z)."""
    boxes = list(_block_boxes(store, box.expand_towards(dx, dy, dz)))
    return _clip(boxes, box, dx, dy, dz)


@dataclass
class MoveResult:
    dx: float
    dy: float
    dz: float
    on_ground: bool
    hit_horizontal: bool
    hit_ceiling: bool


def move_entity(
    store: DimStore,
    box: AABB,
    dx: float,
    dy: float,
    dz: float,
    *,
    on_ground: bool,
    step_height: float = 0.0,
    sneak_guard: float | None = None,
) -> MoveResult:
    """Full movement step: sneak edge guard, clipping and step-up."""
    if sneak_guard is not None and on_ground and dy <= 0:
        step = 0.05
        while dx != 0.0 and not has_collision(store, box.offset(dx, -sneak_guard, 0.0)):
            dx = 0.0 if abs(dx) < step else dx - math.copysign(step, dx)
        while dz != 0.0 and not has_collision(store, box.offset(0.0, -sneak_guard, dz)):
            dz = 0.0 if abs(dz) < step else dz - math.copysign(step, dz)
        while dx != 0.0 and dz != 0.0 and not has_collision(store, box.offset(dx, -sneak_guard, dz)):
            dx = 0.0 if abs(dx) < step else dx - math.copysign(step, dx)
            dz = 0.0 if abs(dz) < step else dz - math.copysign(step, dz)
    rx, ry, rz = collide_move(store, box, dx, dy, dz)
    clipped_h = abs(rx - dx) > 1e-9 or abs(rz - dz) > 1e-9
    if step_height > 0.0 and clipped_h and (on_ground or (dy < 0 and ry > dy)):
        up = collide_move(store, box, 0.0, step_height, 0.0)[1]
        b2 = box.offset(0.0, up, 0.0)
        hx, _, hz = collide_move(store, b2, dx, 0.0, dz)
        b3 = b2.offset(hx, 0.0, hz)
        down = collide_move(store, b3, 0.0, -up + min(dy, 0.0), 0.0)[1]
        if hx * hx + hz * hz > rx * rx + rz * rz + 1e-9:
            rx, ry, rz = hx, up + down, hz
            clipped_h = abs(rx - dx) > 1e-9 or abs(rz - dz) > 1e-9
    landed = dy < 0 and ry > dy + 1e-9
    return MoveResult(rx, ry, rz, on_ground=landed or (on_ground and abs(ry) < 1e-9 and dy <= 0), hit_horizontal=clipped_h, hit_ceiling=dy > 0 and ry < dy - 1e-9)


# --- ray casts ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BlockHit:
    x: int
    y: int
    z: int
    face: tuple[int, int, int]  # outward normal of the face that was hit
    distance: float
    block: int
    point: tuple[float, float, float]


def ray_aabb(ox: float, oy: float, oz: float, dx: float, dy: float, dz: float, box: AABB) -> float | None:
    """Entry distance of a ray into a box (slab method), or None."""
    tmin, tmax = -math.inf, math.inf
    for o, d, lo, hi in ((ox, dx, box.minx, box.maxx), (oy, dy, box.miny, box.maxy), (oz, dz, box.minz, box.maxz)):
        if abs(d) < 1e-12:
            if o < lo or o > hi:
                return None
        else:
            t1, t2 = (lo - o) / d, (hi - o) / d
            if t1 > t2:
                t1, t2 = t2, t1
            tmin, tmax = max(tmin, t1), min(tmax, t2)
            if tmin > tmax:
                return None
    if tmax < 0:
        return None
    return max(0.0, tmin)


BlockTest = Callable[[int, int], bool]  # (block id, meta) -> counts as a hit


def fluid_surface_height(store: DimStore, x: int, y: int, z: int, b: int, m: int) -> float:
    """The 1.16 fluid shape's top (``FluidState.getHeight``): a full block under the same fluid, else its amount / 9 (a
    source or a falling column 8/9, flowing level L (8 - L) / 9)."""
    if store.get(x, y + 1, z) == b:
        return 1.0
    level = 0 if (m == 0 or m & 8) else m
    return max(1, 8 - level) / 9.0


def raycast_blocks(
    store: DimStore,
    origin: tuple[float, float, float],
    direction: tuple[float, float, float],
    max_dist: float,
    test: BlockTest,
    *,
    fluid_shapes: bool = False,
) -> BlockHit | None:
    """First block along the ray for which ``test(block, meta)`` is true (partial heights respected). ``fluid_shapes``:
    a fluid is hit at its surface (:func:`fluid_surface_height`), not as a full cube (the client's F3 fluid ray: a ray
    grazing a near pool cell's top meets the far cell it was aimed at)."""
    ox, oy, oz = origin
    dx, dy, dz = direction
    n = math.sqrt(dx * dx + dy * dy + dz * dz)
    if n < 1e-12:
        return None
    dx, dy, dz = dx / n, dy / n, dz / n
    x, y, z = math.floor(ox), math.floor(oy), math.floor(oz)
    sx = 1 if dx > 0 else -1
    sy = 1 if dy > 0 else -1
    sz = 1 if dz > 0 else -1
    tdx = abs(1.0 / dx) if abs(dx) > 1e-12 else math.inf
    tdy = abs(1.0 / dy) if abs(dy) > 1e-12 else math.inf
    tdz = abs(1.0 / dz) if abs(dz) > 1e-12 else math.inf
    tmx = ((x + 1 - ox) if dx > 0 else (ox - x)) * tdx if tdx != math.inf else math.inf
    tmy = ((y + 1 - oy) if dy > 0 else (oy - y)) * tdy if tdy != math.inf else math.inf
    tmz = ((z + 1 - oz) if dz > 0 else (oz - z)) * tdz if tdz != math.inf else math.inf
    face = (0, 0, 0)
    t = 0.0
    height = store.reg.HEIGHT
    fluid = store.reg.FLUID
    while t <= max_dist:
        b, m = store.get_full(x, y, z)
        if b and test(b, m):
            h = fluid_surface_height(store, x, y, z, b, m) if fluid_shapes and fluid[b] is not None else height[b]
            if 0.0 < h < 1.0:
                tt = ray_aabb(ox, oy, oz, dx, dy, dz, AABB(x, y, z, x + 1, y + h, z + 1))
                if tt is not None and tt <= max_dist:
                    px, py, pz = ox + dx * tt, oy + dy * tt, oz + dz * tt
                    f = face
                    if abs(py - (y + h)) < 1e-6:
                        f = (0, 1, 0)
                    return BlockHit(x, y, z, f, tt, b, (px, py, pz))
            else:
                return BlockHit(x, y, z, face, t, b, (ox + dx * t, oy + dy * t, oz + dz * t))
        if tmx < tmy and tmx < tmz:
            t = tmx
            tmx += tdx
            x += sx
            face = (-sx, 0, 0)
        elif tmy < tmz:
            t = tmy
            tmy += tdy
            y += sy
            face = (0, -sy, 0)
        else:
            t = tmz
            tmz += tdz
            z += sz
            face = (0, 0, -sz)
    return None


def line_of_sight(store: DimStore, a: tuple[float, float, float], b: tuple[float, float, float]) -> bool:
    """True when no opaque block lies strictly between the two points."""
    dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    if dist < 1e-9:
        return True
    opaque = store.reg.OPAQUE
    tx, ty, tz = math.floor(b[0]), math.floor(b[1]), math.floor(b[2])
    hit = raycast_blocks(store, a, (dx, dy, dz), dist - 1e-6, lambda blk, m: opaque[blk])
    if hit is None:
        return True
    return (hit.x, hit.y, hit.z) == (tx, ty, tz) and hit.distance >= dist - 1.0
