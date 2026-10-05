"""Pure geometry of the bucket-cast portal frame (no I/O, unit-tested).

Local frame coordinates ``(u, v, w)``:

* ``u`` runs along the frame's width (``FrameSite.along``), 0 is the left column;
* ``v`` is height, 0 is the bottom row, which sits one block down in a dug trench so the
  bottom row's lava and water stay inside the floor;
* ``w`` is the depth across the frame plane: 0 is the plane, negative values are in front
  (the side the player works from, ``FrameSite.front``), ``+1`` is the scaffold wall behind.

For the smallest interior ``(iw, ih) = (2, 3)`` (fact ``portal.min_interior``) the ten frame
cells are B1 B2 (bottom), L1-L3 (left), R1-R3 (right) and T1 T2 (top); the four corners are
optional (fact ``portal.frame``: 10 obsidian without corners).

**Cast order and contacts.** Each target cell is cast with water in a *contact* cell that
touches it on a side or on top, never only underneath (``gate.portal.water_before_lava``;
fact ``fluid.mixing``: a lava source touched by water on its top or a side becomes obsidian).
The order is bottom row left to right (contact: the next cell to the right, the last one the
right trench corner), left column bottom-up (contact: the cell above, the top one the top-left
corner), right column bottom-up, top row left to right (contact: the cell to the right, the
last one the top-right corner). A contact is always cast *after* its target, so it is still
free to hold the water.

**Scaffold.** The trench (bottom cells and the right corner) is dug; a wall of non-flammable
blocks behind the frame (``w = +1``, rows 1 to ``ih + 1``) gives every pour a face to click;
the bottom row's back is the natural floor. Stands are in front at ``w = -stand_front``. With a
single bucket a one-cell *reservoir* pit in front holds the lava of one trip, so the contact
water lives only for the few ticks of one pour (see :mod:`rsg.skills.portal.ops`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable, Iterable

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import BlockFace, Face, Heading


class CellRole(StrEnum):
    FRAME = "frame"
    CORNER = "corner"
    INTERIOR = "interior"


@dataclass(frozen=True)
class FrameSite:
    """Where a frame goes: the world cell of local (0, 0, 0), the width direction and the front."""

    origin: BlockPos
    along: Heading
    front: Heading

    def __post_init__(self) -> None:
        if self.along.dx * self.front.dx + self.along.dz * self.front.dz != 0:
            raise ValueError("along and front must be perpendicular headings")

    def cell(self, u: int, v: int, w: int = 0) -> BlockPos:
        """World cell of local (u, v, w); ``w < 0`` is in front of the plane."""
        return BlockPos(
            self.origin.x + u * self.along.dx - w * self.front.dx,
            self.origin.y + v,
            self.origin.z + u * self.along.dz - w * self.front.dz,
        )

    def local(self, b: BlockPos) -> tuple[int, int, int]:
        """Local (u, v, w) of a world cell (inverse of :meth:`cell`)."""
        dx, dy, dz = b.x - self.origin.x, b.y - self.origin.y, b.z - self.origin.z
        u = dx * self.along.dx + dz * self.along.dz
        w = -(dx * self.front.dx + dz * self.front.dz)
        return u, dy, w

    def stand_point(self, u: int, w: int, feet_y: float) -> Vec3:
        """Centre of the column of local (u, w) at feet height ``feet_y``."""
        c = self.cell(u, 0, w)
        return Vec3(c.x + 0.5, feet_y, c.z + 0.5)

    @property
    def front_face(self) -> Face:
        """The block face pointing toward the front (the player)."""
        return self.front.face

    def describe(self) -> dict[str, object]:
        return {"origin": [self.origin.x, self.origin.y, self.origin.z], "along": self.along.name.lower(), "front": self.front.name.lower()}

    @classmethod
    def from_attrs(cls, attrs: dict[str, object]) -> "FrameSite":
        o = attrs["origin"]
        assert isinstance(o, (list, tuple))
        return cls(BlockPos(int(o[0]), int(o[1]), int(o[2])), Heading[str(attrs["along"]).upper()], Heading[str(attrs["front"]).upper()])


@dataclass(frozen=True)
class CastStep:
    """One cell of the cast: pour lava into ``target`` with water in ``contact`` (side or top)."""

    label: str
    target: tuple[int, int]
    contact: tuple[int, int]


@dataclass(frozen=True)
class FramePlan:
    """The frame, its cast order and its scaffold at one site (all cells as world positions)."""

    site: FrameSite
    interior: tuple[int, int] = (2, 3)
    reservoir: bool = True
    stand_front: int = 1
    reservoir_front: int = 4
    pillar_u: int = 1
    labels: dict[str, tuple[int, int]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        iw, ih = self.interior
        if iw < 1 or ih < 1:
            raise ValueError("interior must be at least 1 x 1")
        labels: dict[str, tuple[int, int]] = {}
        for i in range(1, iw + 1):
            labels[f"B{i}"] = (i, 0)
            labels[f"T{i}"] = (i, ih + 1)
        for j in range(1, ih + 1):
            labels[f"L{j}"] = (0, j)
            labels[f"R{j}"] = (iw + 1, j)
        object.__setattr__(self, "labels", labels)

    # -- dimensions --------------------------------------------------------------------------------------------
    @property
    def width(self) -> int:
        return self.interior[0] + 2

    @property
    def height(self) -> int:
        return self.interior[1] + 2

    @property
    def obsidian_needed(self) -> int:
        iw, ih = self.interior
        return 2 * (iw + ih)

    # -- cells ---------------------------------------------------------------------------------------------------
    def at(self, u: int, v: int, w: int = 0) -> BlockPos:
        return self.site.cell(u, v, w)

    def label_cell(self, label: str) -> BlockPos:
        u, v = self.labels[label]
        return self.at(u, v)

    def frame_cells(self) -> dict[str, BlockPos]:
        return {lab: self.at(u, v) for lab, (u, v) in self.labels.items()}

    def corners(self) -> list[BlockPos]:
        iw, ih = self.interior
        return [self.at(0, 0), self.at(iw + 1, 0), self.at(0, ih + 1), self.at(iw + 1, ih + 1)]

    def interior_cells(self) -> list[BlockPos]:
        iw, ih = self.interior
        return [self.at(u, v) for v in range(1, ih + 1) for u in range(1, iw + 1)]

    def role(self, b: BlockPos) -> CellRole | None:
        u, v, w = self.site.local(b)
        if w != 0:
            return None
        iw, ih = self.interior
        if not (0 <= u <= iw + 1 and 0 <= v <= ih + 1):
            return None
        on_u_edge = u in (0, iw + 1)
        on_v_edge = v in (0, ih + 1)
        if on_u_edge and on_v_edge:
            return CellRole.CORNER
        if on_u_edge or on_v_edge:
            return CellRole.FRAME
        return CellRole.INTERIOR

    def cast_steps(self) -> list[CastStep]:
        """The cast order with each target's contact cell (see the module docstring)."""
        iw, ih = self.interior
        steps: list[CastStep] = []
        for i in range(1, iw + 1):
            steps.append(CastStep(f"B{i}", (i, 0), (i + 1, 0)))
        for j in range(1, ih + 1):
            steps.append(CastStep(f"L{j}", (0, j), (0, j + 1)))
        for j in range(1, ih + 1):
            steps.append(CastStep(f"R{j}", (iw + 1, j), (iw + 1, j + 1)))
        for i in range(1, iw + 1):
            steps.append(CastStep(f"T{i}", (i, ih + 1), (i + 1, ih + 1)))
        return steps

    # -- scaffold ---------------------------------------------------------------------------------------------------
    def trench(self) -> list[BlockPos]:
        """Cells dug into the floor: the bottom frame cells and the right corner (the last bottom contact)."""
        iw, _ = self.interior
        return [self.at(u, 0) for u in range(1, iw + 2)]

    def back_wall(self) -> list[BlockPos]:
        """Scaffold cells behind the plane, bottom-up (each row left to right)."""
        iw, ih = self.interior
        return [self.at(u, v, 1) for v in range(1, ih + 2) for u in range(0, iw + 2)]

    def low_wall(self) -> list[BlockPos]:
        """Back-wall cells whose supports are visible from the floor (rows 1 and 2)."""
        return [c for c in self.back_wall() if self.site.local(c)[1] <= 2]

    def high_wall(self) -> list[BlockPos]:
        """Back-wall cells that need a raised stand (rows 3 and up)."""
        return [c for c in self.back_wall() if self.site.local(c)[1] > 2]

    def must_be_solid(self) -> list[BlockPos]:
        """Natural blocks the plan relies on that are visible before digging: the floor behind
        and at both ends of the trench, and the floor in front up to the stands."""
        iw, _ = self.interior
        out: list[BlockPos] = []
        for u in range(0, iw + 3):
            out.append(self.at(u, 0, 1))  # behind the bottom row
        out.append(self.at(0, 0))  # left end of the trench (the optional corner stays natural)
        out.append(self.at(iw + 2, 0))  # right end
        for u in range(-1, iw + 3):
            for w in range(1, self.stand_front + 1):
                out.append(self.at(u, 0, -w))  # floor in front, up to the stands
        for pit in self.pits():
            out.append(pit)  # dug later: must be a block now (not lava, not a hole)
            out += _side_neighbours(pit)  # the pit's walls (nothing finds a way out)
        return _unique(out)

    def solid_after_dig(self, dug: BlockPos) -> list[BlockPos]:
        """Blocks that become visible (and must be solid) once ``dug`` is dug: the floor under a
        trench cell or under the reservoir."""
        if dug in self.pits() or dug in self.trench():
            return [dug.offset(0, -1, 0)]
        return []

    def dig_stand(self, dug: BlockPos) -> BlockPos:
        """Feet cell right beside a dug cell from which its floor is seen: in front of a trench
        cell, on the frame side of a pit."""
        u, v, w = self.site.local(dug)
        return self.at(u, v + 1, w + 1) if dug in self.pits() else self.at(u, v + 1, w - 1)

    def must_be_clear(self) -> list[BlockPos]:
        """Cells that must be free (air or cleared): the frame plane above the trench, the access
        cells in front, the stands' body cells and the high-wall pillar's column."""
        iw, ih = self.interior
        out: list[BlockPos] = []
        for v in range(1, ih + 2):
            for u in range(0, iw + 2):
                out.append(self.at(u, v))  # frame plane above the trench (frame, interior, top corners)
                for w in range(1, self.stand_front + 1):
                    out.append(self.at(u, v, -w))  # access in front
        for u in range(0, iw + 2):
            out.append(self.at(u, ih + 2, -self.stand_front))  # head room on the pillar
        return _unique(out)

    def stands(self) -> list[BlockPos]:
        """Feet cells of the pouring stands (left to right)."""
        iw, _ = self.interior
        return [self.at(u, 1, -self.stand_front) for u in range(0, iw + 2)]

    def pillar_stand(self) -> BlockPos:
        """Feet cell on the floor where the 2-block pillar for the high wall goes up."""
        return self.at(self.pillar_u, 1, -self.stand_front)

    def reservoir_cell(self) -> BlockPos:
        """The one-bucket lava reservoir: a one-cell pit in the floor in front of the frame."""
        return self.at(self.pillar_u, 0, -self.reservoir_front)

    def parking_cell(self) -> BlockPos:
        """The one-bucket water parking pit: a one-cell pit in the floor in front of the left
        column, two cells from the reservoir (water beside lava would turn it to obsidian)."""
        return self.at(-1, 0, -(self.stand_front + 1))

    def pits(self) -> list[BlockPos]:
        """Cells dug into the floor in front of the frame (reservoir mode only)."""
        return [self.reservoir_cell(), self.parking_cell()] if self.reservoir else []

    def light_face(self) -> BlockFace:
        """The top face of B1 inside the frame: fire there lights the portal (fire last)."""
        return BlockFace(self.label_cell("B1"), Face.UP)

    def light_cell(self) -> BlockPos:
        return self.light_face().adjacent

    # -- pouring faces ----------------------------------------------------------------------------------------------
    def back_face(self, cell: BlockPos) -> BlockFace:
        """The face of the block behind ``cell`` (``w + 1``) that points at ``cell``."""
        u, v, w = self.site.local(cell)
        return BlockFace(self.at(u, v, w + 1), self.site.front_face)

    def faces_into(self, cell: BlockPos, solid: Callable[[BlockPos], bool | None]) -> list[BlockFace]:
        """Faces a pour into ``cell`` can click: the back face first, then the top face of the
        block below, then the side neighbours in the plane; only neighbours ``solid`` says are
        solid (True) are returned."""
        out: list[BlockFace] = []
        back = self.back_face(cell)
        if solid(back.block) is True:
            out.append(back)
        below = cell.offset(0, -1, 0)
        if solid(below) is True:
            out.append(BlockFace(below, Face.UP))
        for h in (self.site.along, self.site.along.opposite):
            n = BlockPos(cell.x + h.dx, cell.y, cell.z + h.dz)
            if solid(n) is True:
                out.append(BlockFace(n, h.opposite.face))
        return out

    def describe(self) -> dict[str, object]:
        d = dict(self.site.describe())
        d.update({"interior": list(self.interior), "reservoir": self.reservoir, "stand_front": self.stand_front, "reservoir_front": self.reservoir_front, "pillar_u": self.pillar_u})
        return d

    @classmethod
    def from_attrs(cls, attrs: dict[str, object]) -> "FramePlan":
        it = attrs.get("interior", [2, 3])
        assert isinstance(it, (list, tuple))
        return cls(
            FrameSite.from_attrs(attrs),
            interior=(int(it[0]), int(it[1])),
            reservoir=bool(attrs.get("reservoir", True)),
            stand_front=int(attrs.get("stand_front", 1)),  # type: ignore[arg-type]
            reservoir_front=int(attrs.get("reservoir_front", 4)),  # type: ignore[arg-type]
            pillar_u=int(attrs.get("pillar_u", 1)),  # type: ignore[arg-type]
        )


