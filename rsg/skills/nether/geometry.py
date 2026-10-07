"""Pure geometry of the Nether set pieces (no I/O, unit-tested).

Conventions follow :mod:`rsg.motor.geometry`: cells are :class:`~rsg.core.units.BlockPos`, the
player stands in a cell when its feet are at that cell's ``y``, yaw is F3 (0 = south +Z,
90 = west -X).

**Frames.** Every structure is laid out in a :class:`Frame`: an origin cell, a forward
:class:`~rsg.motor.geometry.Heading` (toward the spawner, the piglins, the opening) and the
right-hand side. ``frame.at(f, r, dy)`` is the cell ``f`` steps forward, ``r`` steps right and
``dy`` up.

**Roofing from inside.** A block can be placed only against a face the crosshair can reach,
and a top face is visible only from above. A 2-high cell's roof therefore needs a *crown*: a
block at roof level on top of the wall, placed while the player stands one block higher (on a
pillar block in a second interior column, or on a step block that the structure needs anyway),
after which the roof is clicked against the crown's inner face. Each plan below names that
raised stand and the step-down cell.

**The spawner bunker** (:class:`BunkerPlan`). Along the approach heading ``f`` toward the
spawner ``S``::

    y+2   R    R    R    R            R = roof / lintel
    y+1   .    .    -    -    S?      . = 2-high interior, - = 1-high firing tunnel / window
    y     .    .    #    #            # = step / sill (solid)
          N    P    T1   W   (gap)  S

``W`` is the window cell (open at ``y+1`` only), ``gap`` blocks from the spawner (the gate
policy wants 1-2); ``T1`` .. ``Td`` are 1-high tunnel cells; ``P`` is the fighting position and
``N`` the nook beside it (hidden from every line through the tunnel). Blazes (1.8 high) cannot
enter a 1-high tunnel, cannot spawn in it, and the player stands far enough back that no blaze
outside the window is within its melee range. ``P`` and ``N`` must lie outside the spawner's
spawn volume (fact ``spawner.spawn_volume``), or a blaze could spawn inside the bunker.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Literal

from rsg.core.units import BlockPos, Vec3, wrap_degrees, yaw_to
from rsg.motor.geometry import Heading

Axis = Literal["x", "z"]


# --- frames and bearings ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Frame:
    """An origin cell with a forward heading; ``right`` is the player's right when facing forward."""

    origin: BlockPos
    forward: Heading

    @property
    def right(self) -> Heading:
        return self.forward.right

    def at(self, f: int = 0, r: int = 0, dy: int = 0) -> BlockPos:
        o = self.origin
        return BlockPos(o.x + self.forward.dx * f + self.right.dx * r, o.y + dy, o.z + self.forward.dz * f + self.right.dz * r)

    def local(self, cell: BlockPos) -> tuple[int, int, int]:
        """(forward, right, dy) of ``cell`` in this frame."""
        dx, dz = cell.x - self.origin.x, cell.z - self.origin.z
        f = dx * self.forward.dx + dz * self.forward.dz
        r = dx * self.right.dx + dz * self.right.dz
        return f, r, cell.y - self.origin.y


def bearing_point(origin: Vec3, yaw_deg: float, distance: float, y: float | None = None) -> Vec3:
    """The point ``distance`` blocks from ``origin`` along an F3 yaw (0 = +Z, 90 = -X)."""
    a = math.radians(yaw_deg)
    return Vec3(origin.x - math.sin(a) * distance, origin.y if y is None else y, origin.z + math.cos(a) * distance)


def heading_toward(origin: Vec3 | BlockPos, target: Vec3 | BlockPos) -> Heading:
    """The cardinal heading closest to the direction from ``origin`` to ``target``."""
    o = origin.center() if isinstance(origin, BlockPos) else origin
    t = target.center() if isinstance(target, BlockPos) else target
    return Heading.from_yaw(yaw_to(o, t))


def angle_between(yaw_a: float, yaw_b: float) -> float:
    return abs(wrap_degrees(yaw_a - yaw_b))


