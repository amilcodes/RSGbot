"""Pure geometry of shelters, chest shells and bed sites (no I/O, unit-tested).

Conventions follow :mod:`rsg.motor.geometry`: cells are :class:`~rsg.core.units.BlockPos`,
the player stands in a cell when its feet are at that cell's ``y``.

**The box shelter** (INV-F: "two blocks thick or a 3x3 interior"). Around a centre cell
``c`` (the player's feet cell) the interior is the ``(2h+1) x (2h+1)`` square of columns at
``c.y .. c.y + height - 1`` (``h = 1``: the 3x3 interior). It is sealed when every face
neighbour of the interior outside it is solid: the wall ring (Chebyshev radius ``h + 1``
without the four corners, which touch the interior only along an edge), the floor under
the interior and the roof over it. 6-connectivity is what matters for mobs and fluids; the
corners are left out on purpose.

**Roofing from inside.** A block can only be placed against a face the crosshair can
reach, and the top face of a block is visible only from above it. The first roof block
therefore needs a *seed*: an existing solid block at roof level (terrain), or a crown block
placed on top of the wall while the player stands one block higher on a pillar in the
centre. :func:`roof_order` orders the roof cells so each is placed against an already solid
neighbour, keeping the step-down column (``q``) and the pillar column (``p``) for last so the
player can still step off the pillar.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import BlockFace, Face, Heading

HORIZONTAL: tuple[Heading, ...] = (Heading.SOUTH, Heading.WEST, Heading.NORTH, Heading.EAST)
FACE_STEPS: tuple[tuple[int, int, int], ...] = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def neighbours(c: BlockPos) -> list[BlockPos]:
    """The six face neighbours of ``c``."""
    return [c.offset(dx, dy, dz) for dx, dy, dz in FACE_STEPS]


def face_between(support: BlockPos, target: BlockPos) -> Face:
    """The face of ``support`` whose adjacent cell is ``target`` (they must be face neighbours)."""
    d = (target.x - support.x, target.y - support.y, target.z - support.z)
    if sum(abs(v) for v in d) != 1:
        raise ValueError(f"{support} and {target} are not face neighbours")
    return Face.from_normal(d)


def face_visible_from(eye: Vec3, bf: BlockFace) -> bool:
    """The eye is strictly on the outer side of the face plane (only then can it be clicked)."""
    dx, dy, dz = bf.face.normal
    c = bf.center()
    return (eye.x - c.x) * dx + (eye.y - c.y) * dy + (eye.z - c.z) * dz > 1e-6


def face_distance(eye: Vec3, bf: BlockFace) -> float:
    """Distance from the eye to the nearest point of the face square."""
    lo_x, lo_y, lo_z = bf.block.x, bf.block.y, bf.block.z
    dx, dy, dz = bf.face.normal
    # the face square spans the block's extent on the two axes other than the normal
    fx = (lo_x + 1.0 if dx > 0 else float(lo_x)) if dx else min(max(eye.x, lo_x), lo_x + 1.0)
    fy = (lo_y + 1.0 if dy > 0 else float(lo_y)) if dy else min(max(eye.y, lo_y), lo_y + 1.0)
    fz = (lo_z + 1.0 if dz > 0 else float(lo_z)) if dz else min(max(eye.z, lo_z), lo_z + 1.0)
    return math.dist((eye.x, eye.y, eye.z), (fx, fy, fz))


def body_cells_at(feet: Vec3, width: float, height: float) -> set[BlockPos]:
    """Cells a player with the given hitbox occupies with its feet at ``feet``."""
    h = width / 2.0
    eps = 1e-6
    xs = range(math.floor(feet.x - h + eps), math.floor(feet.x + h - eps) + 1)
    zs = range(math.floor(feet.z - h + eps), math.floor(feet.z + h - eps) + 1)
    ys = range(math.floor(feet.y + eps), math.floor(feet.y + height - eps) + 1)
    return {BlockPos(x, y, z) for x in xs for z in zs for y in ys}


def stand_point(cell: BlockPos) -> Vec3:
    """Feet position when standing centred in ``cell``."""
    return Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5)


# --- the box shelter ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ShelterPlan:
    """Cells of a box shelter around ``center`` (see the module docstring)."""

    center: BlockPos
    half: int = 1
    height: int = 2

    @property
    def width(self) -> int:
        return 2 * self.half + 1

    def _columns(self, r: int, *, corners: bool) -> list[tuple[int, int]]:
        out = []
        for i in range(-r, r + 1):
            for j in range(-r, r + 1):
                if max(abs(i), abs(j)) != r and r > 0:
                    continue
                if not corners and r > 0 and abs(i) == r and abs(j) == r:
                    continue
                out.append((i, j))
        return out

    def interior_columns(self) -> list[tuple[int, int]]:
        h = self.half
        return [(i, j) for i in range(-h, h + 1) for j in range(-h, h + 1)]

    @property
    def interior(self) -> list[BlockPos]:
        c = self.center
        return [c.offset(i, dy, j) for dy in range(self.height) for i, j in self.interior_columns()]

    @property
    def interior_set(self) -> frozenset[BlockPos]:
        return frozenset(self.interior)

    def wall_layer(self, dy: int) -> list[BlockPos]:
        """Wall ring cells at ``center.y + dy`` (Chebyshev radius half+1, no corners), nearest-first order."""
        c = self.center
        cells = [c.offset(i, dy, j) for i, j in self._columns(self.half + 1, corners=False)]
        return sorted(cells, key=lambda b: (abs(b.x - c.x) + abs(b.z - c.z), b.x, b.z))

    @property
    def walls(self) -> list[BlockPos]:
        return [b for dy in range(self.height) for b in self.wall_layer(dy)]

    @property
    def floor(self) -> list[BlockPos]:
        c = self.center
        return [c.offset(i, -1, j) for i, j in self.interior_columns()]

    @property
    def roof(self) -> list[BlockPos]:
        c = self.center
        return [c.offset(i, self.height, j) for i, j in self.interior_columns()]

    @property
    def crown(self) -> list[BlockPos]:
        """Cells at roof level on top of the wall ring (seed candidates), mid-sides first."""
        return sorted(self.wall_layer(self.height), key=lambda b: (min(abs(b.x - self.center.x), abs(b.z - self.center.z)), b.x, b.z))

    @property
    def boundary(self) -> list[BlockPos]:
        """Every cell that must be solid for the interior to be sealed (walls, floor, roof)."""
        return [*self.walls, *self.floor, *self.roof]

    @property
    def region(self) -> frozenset[BlockPos]:
        return frozenset([*self.interior, *self.boundary])

    def step_down_cell(self) -> BlockPos:
        """Where the player steps off a centre pillar (east of the centre, on the floor)."""
        return self.center.offset(1, 0, 0)

    def interior_bounds(self) -> tuple[BlockPos, BlockPos]:
        c, h = self.center, self.half
        return c.offset(-h, 0, -h), c.offset(h, self.height - 1, h)


def roof_order(plan: ShelterPlan, seeds: Iterable[BlockPos], *, last: Iterable[BlockPos] = ()) -> list[BlockPos]:
    """Roof cells in an order where each one has a face neighbour that is a seed or placed earlier.

    ``seeds`` are solid cells at roof level (existing roof blocks or the crown seed). Cells in
    ``last`` are appended at the end in the given order (the step-down and pillar columns).
    Cells that no chain reaches are returned at the end too (the caller fails them).
    """
    roof = plan.roof
    held = [c for c in last if c in roof]
    todo = [c for c in roof if c not in held]
    solid = set(seeds)
    order: list[BlockPos] = []
    progress = True
    while todo and progress:
        progress = False
        for cell in sorted(todo, key=lambda b: (-sum(1 for n in neighbours(b) if n in solid), b.x, b.z)):
            if any(n in solid for n in neighbours(cell)):
                order.append(cell)
                solid.add(cell)
                todo.remove(cell)
                progress = True
                break
    return order + todo + held


# --- enclosure analysis ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EnclosureCheck:
    """Result of a flood fill over known cells. ``sealed`` is None when unknown cells decide it."""

    sealed: bool | None
    pocket: frozenset[BlockPos]
    leaks: tuple[BlockPos, ...] = ()
    unknown: tuple[BlockPos, ...] = ()

    @property
    def interior_volume(self) -> int:
        return len(self.pocket)


def check_enclosure(
    start: Iterable[BlockPos],
    solid: Callable[[BlockPos], bool | None],
    region: frozenset[BlockPos] | set[BlockPos],
    *,
    max_cells: int = 64,
) -> EnclosureCheck:
    """Flood the air pocket from ``start`` through non-solid cells (6-connectivity).

    ``solid(cell)`` returns True, False or None (unknown). The pocket is sealed when the fill
    never leaves ``region`` and meets no unknown cell; leaving the region or exceeding
    ``max_cells`` is a leak (fail closed); an unknown cell makes the answer None unless a leak
    already decides it.
    """
    seen: set[BlockPos] = set()
    q: deque[BlockPos] = deque()
    for s in start:
        if s not in seen:
            seen.add(s)
            q.append(s)
    leaks: list[BlockPos] = []
    unknown: list[BlockPos] = []
    while q:
        c = q.popleft()
        if c not in region:
            leaks.append(c)
            continue
        for n in neighbours(c):
            if n in seen:
                continue
            st = solid(n)
            if st is True:
                continue
            if n not in region:
                leaks.append(n)  # open or unknown beyond the planned boundary: the pocket escapes
                continue
            if st is None:
                unknown.append(n)
                continue
            seen.add(n)
            if len(seen) > max_cells:
                return EnclosureCheck(False, frozenset(seen), tuple(leaks) + (n,), tuple(unknown))
            q.append(n)
    if leaks:
        return EnclosureCheck(False, frozenset(seen), tuple(leaks), tuple(unknown))
    if unknown:
        return EnclosureCheck(None, frozenset(seen), (), tuple(unknown))
    return EnclosureCheck(True, frozenset(seen))


def wall_thickness(plan: ShelterPlan, solid: Callable[[BlockPos], bool | None]) -> int:
    """Minimum count of consecutive known-solid cells outward from the interior across the wall ring."""
    best: int | None = None
    c = plan.center
    for dy in range(plan.height):
        for b in plan.wall_layer(dy):
            dx, dz = b.x - c.x, b.z - c.z
            step = (int(math.copysign(1, dx)) if abs(dx) > plan.half else 0, int(math.copysign(1, dz)) if abs(dz) > plan.half else 0)
            n = 0
            cur = b
            while solid(cur) is True and n < 4:
                n += 1
                cur = cur.offset(step[0], 0, step[1])
            best = n if best is None else min(best, n)
    return best or 0


# --- chests -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ChestShell:
    """A chest cell and the cells that seal it; ``access`` is the side left for last (and reopened)."""

    chest: BlockPos
    access: Heading

    @property
    def access_cell(self) -> BlockPos:
        return self.access.step(self.chest)

    @property
    def sides(self) -> list[BlockPos]:
        """The four side cells, the access side last."""
        others = [h for h in HORIZONTAL if h is not self.access]
        return [h.step(self.chest) for h in others] + [self.access_cell]

    @property
    def top(self) -> BlockPos:
        return self.chest.offset(0, 1, 0)

    @property
    def floor(self) -> BlockPos:
        return self.chest.offset(0, -1, 0)

    @property
    def shell(self) -> list[BlockPos]:
        """Cells to make solid, in build order: three sides, the top, the access side last."""
        sides = self.sides
        return [*sides[:3], self.top, sides[3]]

    @property
    def stand(self) -> BlockPos:
        """Where to stand to open the chest through the access side (two cells out)."""
        return self.access.step(self.chest, 2)


def chest_sites(anchor: BlockPos, *, min_r: int = 2, max_r: int = 4) -> list[BlockPos]:
    """Candidate chest cells around ``anchor`` at the same level, nearest first (ring order)."""
    out = []
    for r in range(min_r, max_r + 1):
        ring = [anchor.offset(i, 0, j) for i in range(-r, r + 1) for j in range(-r, r + 1) if max(abs(i), abs(j)) == r]
        out += sorted(ring, key=lambda b: (abs(b.x - anchor.x) + abs(b.z - anchor.z), b.x, b.z))
    return out


# --- beds -------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BedSite:
    """A bed placed against the floor of ``foot`` while facing ``heading``: the head goes one cell further."""

    foot: BlockPos
    heading: Heading

    @property
    def head(self) -> BlockPos:
        return self.heading.step(self.foot)

    @property
    def cells(self) -> tuple[BlockPos, BlockPos]:
        return self.foot, self.head

    @property
    def floors(self) -> tuple[BlockPos, BlockPos]:
        return self.foot.offset(0, -1, 0), self.head.offset(0, -1, 0)

    @property
    def headroom(self) -> BlockPos:
        """The cell above the bed's head block (must be free or the bed is 'obstructed')."""
        return self.head.offset(0, 1, 0)

    @property
    def headroom_cells(self) -> tuple[BlockPos, BlockPos]:
        """The cells above both bed blocks: 1.16.1 ``isBedObstructed`` checks above the head and
        above the foot, and an obstructed bed refuses ("bed.obstructed")."""
        return self.foot.offset(0, 1, 0), self.head.offset(0, 1, 0)

    @property
    def wake_cells(self) -> list[BlockPos]:
        """Horizontal neighbours of the two bed blocks (not the bed itself): the respawn needs a
        free standing cell beside the bed (``findWakeUpPosition``), else it falls back to world spawn."""
        out: list[BlockPos] = []
        for c in self.cells:
            for h in HORIZONTAL:
                n = h.step(c)
                if n not in self.cells and n not in out:
                    out.append(n)
        return out