# --- water contact (gate.portal.water_before_lava) -----------------------------------------------------------------


@dataclass(frozen=True)
class WaterContact:
    """Water around a lava target cell: the ``portal.frame_cell`` payload fields."""

    water_in_or_beside: bool
    water_only_below: bool

    @property
    def ready(self) -> bool:
        return self.water_in_or_beside and not self.water_only_below

    def payload(self) -> dict[str, bool]:
        return {"water_in_or_beside": self.water_in_or_beside, "water_only_below": self.water_only_below}


def water_contact(target: BlockPos, water: Iterable[BlockPos]) -> WaterContact:
    """Water in the target, beside it or above it (ready), or only below it (never ready)."""
    ws = set(water)
    near = {target, target.offset(0, 1, 0), *_side_neighbours(target)}
    beside = bool(ws & near)
    below = target.offset(0, -1, 0) in ws
    return WaterContact(water_in_or_beside=beside, water_only_below=below and not beside)


def contact_touches(target: BlockPos, contact: BlockPos) -> bool:
    """``contact`` touches ``target`` on a side or the top (the only valid contacts)."""
    return contact == target.offset(0, 1, 0) or contact in _side_neighbours(target)


# --- site search (pure part) ----------------------------------------------------------------------------------------


def horizontal_gap(feet: Vec3, cell: BlockPos) -> float:
    """Horizontal gap between a feet position and a block cell (0 inside the cell's column)."""
    gx = max(cell.x - feet.x, 0.0, feet.x - (cell.x + 1))
    gz = max(cell.z - feet.z, 0.0, feet.z - (cell.z + 1))
    return math.hypot(gx, gz)