def manhattan_legs(start: Vec3, target: Vec3, *, major_first: bool = True) -> list[tuple[Heading, int]]:
    """Cardinal legs (heading, blocks) from ``start`` to ``target``: the longer axis first.

    Tunnels and bridges run along cardinal headings only (the 2-wide trench is axis aligned).
    """
    dx = math.floor(target.x) - math.floor(start.x)
    dz = math.floor(target.z) - math.floor(start.z)
    legs: list[tuple[Heading, int]] = []
    xs = (Heading.EAST if dx > 0 else Heading.WEST, abs(dx))
    zs = (Heading.SOUTH if dz > 0 else Heading.NORTH, abs(dz))
    order = [xs, zs] if (abs(dx) >= abs(dz)) == major_first else [zs, xs]
    for h, n in order:
        if n > 0:
            legs.append((h, n))
    return legs


def travel_level(feet_y: int, lava_sea_y: int, clearance: int) -> int:
    """The fixed tunnel level: the current feet level, raised to ``lava_sea_y + clearance`` if lower."""
    return max(int(feet_y), int(lava_sea_y) + int(clearance))


# --- the quadrant search ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Quadrant:
    """One of the four placement regions around the entry point (from the calculator)."""

    name: str  # "+x+z" ...
    region: tuple[int, int]
    centre: tuple[float, float]
    box: tuple[tuple[float, float], tuple[float, float]]
    mean_distance: float

    def contains(self, x: float, z: float) -> bool:
        (x0, z0), (x1, z1) = self.box
        return x0 <= x <= x1 and z0 <= z <= z1


def quadrants_from_calc(value: dict) -> list[Quadrant]:
    """``nether_quadrant_search_order(...).value`` -> ordered :class:`Quadrant` list."""
    out = []
    for q in value.get("order", ()):
        (bx0, bz0), (bx1, bz1) = q["structure_box"]
        out.append(Quadrant(str(q["quadrant"]), (int(q["region"][0]), int(q["region"][1])), (float(q["centre"][0]), float(q["centre"][1])), ((float(bx0), float(bz0)), (float(bx1), float(bz1))), float(q["mean_distance"])))
    return out


def probe_points(start: tuple[float, float], quadrants: list[Quadrant], step: float, *, max_points: int) -> list[tuple[str, tuple[float, float]]]:
    """Probe points walking from ``start`` to each quadrant centre in turn, ``step`` blocks apart.

    The first point is the start itself (a probe at the portal). Returns (quadrant name, point).
    """
    pts: list[tuple[str, tuple[float, float]]] = [("start", (float(start[0]), float(start[1])))]
    if len(pts) >= max_points:
        return pts
    cur = (float(start[0]), float(start[1]))
    for q in quadrants:
        tx, tz = q.centre
        d = math.hypot(tx - cur[0], tz - cur[1])
        n = max(1, int(math.ceil(d / step)))
        for i in range(1, n + 1):
            p = (cur[0] + (tx - cur[0]) * i / n, cur[1] + (tz - cur[1]) * i / n)
            pts.append((q.name, p))
            if len(pts) >= max_points:
                return pts
        cur = (tx, tz)
    return pts


def step_out_target(pos: Vec3, entry: Vec3 | None, step_blocks: float, axis: Axis | None = None, sign: int | None = None) -> tuple[Heading, Vec3]:
    """One region step outward along one axis (phases.yaml ``nether.step_out_432``).

    Outward means away from the entry point (the Nether portal) along the axis the player has
    already moved most along; at the entry itself the positive X axis (the ++ quadrant rule).
    """
    e = entry or pos
    dx, dz = pos.x - e.x, pos.z - e.z
    if axis is None:
        axis = "x" if abs(dx) >= abs(dz) else "z"
    if sign is None:
        d = dx if axis == "x" else dz
        sign = 1 if d >= 0 else -1
    if axis == "x":
        h = Heading.EAST if sign > 0 else Heading.WEST
        return h, Vec3(pos.x + sign * step_blocks, pos.y, pos.z)
    h = Heading.SOUTH if sign > 0 else Heading.NORTH
    return h, Vec3(pos.x, pos.y, pos.z + sign * step_blocks)


# --- built structures ----------------------------------------------------------------------------------------------


