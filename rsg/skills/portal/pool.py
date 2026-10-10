"""The lava pool as perception sees it, and where to stand to scoop it (pure, unit-tested).

Lava cells come from the hazard channel (``HazardObservation`` of kind LAVA carries the
surface position) and from the F3 targeted fluid. A cell that showed lava is a *candidate*
source; perception cannot tell a source from flowing lava, so a cell is known to be a source
only when a bucket filled from it (HUD: the lava bucket appeared), and known *dry* when a
scoop aimed at it did not fill the bucket or when it was scooped (an emptied pool cell refills
with flowing lava, which a bucket cannot take).

Stands for scooping keep the risk policy's lava margin (plus a gap) from every lava cell, so
the motor's walk never refuses them, and put the eye within block reach of the cell's surface.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

from rsg.core.observation import HazardKind, HazardObservation
from rsg.core.units import BlockPos, Vec3

from .frame import horizontal_gap

LAVA_SURFACE_FRACTION = 0.85
"""Aim point height inside a lava cell, just under the fluid's top surface (a ray from above
enters the cell through the surface; a deeper point is hidden by the pool's rim sooner)."""

EYE_OVER_SURFACE = 0.1
"""A scoop stand's eye must be at least this far above the lava cell's aim point: a surface at or above the eye is
hidden behind the pool's rim (a raised pool, live S2 v5: the stands at the valley floor read every cell "dry")."""


def surface_above_eye(pool: "LavaPool", feet_y: float, eye_height: float) -> bool:
    """Some candidate source's surface lies at or above the eye of a player standing at ``feet_y``."""
    eye = feet_y + eye_height
    return any(pool.surface_point(c).y > eye - EYE_OVER_SURFACE for c in pool.candidates())


def lava_cells_from_hazards(hazards: Iterable[HazardObservation] | None) -> set[BlockPos]:
    """Cells of the visible lava hazards (the surface position's block)."""
    out: set[BlockPos] = set()
    for h in hazards or ():
        if h.kind is HazardKind.LAVA and h.position is not None:
            out.add(h.position.block())
    return out


@dataclass
class LavaPool:
    """Lava cells seen, scooped and found dry during one set piece."""

    cells: set[BlockPos] = field(default_factory=set)
    scooped: set[BlockPos] = field(default_factory=set)
    dry: set[BlockPos] = field(default_factory=set)

    def add(self, cells: Iterable[BlockPos]) -> int:
        n = len(self.cells)
        self.cells |= set(cells)
        return len(self.cells) - n

    def candidates(self) -> list[BlockPos]:
        """Cells that may still hold a source (seen as lava, not scooped, not found dry)."""
        return sorted(self.cells - self.scooped - self.dry, key=lambda c: (c.y, c.x, c.z))

    @property
    def remaining(self) -> int:
        return len(self.cells - self.scooped - self.dry)

    def mark_scooped(self, cell: BlockPos) -> None:
        self.scooped.add(cell)

    def mark_dry(self, cell: BlockPos) -> None:
        self.dry.add(cell)

    def bbox(self) -> tuple[int, int, int, int] | None:
        if not self.cells:
            return None
        return min(c.x for c in self.cells), min(c.z for c in self.cells), max(c.x for c in self.cells), max(c.z for c in self.cells)

    def floor_y(self) -> int | None:
        """The feet level around a surface pool: one above its highest lava cell."""
        if not self.cells:
            return None
        return max(c.y for c in self.cells) + 1

    def center(self) -> Vec3 | None:
        bb = self.bbox()
        if bb is None:
            return None
        y = max(c.y for c in self.cells)
        return Vec3((bb[0] + bb[2] + 1) / 2.0, float(y), (bb[1] + bb[3] + 1) / 2.0)

    def surface_point(self, cell: BlockPos) -> Vec3:
        return Vec3(cell.x + 0.5, cell.y + LAVA_SURFACE_FRACTION, cell.z + 0.5)


@dataclass(frozen=True)
class ScoopOption:
    cell: BlockPos
    stand: Vec3  # feet point (not necessarily a cell centre: the closest point the lava margin allows)
    eye_distance: float
    walk: float

    @property
    def stand_cell(self) -> BlockPos:
        return self.stand.block()


def scoop_options(
    pool: LavaPool,
    *,
    feet_y: int,
    eye_height: float,
    reach: float,
    stand_gap: float,
    here: Vec3,
    blocked: set[BlockPos] = frozenset(),  # type: ignore[assignment]
    unsafe_stands: set[BlockPos] = frozenset(),  # type: ignore[assignment]
    extra_lava: Iterable[BlockPos] = (),
    radius: int = 5,
    step: float = 0.25,
) -> list[ScoopOption]:
    """(candidate cell, stand point) pairs, nearest walk first.

    Stand points lie on a ``step`` grid around the pool at feet level ``feet_y``; each keeps a
    horizontal gap of at least ``stand_gap`` from every lava cell (``extra_lava``: e.g. the
    reservoir), its hitbox column is not ``blocked`` (cells the frame plan builds on) nor in
    ``unsafe_stands``, and its eye (feet + ``eye_height``) is within ``reach`` of the
    candidate's surface point. For each stand the nearest candidate is listed first, because a
    nearer source would take the bucket's fill ray.
    """
    lava = set(pool.cells) | set(extra_lava)
    cands = pool.candidates()
    if not cands:
        return []
    bb = pool.bbox()
    assert bb is not None
    x0, z0, x1, z1 = bb
    out: list[ScoopOption] = []
    n_x = int(round((x1 - x0 + 1 + 2 * radius) / step))
    n_z = int(round((z1 - z0 + 1 + 2 * radius) / step))
    best_per_cell: dict[BlockPos, ScoopOption] = {}
    for i in range(n_x + 1):
        fx = x0 - radius + i * step
        for j in range(n_z + 1):
            fz = z0 - radius + j * step
            feet = Vec3(fx, float(feet_y), fz)
            col = feet.block()
            if col in blocked or col in unsafe_stands or col in lava or col.offset(0, -1, 0) in lava or col.offset(0, -1, 0) in blocked:
                continue
            if any(abs(feet_y - 1 - l.y) <= 4 and horizontal_gap(feet, l) < stand_gap for l in lava):
                continue
            eye = Vec3(fx, feet_y + eye_height, fz)
            walk = math.hypot(fx - here.x, fz - here.z)
            for c in cands:
                sp = pool.surface_point(c)
                if sp.y > eye.y - EYE_OVER_SURFACE:
                    continue  # the surface at or above the eye: the rim hides it
                d = eye.distance(sp)
                if d > reach:
                    continue
                opt = ScoopOption(c, feet, d, walk)
                cur = best_per_cell.get(c)
                if cur is None or (opt.walk, opt.eye_distance) < (cur.walk, cur.eye_distance):
                    best_per_cell[c] = opt
    out = list(best_per_cell.values())
    out.sort(key=lambda o: (round(o.walk, 1), o.eye_distance))
    return out


__all__ = ["EYE_OVER_SURFACE", "LAVA_SURFACE_FRACTION", "LavaPool", "ScoopOption", "lava_cells_from_hazards", "scoop_options", "surface_above_eye"]