def chebyshev(a: BlockPos, b: BlockPos) -> int:
    return max(abs(a.x - b.x), abs(a.z - b.z))


def plan_cells(plan: FramePlan) -> set[BlockPos]:
    """Every cell the plan builds, digs or occupies (for overlap and lava checks)."""
    cells = set(plan.frame_cells().values()) | set(plan.corners()) | set(plan.interior_cells())
    cells |= set(plan.trench()) | set(plan.back_wall()) | set(plan.stands())
    cells |= set(plan.pits())
    return cells


def site_ok(plan: FramePlan, lava: Iterable[BlockPos], *, stand_gap: float, keep_off: int = 2) -> bool:
    """The plan keeps clear of known lava: no plan cell within ``keep_off`` (horizontal
    Chebyshev, within 3 levels) of a lava cell, and every stand (and the reservoir stand) keeps
    a horizontal gap of at least ``stand_gap`` from every lava cell other than the reservoir."""
    lv = list(lava)
    res = plan.reservoir_cell() if plan.reservoir else None
    for c in plan_cells(plan):
        for l in lv:
            if abs(c.y - l.y) <= 3 and chebyshev(c, l) < keep_off:
                return False
    for s in plan.stands():
        feet = Vec3(s.x + 0.5, float(s.y), s.z + 0.5)
        for l in lv:
            if l == res:
                continue
            if abs(s.y - 1 - l.y) <= 4 and horizontal_gap(feet, l) < stand_gap:
                return False
    return True