@dataclass
class StructurePlan:
    """A small structure built around the player from inside (cells the builder must make solid
    or keep open), with the raised stand that roofs it.

    ``walls`` and ``roof`` are filled in order (lowest first); ``open`` must end passable;
    ``stands`` are the interior cells the builder may stand in; ``raise_at`` is the column the
    player stands raised in to place crowns (``raise_by_pillar`` when a pillar block must be
    placed there, False when the cell under it is a step block of the plan); ``step_down`` is
    where the player steps down to afterwards; ``remove_after`` holds blocks broken at the end
    (a pillar block in an interior column).
    """

    frame: Frame
    walls: list[BlockPos]
    roof: list[BlockPos]
    open: list[BlockPos]
    stands: list[BlockPos]
    raise_at: BlockPos | None
    raise_by_pillar: bool
    step_down: BlockPos | None
    remove_after: list[BlockPos] = field(default_factory=list)
    crown_candidates: list[BlockPos] = field(default_factory=list)

    @property
    def solid(self) -> list[BlockPos]:
        return [*self.walls, *self.roof]

    def interior_bounds(self) -> tuple[BlockPos, BlockPos]:
        cells = [c for c in self.open if c in set(self.stands) or c.offset(0, -1, 0) in set(self.stands)]
        cells = cells or self.open
        xs = [c.x for c in cells]
        ys = [c.y for c in cells]
        zs = [c.z for c in cells]
        return BlockPos(min(xs), min(ys), min(zs)), BlockPos(max(xs), max(ys), max(zs))


def _ring(cells: Iterable[BlockPos], interior_cols: set[tuple[int, int]], exclude: set[BlockPos]) -> list[BlockPos]:
    out: list[BlockPos] = []
    for c in cells:
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            n = c.offset(dx, 0, dz)
            if (n.x, n.z) in interior_cols or n in exclude or n in out:
                continue
            out.append(n)
    return out


def _corners(cells: Iterable[BlockPos], interior_cols: set[tuple[int, int]], exclude: set[BlockPos], ring: list[BlockPos]) -> list[BlockPos]:
    """The diagonal neighbours of ``cells`` that are neither interior nor in ``ring``."""
    out: list[BlockPos] = []
    for c in cells:
        for dx, dz in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            n = c.offset(dx, 0, dz)
            if (n.x, n.z) in interior_cols or n in exclude or n in ring or n in out:
                continue
            out.append(n)
    return out


def two_cell_plan(
    front: BlockPos,
    forward: Heading,
    back_side: Literal["back", "right", "left"],
    opening: Literal["window", "doorway", "none"],
    *,
    corners: bool = False,
    floor: bool = False,
) -> StructurePlan:
    """A 2-high, roofed cell of two columns: ``front`` (with the opening toward ``forward``) and a
    second column behind it or beside it. Used for the barter booth (head-height window) and the
    enderman cell (1x2 doorway).

    ``corners`` also fills the diagonal corner cells of the wall ring, so no mob can stand
    diagonally next to an interior column (melee reach is measured centre to centre and mobs hit
    across block corners, MC-2310); the enderman cell uses it. ``floor`` also lists the two floor
    cells under the columns as wall cells (verified and repaired with the rest: a ghast fireball
    can blow the floor out).

    The roof is seeded from a pillar block placed in the front column (the second column is the
    step-down cell); the pillar block is broken again at the end.
    """
    fr = Frame(front, forward)
    second = {"back": fr.at(-1, 0), "right": fr.at(0, 1), "left": fr.at(0, -1)}[back_side]
    cols = {(front.x, front.z), (second.x, second.z)}
    level0 = [front, second]
    level1 = [c.offset(0, 1, 0) for c in level0]
    opening_cells: list[BlockPos] = []
    if opening == "window":
        opening_cells = [fr.at(1, 0, 1)]
    elif opening == "doorway":
        opening_cells = [fr.at(1, 0, 0), fr.at(1, 0, 1)]
    ring0 = _ring(level0, cols, set())
    ring1 = _ring(level1, cols, set())
    walls = [c for c in ring0 if c not in opening_cells] + [c for c in ring1 if c not in opening_cells]
    if corners:
        walls += _corners(level0, cols, set(opening_cells), ring0) + _corners(level1, cols, set(opening_cells), ring1)
    if floor:
        walls += [front.offset(0, -1, 0), second.offset(0, -1, 0)]
    walls.sort(key=lambda c: (c.y, -(abs(c.x - front.x) + abs(c.z - front.z) + abs(c.x - second.x) + abs(c.z - second.z)), c.x, c.z))
    roof = [front.offset(0, 2, 0), second.offset(0, 2, 0)]
    crowns = [c.offset(0, 1, 0) for c in _ring(level1, cols, set()) if c not in opening_cells]
    return StructurePlan(
        frame=fr,
        walls=walls,
        roof=roof,
        open=[*level0, *level1, *opening_cells],
        stands=[front, second],
        raise_at=front,
        raise_by_pillar=True,
        step_down=second,
        remove_after=[front],
        crown_candidates=crowns,
    )