def bed_sites(here: BlockPos, facing_yaw: float | None = None) -> list[BlockSite]:
    """Bed sites in front of the player: foot one cell away, head two away; current heading first."""
    hs = list(HORIZONTAL)
    if facing_yaw is not None:
        first = Heading.from_yaw(facing_yaw)
        hs.sort(key=lambda h: (h is not first, HORIZONTAL.index(h)))
    return [BedSite(h.step(here), h) for h in hs]


# --- containers in coordinates ---------------------------------------------------------------------------------------


@dataclass
class CellMap:
    """Known cell states for one build (True solid, False passable, None unknown) plus ids."""

    states: dict[BlockPos, bool] = field(default_factory=dict)
    ids: dict[BlockPos, str | None] = field(default_factory=dict)

    def solid(self, cell: BlockPos) -> bool | None:
        return self.states.get(cell)

    def set(self, cell: BlockPos, solid: bool, block_id: str | None = None) -> None:
        self.states[cell] = solid
        self.ids[cell] = block_id

    def forget(self, cell: BlockPos) -> None:
        self.states.pop(cell, None)
        self.ids.pop(cell, None)

    def known(self, cells: Iterable[BlockPos]) -> Mapping[BlockPos, bool | None]:
        return {c: self.states.get(c) for c in cells}