def candidate_sites(
    lava: Iterable[BlockPos],
    floor_y: int,
    *,
    rings: Iterable[int] = (6, 8, 10, 12),
    interior: tuple[int, int] = (2, 3),
    reservoir: bool = True,
    stand_front: int = 1,
    reservoir_front: int = 4,
    pillar_u: int = 1,
    stand_gap: float = 2.5,
    near: Vec3 | None = None,
    limit: int = 16,
) -> list[FramePlan]:
    """Frame plans around a lava pool, best first.

    For each side of the pool's bounding box and each ring distance, a frame whose front faces
    the pool (the stands lie between the frame and the pool, so trips are short) is placed with
    its bottom row at ``floor_y - 1`` (the trench). Plans that pass :func:`site_ok` are scored
    by the walk from the stands to the pool edge plus the distance from ``near`` (the player).
    """
    lv = list(lava)
    if not lv:
        return []
    x0, x1 = min(c.x for c in lv), max(c.x for c in lv)
    z0, z1 = min(c.z for c in lv), max(c.z for c in lv)
    cx, cz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
    out: list[tuple[float, FramePlan]] = []
    seen: set[tuple[int, int, int, str]] = set()
    iw, _ = interior
    for d in rings:
        for front in Heading:
            # the frame lies ``d`` blocks beyond the pool edge on the side opposite to ``front``
            # (``front`` points from the frame back toward the pool)
            back = front.opposite
            along = Heading.of_delta(-front.dz, front.dx)
            span = range(-(iw + 4), iw + 5)
            if back is Heading.SOUTH:
                anchors = [(int(math.floor(cx)) + k, z1 + d) for k in span]
            elif back is Heading.NORTH:
                anchors = [(int(math.floor(cx)) + k, z0 - d) for k in span]
            elif back is Heading.EAST:
                anchors = [(x1 + d, int(math.floor(cz)) + k) for k in span]
            else:
                anchors = [(x0 - d, int(math.floor(cz)) + k) for k in span]
            for ax, az in anchors:
                key = (ax, az, d, front.name)
                if key in seen:
                    continue
                seen.add(key)
                site = FrameSite(BlockPos(ax, floor_y - 1, az), along, front)
                plan = FramePlan(site, interior=interior, reservoir=reservoir, stand_front=stand_front, reservoir_front=reservoir_front, pillar_u=pillar_u)
                if not site_ok(plan, lv, stand_gap=stand_gap):
                    continue
                mid = plan.at(pillar_u, 1, -stand_front)
                to_pool = min(math.hypot(mid.x + 0.5 - (l.x + 0.5), mid.z + 0.5 - (l.z + 0.5)) for l in lv)
                to_me = 0.0 if near is None else math.hypot(mid.x + 0.5 - near.x, mid.z + 0.5 - near.z)
                # frames centred on the pool's axis first (the trips stay straight)
                off_axis = abs((mid.x + 0.5 - cx) if back in (Heading.NORTH, Heading.SOUTH) else (mid.z + 0.5 - cz))
                out.append((to_pool + 0.3 * to_me + 0.5 * off_axis, plan))
    out.sort(key=lambda t: t[0])
    return [p for _, p in out[:limit]]


def _side_neighbours(c: BlockPos) -> list[BlockPos]:
    return [c.offset(1, 0, 0), c.offset(-1, 0, 0), c.offset(0, 0, 1), c.offset(0, 0, -1)]


def _unique(cells: Iterable[BlockPos]) -> list[BlockPos]:
    seen: set[BlockPos] = set()
    out: list[BlockPos] = []
    for c in cells:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


__all__ = [
    "CastStep",
    "CellRole",
    "FramePlan",
    "FrameSite",
    "WaterContact",
    "candidate_sites",
    "chebyshev",
    "contact_touches",
    "horizontal_gap",
    "plan_cells",
    "site_ok",
    "water_contact",
]