@dataclass(frozen=True)
class BunkerPlan:
    """The spawner bunker (see the module docstring) with every cell named."""

    spawner: BlockPos
    frame: Frame  # origin = the fighting cell P, forward = toward the spawner
    gap: int
    depth: int
    nook_side: int  # +1 right, -1 left

    @property
    def fight(self) -> BlockPos:
        return self.frame.at(0, 0)

    @property
    def nook(self) -> BlockPos:
        return self.frame.at(0, self.nook_side)

    @property
    def tunnel(self) -> list[BlockPos]:
        """The 1-high firing tunnel cells (at the head level), fighting cell side first."""
        return [self.frame.at(i, 0, 1) for i in range(1, self.depth + 1)]

    @property
    def window(self) -> BlockPos:
        return self.frame.at(self.depth + 1, 0, 1)

    @property
    def steps(self) -> list[BlockPos]:
        """Solid cells under the tunnel and the window (the sill)."""
        return [self.frame.at(i, 0, 0) for i in range(1, self.depth + 2)]

    @property
    def spawner_distance(self) -> float:
        """Blocks between the window's outer face and the spawner block (the gate's distance)."""
        return float(self.gap)

    @property
    def fight_stand_offset(self) -> float:
        """How far forward of the fighting cell's centre the player stands (toward the tunnel)."""
        return 0.19

    def walls(self) -> list[BlockPos]:
        fr = self.frame
        s = self.nook_side
        out: list[BlockPos] = []
        for dy in (0, 1):
            out += [fr.at(-1, 0, dy), fr.at(-1, s, dy), fr.at(0, -s, dy), fr.at(0, 2 * s, dy), fr.at(1, s, dy)]
        out += self.steps
        for i in range(1, self.depth + 2):
            # the tunnel and window side walls, on their own foundation blocks
            out += [fr.at(i, -1, 0), fr.at(i, 1, 0), fr.at(i, -1, 1), fr.at(i, 1, 1)]
        seen: list[BlockPos] = []
        for c in out:
            if c not in seen and c != self.nook and c != self.fight:
                seen.append(c)
        # lowest level first; within a level farthest first, so a near block never hides the
        # support face of a far one
        return sorted(seen, key=lambda c: (c.y, -(abs(fr.local(c)[0]) + abs(fr.local(c)[1])), fr.local(c)[0], fr.local(c)[1]))

    def roof(self) -> list[BlockPos]:
        """Roof cells, farthest first (the lintel over the window, the tunnel, the fight cell, the nook)."""
        fr = self.frame
        cells = [fr.at(i, 0, 2) for i in range(self.depth + 1, 0, -1)]
        return cells + [fr.at(0, 0, 2), fr.at(0, self.nook_side, 2)]

    def crown_candidates(self) -> list[BlockPos]:
        """Crown cells at roof level on top of the tunnel and fighting-cell walls."""
        fr = self.frame
        s = self.nook_side
        out = []
        for i in range(self.depth + 1, 0, -1):
            out += [fr.at(i, -1, 2), fr.at(i, 1, 2)]
        out += [fr.at(0, -s, 2), fr.at(-1, 0, 2), fr.at(-1, s, 2), fr.at(0, 2 * s, 2)]
        return out

    def open_cells(self) -> list[BlockPos]:
        fr = self.frame
        return [self.fight, self.fight.offset(0, 1, 0), self.nook, self.nook.offset(0, 1, 0), *self.tunnel, self.window]

    def raised_stand(self) -> BlockPos:
        """Where the player stands raised to place crowns: on the first step block (feet one up)."""
        return self.frame.at(1, 0, 1)

    def outside_spawn_volume(self, horizontal: float, vertical: float) -> bool:
        """True when neither interior column can receive a spawned blaze (box check, conservative)."""
        sx, sy, sz = self.spawner.x + 0.5, self.spawner.y, self.spawner.z + 0.5
        for c in (self.fight, self.nook):
            # the column spans [c, c+1); a spawn position within the half-width box overlaps it
            gx = max(c.x - sx, 0.0, sx - (c.x + 1))
            gz = max(c.z - sz, 0.0, sz - (c.z + 1))
            if max(gx, gz) <= horizontal and abs(c.y - sy) <= vertical + 1:
                return False
        return True

    def melee_clear(self, melee_range: float, blaze_half_width: float) -> bool:
        """No blaze outside the window can be within melee range of the standing player."""
        face = self.depth + 1.5  # window outer face, forward of the fight cell centre
        stand = self.fight_stand_offset
        return face + blaze_half_width - stand > melee_range

    def reach_ok(self, player_reach: float, margin: float) -> bool:
        """A blaze touching the window's outer face is within the player's attack reach."""
        return self.depth + 1.5 - self.fight_stand_offset <= player_reach - margin


