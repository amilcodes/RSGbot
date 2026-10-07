"""Pure geometry of the endgame set pieces (no I/O; unit-tested on its own).

Conventions are :mod:`rsg.core.units` (F3 yaw: 0 = +Z south, 90 = -X west; pitch positive
looking down). Contents:

* bearings: :func:`point_along`, :func:`baseline_point`, :func:`bearing_to`;
* stronghold chunks: :func:`dig_spot` (chunk-relative dig cell centre), :func:`chunk_of`;
* the End portal frame ring: :func:`frame_ring`, :func:`fit_frame_ring`, :func:`ring_interior`;
* range scans of stronghold rooms: :class:`ScanRay`, :class:`Exit`, :func:`find_exits`,
  :func:`scan_centroid`, :func:`indentations`, :func:`hidden_room_sides`;
* the End: :func:`ring_intersections` (bearing ray against the pillar ring),
  :func:`ballistic_pitch` / :func:`simulate_shot` (vanilla projectile integration),
  :func:`melee_stances` beside a perched head, :func:`ring_waypoint`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from rsg.core.units import BlockPos, Vec3, wrap_degrees


# --- bearings ------------------------------------------------------------------------------------------------


def direction_xz(yaw: float) -> tuple[float, float]:
    """Unit horizontal vector of an F3 yaw."""
    r = math.radians(yaw)
    return -math.sin(r), math.cos(r)


def point_along(x: float, z: float, yaw: float, distance: float) -> tuple[float, float]:
    """The point ``distance`` blocks from (x, z) along ``yaw``."""
    dx, dz = direction_xz(yaw)
    return x + dx * distance, z + dz * distance


def bearing_to(x: float, z: float, tx: float, tz: float) -> float:
    """F3 yaw from (x, z) toward (tx, tz)."""
    return wrap_degrees(math.degrees(math.atan2(-(tx - x), tz - z)))


def baseline_point(x: float, z: float, bearing: float, distance: float, side: int) -> tuple[float, float]:
    """A point ``distance`` blocks across ``bearing`` (``side`` +1 = to the right, -1 = left)."""
    return point_along(x, z, wrap_degrees(bearing + 90.0 * (1 if side >= 0 else -1)), distance)


def angle_between(a: float, b: float) -> float:
    """Absolute difference of two yaws in degrees (0..180)."""
    return abs(wrap_degrees(a - b))


# --- stronghold chunks -------------------------------------------------------------------------------------------


def chunk_of(x: float, z: float) -> tuple[int, int]:
    return math.floor(x) >> 4, math.floor(z) >> 4


def dig_spot(chunk: tuple[int, int], offset: tuple[int, int]) -> tuple[float, float]:
    """Centre of the dig cell at chunk-relative ``offset`` (fact ``stronghold.staircase_chunk_offset``)."""
    return chunk[0] * 16 + offset[0] + 0.5, chunk[1] * 16 + offset[1] + 0.5


# --- End portal frame ring ------------------------------------------------------------------------------------------


def frame_ring(center: tuple[int, int], y: int) -> list[BlockPos]:
    """The twelve frame cells around a 3x3 portal interior centred on ``center``."""
    cx, cz = center
    out = [BlockPos(cx + i, y, cz - 2) for i in (-1, 0, 1)]
    out += [BlockPos(cx + 2, y, cz + i) for i in (-1, 0, 1)]
    out += [BlockPos(cx + i, y, cz + 2) for i in (1, 0, -1)]
    out += [BlockPos(cx - 2, y, cz + i) for i in (1, 0, -1)]
    return out


def ring_interior(center: tuple[int, int], y: int) -> list[BlockPos]:
    cx, cz = center
    return [BlockPos(cx + dx, y, cz + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1)]


def fit_frame_ring(
    cells: Iterable[BlockPos],
    *,
    outside: Iterable[tuple[int, int]] = (),
    prefer: tuple[float, float] | None = None,
    viewer: tuple[float, float] | None = None,
) -> tuple[tuple[int, int], int, int] | None:
    """Best ring centre for observed frame cells: ``((cx, cz), y, matched)``.

    Every candidate centre within two blocks of an observed cell is tried; the one whose ring
    contains the most observed cells at the most common level wins. One side's three frames
    alone fit two rings (one on each side of them): a candidate whose footprint (frames and
    interior) covers a column in ``outside`` (where the player stands) is dropped, and ties go
    to the centre nearest ``prefer`` (a point known to be inside, e.g. a recorded centre or
    portal detections); without one, to the centre farthest from ``viewer`` (the frames seen
    from outside are the near side, so the ring lies beyond them); else nearest the cells'
    mean. ``None`` without cells.
    """
    pts = list(cells)
    if not pts:
        return None
    ys: dict[int, int] = {}
    for p in pts:
        ys[p.y] = ys.get(p.y, 0) + 1
    y = max(ys, key=lambda k: (ys[k], -k))
    level = {(p.x, p.z) for p in pts if p.y == y}
    mx = sum(p[0] for p in level) / len(level)
    mz = sum(p[1] for p in level) / len(level)
    ref = prefer if prefer is not None else (mx, mz)
    out = set(outside)
    best: tuple[int, float, tuple[int, int]] | None = None
    cands = sorted({(x + dx, z + dz) for (x, z) in level for dx in range(-2, 3) for dz in range(-2, 3)})
    for c in cands:
        ring = {(b.x, b.z) for b in frame_ring(c, y)}
        footprint = ring | {(c[0] + dx, c[1] + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1)}
        if footprint & out:
            continue
        n = len(ring & level)
        if prefer is not None:
            d = math.hypot(c[0] + 0.5 - ref[0], c[1] + 0.5 - ref[1])
        elif viewer is not None:
            d = -math.hypot(c[0] + 0.5 - viewer[0], c[1] + 0.5 - viewer[1])
        else:
            d = math.hypot(c[0] - mx, c[1] - mz)
        if best is None or n > best[0] or (n == best[0] and d < best[1] - 1e-9):
            best = (n, d, c)
    if best is None:
        return None
    return best[2], y, best[0]


# --- stronghold room scans ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScanRay:
    """One ray of a room range scan: yaw, horizontal distance to the targeted block (None: nothing
    within the F3 targeted-block range), and the block id."""

    yaw: float
    distance: float | None
    block_id: str | None = None
    hit: BlockPos | None = None


@dataclass(frozen=True)
class Exit:
    """An opening seen in a scan: its centre yaw, angular width and the wall distance beside it."""

    yaw: float
    width_deg: float
    wall_distance: float
    depth: float  # how far the rays reach through it (None-rays count as the scan range)
    rays: int


def _wrap_index(i: int, n: int) -> int:
    return i % n


def find_exits(rays: Sequence[ScanRay], *, far: float, min_extra: float, min_rays: int = 2) -> list[Exit]:
    """Openings of a full-circle scan: runs of rays that reach at least ``min_extra`` blocks past
    the wall distance around them (a ray with no target counts as ``far``).

    The wall distance of a run is the smaller of the median distances of the rays just outside
    it on either side, so a doorway in a short wall and a long corridor are both found.
    """
    n = len(rays)
    if n < 4:
        return []
    dist = [r.distance if r.distance is not None else far for r in rays]
    srt = sorted(dist)
    base = srt[len(srt) // 4]  # a low quantile: the near walls
    long = [d > base + min_extra for d in dist]
    if all(long) or not any(long):
        return []
    start = next(i for i in range(n) if not long[i])
    exits: list[Exit] = []
    i = 0
    while i < n:
        k = _wrap_index(start + i, n)
        if not long[k]:
            i += 1
            continue
        run = []
        while i < n and long[_wrap_index(start + i, n)]:
            run.append(_wrap_index(start + i, n))
            i += 1
        if len(run) < min_rays:
            continue
        left = [dist[_wrap_index(run[0] - j, n)] for j in (1, 2)]
        right = [dist[_wrap_index(run[-1] + j, n)] for j in (1, 2)]
        wall = min(sorted(left)[0], sorted(right)[0])
        ys = [rays[j].yaw for j in run]
        ref = ys[0]
        unwrapped = [ref + wrap_degrees(y - ref) for y in ys]
        mid = wrap_degrees(sum(unwrapped) / len(unwrapped))
        width = abs(unwrapped[-1] - unwrapped[0]) + (abs(wrap_degrees(rays[1].yaw - rays[0].yaw)) if n > 1 else 0.0)
        depth = sorted(dist[j] for j in run)[len(run) // 2]
        exits.append(Exit(yaw=mid, width_deg=width, wall_distance=wall, depth=depth, rays=len(run)))
    return exits


AXES: tuple[float, ...] = (0.0, 90.0, 180.0, -90.0)


def axis_walls(rays: Sequence[ScanRay], *, far: float, half_deg: float = 40.0, quantile: float = 0.25) -> dict[float, float]:
    """Distance to the wall along each axis direction: a low quantile of the rays within
    ``half_deg`` of the axis, projected onto it (``d * cos``; doorway rays are the long tail)."""
    out: dict[float, float] = {}
    for axis in AXES:
        proj = sorted((r.distance if r.distance is not None else far) * math.cos(math.radians(wrap_degrees(r.yaw - axis))) for r in rays if abs(wrap_degrees(r.yaw - axis)) <= half_deg)
        if proj:
            out[axis] = proj[min(len(proj) - 1, int(len(proj) * quantile))]
    return out


def room_center(x: float, z: float, walls: dict[float, float]) -> tuple[float, float]:
    """Midpoint between opposite walls (F3 yaw axes: 0 = +Z, 90 = -X, 180 = -Z, -90 = +X)."""
    cx, cz = x, z
    if -90.0 in walls and 90.0 in walls:
        cx = x + (walls[-90.0] - walls[90.0]) / 2.0
    if 0.0 in walls and 180.0 in walls:
        cz = z + (walls[0.0] - walls[180.0]) / 2.0
    return cx, cz


def axis_exits(rays: Sequence[ScanRay], *, far: float, min_extra: float, door_half_deg: float = 25.0, flank_deg: float = 45.0, min_rays: int = 2) -> list[Exit]:
    """Openings of a full-circle scan in an axis-aligned structure (stronghold pieces and their
    doorways run along X and Z).

    For each axis direction the wall distance is read from the flanking rays (``door_half_deg``
    to ``flank_deg`` off the axis), projected onto the axis (``d * cos``: constant along a flat
    wall, wherever the player stands in the room); an opening is at least ``min_rays`` rays
    within ``door_half_deg`` of the axis whose projected reach exceeds that wall by
    ``min_extra`` (a ray with no target counts as ``far``). The smaller of the two flanks'
    medians is the wall, so a doorway that spills into one flank (the player off-centre) is
    still found.
    """
    out: list[Exit] = []
    for axis in AXES:
        door, left, right = [], [], []
        for r in rays:
            dy = wrap_degrees(r.yaw - axis)
            if abs(dy) > flank_deg:
                continue
            reach = (r.distance if r.distance is not None else far) * math.cos(math.radians(dy))
            if abs(dy) < door_half_deg:
                door.append((dy, reach))
            elif dy > 0:
                left.append(reach)
            else:
                right.append(reach)
        flanks = [sorted(f)[len(f) // 2] for f in (left, right) if f]
        if not flanks or not door:
            continue
        wall = min(flanks)
        opening = [(dy, reach) for dy, reach in door if reach > wall + min_extra]
        if len(opening) < min_rays:
            continue
        depth = sorted(reach for _, reach in opening)[len(opening) // 2]
        width = (max(dy for dy, _ in opening) - min(dy for dy, _ in opening)) if len(opening) > 1 else 0.0
        out.append(Exit(yaw=wrap_degrees(axis), width_deg=width, wall_distance=wall, depth=depth, rays=len(opening)))
    return out


def scan_centroid(origin: tuple[float, float], rays: Sequence[ScanRay], *, clip: float) -> tuple[float, float]:
    """Mean of the ray end points (each clipped to ``clip`` blocks): a robust room-centre estimate."""
    xs, zs = [], []
    for r in rays:
        d = min(r.distance if r.distance is not None else clip, clip)
        x, z = point_along(origin[0], origin[1], r.yaw, d)
        xs.append(x)
        zs.append(z)
    if not xs:
        return origin
    return sum(xs) / len(xs), sum(zs) / len(zs)


def indentations(rays: Sequence[ScanRay], *, min_depth: float = 0.6, max_depth: float = 1.6) -> list[float]:
    """Yaws where the wall steps back by about one block over a short run (a recessed niche):
    the 'indentation' of the hidden-room rule.

    A ray counts when it reaches ``min_depth``..``max_depth`` blocks farther than the mean of
    its two neighbours (a local bump, so the smooth growth of distance along a flat wall seen
    obliquely does not count) and both neighbours read a wall.
    """
    n = len(rays)
    out: list[float] = []
    for i, r in enumerate(rays):
        a, b = rays[(i - 1) % n], rays[(i + 1) % n]
        if r.distance is None or a.distance is None or b.distance is None:
            continue
        bump = r.distance - (a.distance + b.distance) / 2.0
        if min_depth <= bump <= max_depth:
            out.append(r.yaw)
    return out


def hidden_room_sides(entry_heading_yaw: float, exits: Sequence[Exit], notches: Sequence[float], *, five_way_min_exits: int = 3) -> list[float]:
    """Yaws of flush walls that may hide a room, by the five-way hidden-room rule.

    Only a five-way (``five_way_min_exits`` openings or more) entered facing north or west
    (-Z or -X) can have hidden rooms; a flush wall hides one exactly when there is an
    indentation on the same side of the room. Returns, for each side (left / right of the
    entry heading) holding an indentation, the yaw of that side's wall centre.
    """
    if len(exits) < five_way_min_exits:
        return []
    h = wrap_degrees(entry_heading_yaw)
    facing_north = angle_between(h, 180.0) <= 45.0
    facing_west = angle_between(h, 90.0) <= 45.0
    if not (facing_north or facing_west):
        return []
    out: list[float] = []
    for side in (90.0, -90.0):
        wall_yaw = wrap_degrees(h + side)
        if any(angle_between(y, wall_yaw) <= 25.0 for y in notches) and not any(angle_between(e.yaw, wall_yaw) <= 20.0 for e in exits):
            out.append(wall_yaw)
    return out


# --- the End ------------------------------------------------------------------------------------------------------


def ring_intersections(x: float, z: float, yaw: float, radius: float) -> list[float]:
    """Distances (>= 0) along the bearing ray from (x, z) at which it crosses the circle of
    ``radius`` around the origin (the pillar ring), nearest first."""
    dx, dz = direction_xz(yaw)
    b = 2.0 * (x * dx + z * dz)
    c = x * x + z * z - radius * radius
    disc = b * b - 4.0 * c
    if disc < 0:
        return []
    s = math.sqrt(disc)
    return sorted(t for t in ((-b - s) / 2.0, (-b + s) / 2.0) if t >= 0.0)


def simulate_shot(pitch_deg: float, speed: float, gravity: float, drag: float, horizontal: float, *, max_ticks: int = 200) -> float | None:
    """Height (relative to the launch point) at which a projectile launched at ``pitch_deg``
    (positive = down) crosses ``horizontal`` blocks, with the vanilla per-tick integration
    (move, then multiply by the drag, then subtract gravity). ``None`` if it never gets there."""
    p = math.radians(-pitch_deg)
    vx, vy = speed * math.cos(p), speed * math.sin(p)
    x = y = 0.0
    for _ in range(max_ticks):
        nx, ny = x + vx, y + vy
        if nx >= horizontal:
            t = (horizontal - x) / (nx - x) if nx > x else 0.0
            return y + (ny - y) * t
        x, y = nx, ny
        vx *= drag
        vy = vy * drag - gravity
        if vx < 1e-4:
            return None
    return None


def ballistic_pitch(horizontal: float, height: float, speed: float, gravity: float, drag: float, *, max_ticks: int = 200) -> float | None:
    """The flatter launch pitch (degrees, positive down) that puts the projectile at ``height``
    (relative to the launch point) after ``horizontal`` blocks; ``None`` when out of range."""
    if horizontal <= 1e-6:
        return -90.0 if height > 0 else 90.0
    # the pitch reaching highest at this distance; the flatter solution lies below it
    best_p, best_h = None, -math.inf
    p = 89.0
    while p >= -80.0:
        h = simulate_shot(p, speed, gravity, drag, horizontal, max_ticks=max_ticks)
        if h is not None and h > best_h:
            best_p, best_h = p, h
        p -= 1.0
    if best_p is None or best_h < height:
        return None
    hi = best_p  # reaches at least ``height``
    lo = hi
    while True:  # step down (larger pitch) until the shot falls short
        lo = min(89.0, lo + 1.0)
        h = simulate_shot(lo, speed, gravity, drag, horizontal, max_ticks=max_ticks)
        if h is None or h < height or lo >= 89.0:
            break
        hi = lo
    for _ in range(50):
        mid = (lo + hi) / 2.0
        h = simulate_shot(mid, speed, gravity, drag, horizontal, max_ticks=max_ticks)
        if h is not None and h >= height:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def angle_of(x: float, z: float) -> float:
    """Polar angle (degrees, atan2(z, x)) of (x, z) around the origin (the fountain axis)."""
    return math.degrees(math.atan2(z, x))


def on_circle(angle_deg: float, radius: float, center: tuple[float, float] = (0.0, 0.0)) -> tuple[float, float]:
    """The point at polar ``angle_deg`` on the circle of ``radius`` around ``center``."""
    a = math.radians(angle_deg)
    return center[0] + radius * math.cos(a), center[1] + radius * math.sin(a)


def arc_waypoints(from_deg: float, to_deg: float, radius: float, *, step_deg: float = 30.0, center: tuple[float, float] = (0.0, 0.0)) -> list[tuple[float, float]]:
    """Points along the shorter arc of the circle of ``radius`` from polar angle ``from_deg`` to
    ``to_deg`` (exclusive of the start, inclusive of the end), at most ``step_deg`` apart: a
    walk round the island that never crosses the fountain."""
    span = wrap_degrees(to_deg - from_deg)
    n = max(1, int(math.ceil(abs(span) / max(1e-6, step_deg))))
    return [on_circle(from_deg + span * k / n, radius, center) for k in range(1, n + 1)]


def opposite_station_angle(pillar: tuple[float, float], center: tuple[float, float] = (0.0, 0.0)) -> float:
    """Polar angle of the shooting station across the island from ``pillar``: the crystal on a
    wide pillar top shows over the top's edge only at a shallow elevation, i.e. from far away."""
    return wrap_degrees(math.degrees(math.atan2(pillar[1] - center[1], pillar[0] - center[0])) + 180.0)


