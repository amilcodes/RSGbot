"""Looking for lava: camera sweeps that collect lava cells, and F3 reads that verify them.

A sweep turns the camera through a set of yaws and pitches. Lava cells come from:

* a hazard reading that vouches for its whole range (no coverage attached: the SimBody's
  visible lava blocks with their surface positions): each position is a cell;
* the F3 targeted-fluid line whenever the crosshair rests on lava: an exact cell.

A pixel reading (it carries a coverage, live confidence 0.5, below every floor) only says
where lava was seen: its positions are measured to a raised plane, so they are *seeds*, looked
at by :func:`verify_lava`, whose F3 read names the real cell (the crosshair ray through the
estimate meets the real surface). Verified cells then grow the pool through their
neighbours, read the same way. Distant cues the detector reports (``hazard.lava``,
``structure.lava_pool``, ``block.minecraft.lava``) are kept for walking. An unknown hazard
channel is never "no lava": the sweep says how many captures had it unreadable (a
view-limited reading is not unreadable).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.observation import HazardKind, ObsChannel
from rsg.core.units import BlockPos, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3
from rsg.motor.geometry import estimate_position, facing_toward
from rsg.skills.survival.base import DEADLY_OR_BLIND

from ..overworld.base import FieldRun
from .pool import LavaPool, lava_cells_from_hazards

LAVA_CUE_CLASSES: tuple[str, ...] = ("hazard.lava", "structure.lava_pool", "block.minecraft.lava")
HAZARDS = ObsChannel.HAZARDS


@dataclass
class LavaSweep:
    cells: set[BlockPos] = field(default_factory=set)
    cues: list[Vec3] = field(default_factory=list)
    unknown_captures: int = 0
    captures: int = 0
    evidence: list[Evidence] = field(default_factory=list)
    seeds: list[Vec3] = field(default_factory=list)
    """Lava a pixel reading saw (estimated positions): looked at and read on F3 before they count."""
    view_limited: bool = False
    """Some capture carried a pixel (view-limited) reading: its cells are not the whole pool."""


def lava_reading(s: Any) -> tuple[set[BlockPos], list[Vec3]]:
    """(cells, seeds) one capture shows: cells from a reading that vouches for its range and from the F3
    targeted-fluid line; seeds from a pixel reading's lava (any confidence: what it saw is evidence)."""
    cells: set[BlockPos] = set()
    seeds: list[Vec3] = []
    if s.raw_hazard_coverage is None and s.hazards is not None:
        cells |= lava_cells_from_hazards(s.hazards)
    else:
        seeds = [h.position for h in s.hazard_items(HazardKind.LAVA) if h.position is not None]
    tf = s.targeted_fluid
    if tf is not None and "lava" in tf[1]:
        cells.add(tf[0])
    return cells, seeds


async def sweep_for_lava(run: FieldRun, *, pitches: tuple[float, ...], step_deg: float, center_yaw: float | None = None, span_deg: float = 360.0) -> LavaSweep:
    """Turn through ``span_deg`` of yaw around ``center_yaw`` (default: all round) at each pitch."""
    out = LavaSweep()
    s = await run.snap(F3, HAZARDS)
    base = center_yaw if center_yaw is not None else (s.facing.yaw if s.facing is not None else 0.0)
    n = max(1, int(round(span_deg / step_deg)))
    offsets = [0.0] if span_deg <= 0 else [(-span_deg / 2.0 + (k + 0.5) * span_deg / n) if span_deg < 360.0 else k * step_deg for k in range(n)]
    for pitch in pitches:
        for off in offsets:
            yaw = wrap_degrees(base + off)
            r = await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=3.0, stepping=None)
            if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
                run.keep(r)
            s = await run.snap(F3, HAZARDS)
            out.captures += 1
            if s.hazards is None and s.hazard_coverage is None:
                out.unknown_captures += 1  # unreadable; a view-limited reading with a usable coverage is not
            cells, seeds = lava_reading(s)
            out.view_limited = out.view_limited or s.raw_hazard_coverage is not None
            for q in seeds:
                if all(q.distance(o) > 1.5 for o in out.seeds):
                    out.seeds.append(q)
            if cells - out.cells:
                ev = s.evidence(HAZARDS, EvidenceKind.READING, f"{len(cells)} lava cells in view")
                if ev is not None:
                    out.evidence.append(ev)
            out.cells |= cells
            for d in s.detections or ():
                if not d.cls.startswith(LAVA_CUE_CLASSES):
                    continue
                p = estimate_position(run.mc, s, d)
                if p is not None and all(q.horizontal_distance(p) > 4.0 for q in out.cues):
                    out.cues.append(p)
                    ev = s.detection_evidence(f"{d.cls} at about {p.x:.0f},{p.y:.0f},{p.z:.0f}")
                    if ev is not None:
                        out.evidence.append(ev)
    return out