def slit_aim(
    rel_yaw: float,
    pitch: float,
    distance: float,
    *,
    eye_above_floor: float,
    window_distance: float,
    target_width: float,
    target_height: float,
    slack: float = 0.85,
) -> tuple[float, float] | None:
    """Aim through a 1x1 opening ``window_distance`` blocks ahead of the eye at a target seen at
    ``rel_yaw`` (degrees from straight ahead) and ``pitch`` (positive down), ``distance`` away.

    The aim is clamped into the opening (``slack`` keeps it off the edges) and accepted only when
    the clamped ray still meets the target's angular extent. Returns (rel_yaw, pitch) or None.
    """
    if distance <= 0 or window_distance <= 0:
        return None
    max_yaw = math.degrees(math.atan(0.5 * slack / window_distance))
    up = math.degrees(math.atan(max(0.0, 1.0 + 1.0 - eye_above_floor) * slack / window_distance))
    down = math.degrees(math.atan(max(0.0, eye_above_floor - 1.0) * slack / window_distance))
    aim_yaw = max(-max_yaw, min(max_yaw, rel_yaw))
    aim_pitch = max(-up, min(down, pitch))
    hw = math.degrees(math.atan((target_width / 2.0) / distance))
    hh = math.degrees(math.atan((target_height / 2.0) / distance))
    if abs(aim_yaw - rel_yaw) > hw or abs(aim_pitch - pitch) > hh:
        return None
    return aim_yaw, aim_pitch


def bunker_plan(spawner: BlockPos, approach: Heading, *, gap: int, depth: int, nook_side: int = 1) -> BunkerPlan:
    """The bunker for a spawner approached along ``approach`` (the heading that points at it)."""
    back = depth + 2 + gap
    fight = BlockPos(spawner.x - approach.dx * back, spawner.y, spawner.z - approach.dz * back)
    return BunkerPlan(spawner, Frame(fight, approach), gap, depth, 1 if nook_side >= 0 else -1)


# --- the arrival portal ----------------------------------------------------------------------------------------------


def portal_axis(cell: BlockPos, is_portal_or_frame: dict[BlockPos, bool]) -> Axis | None:
    """The axis a portal plane runs along, from which horizontal neighbours of the player's portal
    cell are portal or frame blocks (in plane) and which are not (out of plane)."""
    xs = [is_portal_or_frame.get(cell.offset(d, 0, 0)) for d in (-1, 1)]
    zs = [is_portal_or_frame.get(cell.offset(0, 0, d)) for d in (-1, 1)]
    if all(v is True for v in xs) and all(v is False for v in zs):
        return "x"
    if all(v is True for v in zs) and all(v is False for v in xs):
        return "z"
    if any(v is True for v in xs) and not any(v is True for v in zs):
        return "x"
    if any(v is True for v in zs) and not any(v is True for v in xs):
        return "z"
    return None


