"""Walking routes around known hazards (pure, unit-tested).

The motor's ``walk_to`` refuses to walk on when lava lies within the risk policy's margin
ahead; it does not plan around it. :func:`route_around` turns a straight walk into legs that go
round axis-aligned keep-out boxes (a lava pool's cells grown by the margin), via one or two box
corners on the shorter side. Boxes are block-cell bounds ``(x0, z0, x1, z1)`` (inclusive cells).
"""

from __future__ import annotations

import itertools
import math
from typing import Iterable, Sequence

from rsg.core.units import BlockPos, Vec3

Box = tuple[float, float, float, float]  # continuous x0, z0, x1, z1


def cell_box(cells: Iterable[BlockPos], clearance: float) -> Box | None:
    """The continuous bounds of ``cells`` grown by ``clearance`` (None for no cells)."""
    cs = list(cells)
    if not cs:
        return None
    return (min(c.x for c in cs) - clearance, min(c.z for c in cs) - clearance, max(c.x for c in cs) + 1 + clearance, max(c.z for c in cs) + 1 + clearance)


def segment_hits_box(a: tuple[float, float], b: tuple[float, float], box: Box, *, shrink: float = 1e-6) -> bool:
    """The segment a-b passes through the interior of ``box`` (Liang-Barsky)."""
    x0, z0, x1, z1 = box[0] + shrink, box[1] + shrink, box[2] - shrink, box[3] - shrink
    if x0 >= x1 or z0 >= z1:
        return False
    dx, dz = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dz, a[1] - z0), (dz, z1 - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        r = q / p
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return False
    return True


def inside(p: tuple[float, float], box: Box) -> bool:
    return box[0] < p[0] < box[2] and box[1] < p[1] < box[3]


def route_around(here: Vec3, goal: Vec3, boxes: Sequence[Box], *, pad: float = 0.5) -> list[Vec3]:
    """Legs from ``here`` to ``goal`` (the goal last) that avoid every box.

    Detours use box corners pushed out by ``pad``; the shortest combination of up to two
    corners per box whose legs all stay outside every box is taken. When no detour clears
    (a start or goal inside a box), the straight leg is returned and the motor's own lava
    check decides.
    """
    a, g = (here.x, here.z), (goal.x, goal.z)
    blocking = [bx for bx in boxes if segment_hits_box(a, g, bx) and not inside(a, bx) and not inside(g, bx)]
    if not blocking:
        return [goal]
    corners: list[tuple[float, float]] = []
    for bx in blocking:
        x0, z0, x1, z1 = bx
        corners += [(x0 - pad, z0 - pad), (x1 + pad, z0 - pad), (x1 + pad, z1 + pad), (x0 - pad, z1 + pad)]

    def clear(p: tuple[float, float], q: tuple[float, float]) -> bool:
        return not any(segment_hits_box(p, q, bx) for bx in boxes)

    best: list[tuple[float, float]] | None = None
    best_len = math.inf
    for n in (1, 2, 3):
        for combo in itertools.permutations(corners, n):
            pts = [a, *combo, g]
            if not all(clear(pts[i], pts[i + 1]) for i in range(len(pts) - 1)):
                continue
            length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
            if length < best_len:
                best, best_len = list(combo), length
        if best is not None:
            break
    if best is None:
        return [goal]
    return [Vec3(x, here.y, z) for x, z in best] + [goal]


def route_out_and_around(here: Vec3, goal: Vec3, boxes: Sequence[Box], *, pad: float = 0.3) -> list[Vec3]:
    """:func:`route_around`, but a start inside a box first leaves it straight across its nearest edge (a box is a
    pool grown by the lava margin: the nearest edge lies on the player's side of the pool, so that leg never crosses
    it). Live-like v1 sim: from a ledge right above a pool every straight walk to the frame was refused lava ahead."""
    for bx in boxes:
        if inside((here.x, here.z), bx):
            exits = [Vec3(bx[0] - pad, here.y, here.z), Vec3(bx[2] + pad, here.y, here.z), Vec3(here.x, here.y, bx[1] - pad), Vec3(here.x, here.y, bx[3] + pad)]
            e = min(exits, key=lambda q: q.horizontal_distance(here))
            if inside((goal.x, goal.z), bx) and goal.horizontal_distance(here) <= e.horizontal_distance(here) + 0.5:
                return [goal]  # the goal is nearer, in the same box (a step between two near-pool stands)
            return [e, *route_around(e, goal, [b for b in boxes if b is not bx] + [bx])]
    return route_around(here, goal, boxes)


__all__ = ["Box", "cell_box", "inside", "route_around", "route_out_and_around", "segment_hits_box"]