def _sides(c: BlockPos) -> tuple[BlockPos, ...]:
    return (c.offset(1, 0, 0), c.offset(-1, 0, 0), c.offset(0, 0, 1), c.offset(0, 0, -1))


@dataclass
class PoolRead:
    """What :func:`verify_lava` did: the looks it spent, and whether the pool may go on past the cells read (a
    neighbour left unread when the looks ran out, or one F3 could not settle from here: beyond its reach, hidden)."""

    looks: int = 0
    open: bool = False
    beyond: list[Vec3] = field(default_factory=list)
    """Walking cues for seeds whose look read nothing at all: the lava lies past the F3 line's reach along that
    bearing (a pixel estimate on the raised plane reads far nearer than the lava)."""


async def verify_lava(run: FieldRun, pool: LavaPool, seeds: list[Vec3], *, need: int | None, max_looks: int) -> PoolRead:
    """Grow ``pool`` with cells read on the F3 targeted-fluid line until it holds ``need`` cells (None: until no
    neighbour is left unread, the pool's whole visible surface) or ``max_looks`` looks are spent: every seed looked at
    first (the F3 line names the real cell behind a pixel estimate), then the same-level neighbours of the verified
    cells, the pool's inside before its rim. Whatever lava cell the crosshair lands on counts; a neighbour is settled
    as no lava only when F3 names a block or an empty fluid line in it. Pause tier: each look is a few world ticks."""
    probed: set[BlockPos] = set()
    queue = list(seeds)
    out = PoolRead()
    unsettled = 0
    frontier: set[BlockPos] = set()
    while out.looks < max_looks and (need is None or len(pool.cells) < need):
        s0, feet = await run.feet()
        cell: BlockPos | None = None
        if queue:
            point = queue.pop(0)
        else:
            frontier = {n for c in pool.cells for n in _sides(c) if n not in pool.cells and n not in probed and n not in pool.dry}
            if not frontier:
                break
            # the cell with the most verified lava beside it first (a pool's inside before its rim), then the nearest
            cell = min(frontier, key=lambda n: (-sum(1 for m in _sides(n) if m in pool.cells), (n.x + 0.5 - feet.x) ** 2 + (n.z + 0.5 - feet.z) ** 2))
            probed.add(cell)
            point = pool.surface_point(cell)
        out.looks += 1
        goal = facing_toward(run.mc.eye(feet), point, s0.facing.yaw if s0.facing is not None else 0.0)
        r = await run.m.aim.look_to(goal, tol_deg=1.0, stepping=None)
        if not r.ok:
            run.keep(r)
            unsettled += 1
            if r.reason in DEADLY_OR_BLIND:
                break
            continue
        s = await run.snap(F3)
        tf = s.targeted_fluid
        if tf is not None and "lava" in tf[1]:
            probed.add(tf[0])
            if pool.add([tf[0]]):
                ev = s.f3_evidence(f"lava read at {tf[0].x},{tf[0].y},{tf[0].z}")
                if ev is not None:
                    run.add_evidence([ev])
            if cell is not None and tf[0] != cell:
                unsettled += 1
            continue
        f = s.f3
        if cell is None and f is not None and f.targeted_block is None and f.targeted_fluid is None:
            reach = float(run.mc.facts.f3_target_range)
            d = max(1e-6, math.hypot(point.x - feet.x, point.z - feet.z))
            out.beyond.append(Vec3(feet.x + (point.x - feet.x) / d * reach, feet.y, feet.z + (point.z - feet.z) / d * reach))
        if cell is not None:
            tb = None if f is None else f.targeted_block
            raw = None if f is None else f.targeted_fluid
            if not ((tb is not None and (tb.x, tb.y, tb.z) == (cell.x, cell.y, cell.z)) or (raw is not None and (raw.x, raw.y, raw.z) == (cell.x, cell.y, cell.z))):
                unsettled += 1  # F3 named nothing in that cell (beyond its reach, or a block in front of it)
    left = {n for c in pool.cells for n in _sides(c) if n not in pool.cells and n not in probed and n not in pool.dry}
    out.open = bool(left) or unsettled > 0
    return out


__all__ = ["LAVA_CUE_CLASSES", "LavaSweep", "PoolRead", "lava_reading", "sweep_for_lava", "verify_lava"]