def portal_faces(interior: Iterable[BlockPos], axis: Axis) -> tuple[list[BlockPos], list[BlockPos]]:
    """The cells covering the two faces of a portal (minus side, plus side) of the given interior."""
    minus: list[BlockPos] = []
    plus: list[BlockPos] = []
    for c in sorted(interior, key=lambda b: (b.y, b.x, b.z)):
        if axis == "x":
            minus.append(c.offset(0, 0, -1))
            plus.append(c.offset(0, 0, 1))
        else:
            minus.append(c.offset(-1, 0, 0))
            plus.append(c.offset(1, 0, 0))
    return minus, plus


def doorway_cells(face: list[BlockPos], feet: BlockPos) -> list[BlockPos]:
    """The two face cells left open as a doorway: the column of the face nearest the feet."""
    cols: dict[tuple[int, int], list[BlockPos]] = {}
    for c in face:
        cols.setdefault((c.x, c.z), []).append(c)
    best = min(cols, key=lambda k: abs(k[0] - feet.x) + abs(k[1] - feet.z))
    col = sorted(cols[best], key=lambda b: b.y)
    return col[:2]


def _segment_distance(c: Vec3, a: Vec3, b: Vec3) -> float:
    """Horizontal distance from ``c`` to the segment ``a``-``b``."""
    ax, az, bx, bz = a.x, a.z, b.x, b.z
    dx, dz = bx - ax, bz - az
    L2 = dx * dx + dz * dz
    t = 0.0 if L2 <= 1e-12 else max(0.0, min(1.0, ((c.x - ax) * dx + (c.z - az) * dz) / L2))
    return math.hypot(c.x - (ax + dx * t), c.z - (az + dz * t))


def outside_route(start: Vec3, goal: Vec3, centre: Vec3 | None, radius: float, *, step_deg: float = 30.0) -> list[Vec3]:
    """Waypoints from ``start`` to ``goal`` that reach the goal from outside a structure centred on
    ``centre`` (the Bridge chalice is approached from its own side, never across the bastion).

    The straight line is kept when it never comes nearer the centre than the goal itself. Otherwise
    the route goes out to a ring of radius ``max(radius, goal distance + 2)`` round the centre,
    along the ring (the shorter way, ``step_deg`` per waypoint) to the goal's bearing, and straight
    in to the goal. Without a centre: the goal alone. Heights are the goal's."""
    if centre is None:
        return [goal]
    rg = goal.horizontal_distance(centre)
    if _segment_distance(centre, start, goal) >= rg - 0.5:
        return [goal]
    rr = max(radius, rg + 2.0)
    a0 = math.atan2(start.z - centre.z, start.x - centre.x)
    a1 = math.atan2(goal.z - centre.z, goal.x - centre.x)
    delta = math.radians(wrap_degrees(math.degrees(a1 - a0)))

    def ring(a: float) -> Vec3:
        return Vec3(centre.x + rr * math.cos(a), goal.y, centre.z + rr * math.sin(a))

    pts: list[Vec3] = []
    if start.horizontal_distance(centre) < rr - 0.5:
        pts.append(ring(a0))
    n = max(1, int(math.ceil(abs(math.degrees(delta)) / step_deg)))
    for i in range(1, n + 1):
        pts.append(ring(a0 + delta * i / n))
    pts.append(goal)
    return pts


__all__ = [
    "Axis",
    "BunkerPlan",
    "Frame",
    "Quadrant",
    "StructurePlan",
    "angle_between",
    "bearing_point",
    "bunker_plan",
    "doorway_cells",
    "heading_toward",
    "manhattan_legs",
    "outside_route",
    "portal_axis",
    "portal_faces",
    "probe_points",
    "slit_aim",
    "quadrants_from_calc",
    "step_out_target",
    "travel_level",
    "two_cell_plan",
]
