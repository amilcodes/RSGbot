"""What the ground around the player allows in a fight: a 1-wide tunnel, a cave, the open; lava and edges.

:func:`read_terrain` probes, through the F3 targeted-block line (the :class:`~.builder.Builder`'s
cached probes), the cell above the head and the four side cells at feet and head height:

* ``TUNNEL_1W``: the cell above the head is solid, the two side cells across one axis are solid at
  feet and head, and at least one end along it is open (a dead end has one). Only the nearest mob
  at each end can reach the player there, and a two-layer plug closes an end.
* ``CAVE``: roofed but not 1-wide; ``OPEN``: no block above the head; ``UNKNOWN``: a probe failed.

Hazards come from every frame the probes captured: lava within ``lava_avoid_margin_blocks`` + 1
(``near_lava``), a drop deeper than ``max_voluntary_drop_blocks`` or the void within
``edge_sneak_margin_blocks`` + 1 (``edge``). A hazard channel that was never read leaves both
``None``: unknown, which the decision table treats as hazardous (no fight).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from rsg.core.observation import HazardKind, ObsChannel
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor.context import F3
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.primitives.blocks import lava_near
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun
from .builder import Builder

HAZARDS = ObsChannel.HAZARDS


class TerrainKind(StrEnum):
    TUNNEL_1W = "tunnel_1w"
    CAVE = "cave"
    OPEN = "open"
    UNKNOWN = "unknown"


@dataclass
class TerrainReading:
    kind: TerrainKind
    here: BlockPos | None = None
    axis: Heading | None = None  # tunnel: one open end (the other end is its opposite)
    open_ends: tuple[Heading, ...] = ()
    roofed: bool | None = None
    near_lava: bool | None = None
    edge: bool | None = None
    hazards_known: bool = False
    dimension: Dimension | None = None
    solid: dict[BlockPos, bool | None] = field(default_factory=dict)

    @property
    def axis_yaw(self) -> float | None:
        return None if self.axis is None else self.axis.yaw

    @property
    def hazardous(self) -> bool:
        """Lava or an edge near, or unknown (fail closed): never fight here."""
        return self.near_lava is not False or self.edge is not False

    def summary(self) -> str:
        ax = f" along {self.axis.name.lower()}" if self.axis is not None else ""
        return f"{self.kind.value}{ax}, roofed={self.roofed}, lava={self.near_lava}, edge={self.edge}"


def edge_near(run: SurvivalRun, s: Snapshot, pos: Vec3, *, extra: float = 0.0) -> bool | None:
    """A void or a deep drop within the edge margin (+ ``extra``); None when the hazard channel is unknown."""
    if not s.hazards_known:
        return None
    risk = run.risk
    margin = risk.edge_sneak_margin_blocks + 1.0 + extra
    for h in s.hazards or ():
        d = h.distance_est
        if h.position is not None:
            d = pos.horizontal_distance(h.position)
        if d is None or d > margin:
            continue
        if h.kind is HazardKind.VOID:
            return True
        if h.kind is HazardKind.DROP and (h.depth_blocks is None or h.depth_blocks > risk.max_voluntary_drop_blocks):
            return True
    return False


async def read_terrain(run: SurvivalRun, b: Builder | None = None) -> TerrainReading:
    """Probe the cells around the player (see the module docstring)."""
    b = b or Builder(run)
    s = await run.snap(F3, HAZARDS)
    pos = s.position
    if pos is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(run.evidence))
    here = feet_block(pos)
    r = TerrainReading(TerrainKind.UNKNOWN, here=here, dimension=s.dimension)
    snaps = [s]

    async def probe(c: BlockPos) -> bool | None:
        v = await b.probe(c)
        r.solid[c] = v
        if run.mc.last is not None:
            snaps.append(run.mc.last)
        return v

    roof = await probe(here.offset(0, 2, 0))
    r.roofed = roof
    sides: dict[Heading, tuple[bool | None, bool | None]] = {}
    for h in (Heading.SOUTH, Heading.WEST, Heading.NORTH, Heading.EAST):
        sides[h] = (await probe(h.step(here)), await probe(h.step(here, dy=1)))
    open_ = tuple(h for h, (f, hd) in sides.items() if f is False and hd is False)
    walled = {h for h, (f, hd) in sides.items() if f is True and hd is True}
    r.open_ends = open_
    if roof is True:
        for axis in (Heading.SOUTH, Heading.WEST):
            across = {axis.left, axis.right}
            ends = [h for h in (axis, axis.opposite) if h in open_]
            if across <= walled and ends:
                r.kind = TerrainKind.TUNNEL_1W
                r.axis = ends[0]
                break
        else:
            r.kind = TerrainKind.CAVE
    elif roof is False:
        r.kind = TerrainKind.OPEN
    # hazards from every frame the probes captured
    known = [x for x in snaps if x.hazards_known]
    r.hazards_known = bool(known)
    if known:
        margin = run.risk.lava_avoid_margin_blocks + 1.0
        r.near_lava = bool(b.lava) or any(lava_near(run.mc, x, pos, margin=margin) for x in known)
        edges = [edge_near(run, x, pos) for x in known]
        r.edge = True if any(e is True for e in edges) else (False if all(e is False for e in edges) else None)
    elif b.lava:
        r.near_lava = True
    return r


__all__ = ["TerrainKind", "TerrainReading", "edge_near", "read_terrain"]