def crystal_visible_from(distance: float, rise: float, top_radius: float, crystal_height: float) -> bool:
    """Can the top of a crystal (``crystal_height`` above a pillar top of radius ``top_radius``)
    be seen from ``distance`` blocks away (horizontal) and ``rise`` blocks below the pillar top?
    The sight line to the crystal's top must clear the top's near edge."""
    if distance <= top_radius:
        return False
    return (rise + crystal_height) / distance < crystal_height / top_radius


def melee_stances(head: Vec3, body: Vec3, side: float, back: float) -> list[tuple[float, float]]:
    """Standing points beside a perched dragon's head: ``side`` blocks to either side of the
    head's axis and ``back`` blocks toward the body (out of the breath footprint in front)."""
    fx, fz = head.x - body.x, head.z - body.z
    n = math.hypot(fx, fz)
    if n < 1e-6:
        fx, fz, n = 1.0, 0.0, 1.0
    fx, fz = fx / n, fz / n
    px, pz = -fz, fx
    return [(head.x - fx * back + px * side * s, head.z - fz * back + pz * side * s) for s in (1.0, -1.0)]


def ring_waypoint(x: float, z: float, radius: float, *, pillar_count: int, fraction: float) -> tuple[float, float]:
    """A point inside the pillar ring reached between two pillars: the direction from the origin
    toward (x, z) turned half a pillar spacing, at ``fraction`` of the ring radius."""
    a = math.atan2(z, x)
    spacing = 2.0 * math.pi / max(1, pillar_count)
    k = round((a - spacing / 2.0) / spacing)
    mid = k * spacing + spacing / 2.0
    r = radius * fraction
    return r * math.cos(mid), r * math.sin(mid)


@dataclass
class DragonGeometry:
    """Fused positions of a perched dragon from its detections (estimates, not truth)."""

    body: Vec3 | None = None
    head: Vec3 | None = None
    seen_tick: int | None = None
    extra: dict[str, float] = field(default_factory=dict)


__all__ = [
    "DragonGeometry",
    "Exit",
    "ScanRay",
    "angle_between",
    "angle_of",
    "arc_waypoints",
    "ballistic_pitch",
    "crystal_visible_from",
    "on_circle",
    "opposite_station_angle",
    "baseline_point",
    "bearing_to",
    "chunk_of",
    "dig_spot",
    "direction_xz",
    "AXES",
    "axis_exits",
    "axis_walls",
    "room_center",
    "find_exits",
    "fit_frame_ring",
    "frame_ring",
    "hidden_room_sides",
    "indentations",
    "melee_stances",
    "point_along",
    "ring_interior",
    "ring_intersections",
    "ring_waypoint",
    "scan_centroid",
    "simulate_shot",
]
