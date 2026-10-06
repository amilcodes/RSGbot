"""Plugs and walls: block a tunnel end, or put a two-high wall between the player and a threat.

:func:`plug_toward` fills, in the cardinal direction of the threat, the cells 1..``layers`` away
at feet and head height (the far layer first: the near one would hide its supports). In a 1-wide
tunnel that closes the end, and a two-layer plug keeps the mob two blocks from the player's
cell, past the MC-2310 corner hits (``bug.mc2310_corner_hits``) and past the 1.43-block zombie
reach; in the open it is a wall a shooter cannot see through and a magma cube cannot path
around. A cell that holds lava stops the plug (``survival.lava_in_plan``); a cell the mob
stands in fails the placement, which is why the threat response only plugs when the mob is at
least ``plug_min_gap_blocks`` away (or unseen and no damage was taken).

Verification: every cell is solid by a verified placement (F3 targeted block on the placed
block) or by a probe; the near layer is probed again at the end.
"""

from __future__ import annotations

from dataclasses import dataclass

import math

from rsg.core.units import BlockPos, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3
from rsg.motor.geometry import Heading, feet_block

from .base import SkillFailure, SurvivalRun
from .builder import Builder, center


@dataclass
class PlugResult:
    heading: Heading
    cells: list[BlockPos]
    placed: int
    layers: int
    verified: bool


def plug_cells(here: BlockPos, heading: Heading, layers: int, *, height: int = 2, start: int = 1, width: int = 1) -> list[BlockPos]:
    """Cells of the plug, far layer first; within a layer the centre column first (feet, then head),
    then the side columns (``width`` 3: one either side across the heading)."""
    out: list[BlockPos] = []
    sides = [0] + [o for k in range(1, (width - 1) // 2 + 1) for o in (k, -k)]
    side = heading.left
    for k in range(start + layers - 1, start - 1, -1):
        for o in sides:
            for dy in range(height):
                c = heading.step(here, k, dy)
                out.append(c.offset(side.dx * o, 0, side.dz * o))
    return out


async def plug_toward(run: SurvivalRun, b: Builder, heading: Heading, *, layers: int | None = None, height: int = 2, start: int = 1, width: int = 1) -> PlugResult:
    """Close the cells toward ``heading`` (see the module docstring)."""
    n = run.cfg.plug_layers if layers is None else layers
    _, feet, here = await b.feet()
    if abs(feet.x - (here.x + 0.5)) > 0.2 or abs(feet.z - (here.z + 0.5)) > 0.2:
        here = await center(run)  # the hitbox must not reach into the near layer's cells
    cells = plug_cells(here, heading, n, height=height, start=start, width=width)
    placed = 0
    try:
        for c in cells:
            if await b.place(c, stands=[here]):
                placed += 1
    except SkillFailure as f:
        if f.reason in ("survival.lava_in_plan", "survival.not_enough_blocks", "core.death", "motor.took_damage", "motor.fell"):
            raise
        raise SkillFailure("survival.plug_failed", f"{heading.name.lower()} plug: {f.reason} {f.detail}", partial=bool(run.evidence), data={"placed": placed}) from None
    near = plug_cells(here, heading, 1, height=height, start=start)  # the centre column of the near layer
    ok = True
    for c in near:
        if await b.probe(c, refresh=True) is not True:
            ok = False
    ok = ok and all(b.solid(c) is True for c in cells)
    if not ok:
        raise SkillFailure("survival.plug_failed", f"{heading.name.lower()} plug not seen solid", partial=bool(run.evidence))
    run.note(f"plugged {heading.name.lower()} ({n} layers, {placed} placed)")
    return PlugResult(heading, cells, placed, n, ok)


@dataclass
class PocketResult:
    heading: Heading
    depth: int
    plug: PlugResult


async def find_wall(run: SurvivalRun, *, avoid: list[float], max_blocks: float, half_angle: float = 90.0) -> tuple[Heading, BlockPos] | None:
    """The nearest wall (a solid block at head height, F3 targeted block, within ``max_blocks``) along a
    cardinal heading at least ``half_angle`` degrees from every bearing in ``avoid`` (the threat, lava)."""
    s = await run.snap(F3)
    pos = s.position
    if pos is None:
        return None
    here = feet_block(pos)
    best: tuple[float, Heading, BlockPos] | None = None
    for h in (Heading.SOUTH, Heading.WEST, Heading.NORTH, Heading.EAST):
        if any(abs(wrap_degrees(h.yaw - a)) < half_angle for a in avoid):
            continue
        await run.m.aim.look_to(Facing(h.yaw, 0.0), 3.0, stepping=False)
        s = await run.snap(F3)
        tb = s.targeted_block
        if tb is None or tb.y not in (here.y, here.y + 1):
            continue
        d = math.hypot(tb.x + 0.5 - pos.x, tb.z + 0.5 - pos.z)
        if d > max_blocks:
            continue
        if best is None or d < best[0]:
            best = (d, h, tb)
    return None if best is None else (best[1], best[2])


async def pocket_into_wall(run: SurvivalRun, b: Builder, heading: Heading, wall: BlockPos, *, depth: int | None = None) -> PocketResult:
    """Walk up to ``wall``, tunnel ``pocket_depth_blocks`` 1-wide cells into it and plug the way in
    behind (``plug_layers`` thick): natural rock on every other side. Fails ``survival.plug_failed``."""
    n = run.cfg.pocket_depth_blocks if depth is None else depth
    await b.dig_guard(wall)  # an angry piglin may stand in front of the wall: never dig into it
    s = await run.snap(F3)
    pos = s.position
    if pos is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(run.evidence))
    here = feet_block(pos)
    # the cell in front of the wall on the player's row/column
    if heading in (Heading.NORTH, Heading.SOUTH):
        stand = BlockPos(here.x, here.y, wall.z - heading.dz)
    else:
        stand = BlockPos(wall.x - heading.dx, here.y, here.z)
    if stand != here:
        r = run.keep(await run.m.move.walk_to(Vec3(stand.x + 0.5, here.y, stand.z + 0.5), 0.3))
        if not r.ok:
            raise SkillFailure("survival.plug_failed", f"could not reach the wall ({r.reason})", partial=bool(run.evidence))
    tool = await b.best_tool()
    r = run.keep(await run.m.move.tunnel(heading, n, width=1, tool=tool))
    if not r.ok and not r.partial:
        raise SkillFailure("survival.plug_failed", f"could not dig the pocket ({r.reason})", partial=bool(run.evidence))
    dug = int(r.data.get("cells", n))
    if dug < run.cfg.plug_layers + 1:
        raise SkillFailure("survival.plug_failed", f"pocket only {dug} deep ({r.reason})", partial=bool(run.evidence))
    b2 = Builder(run, materials=b.materials)
    plug = await plug_toward(run, b2, heading.opposite)
    run.note(f"pocket {dug} deep into the {heading.name.lower()} wall, plugged behind")
    return PocketResult(heading, dug, plug)


def heading_toward(bearing: float) -> Heading:
    """The cardinal heading nearest a world bearing (Minecraft yaw)."""
    return Heading.from_yaw(bearing)


__all__ = ["PlugResult", "PocketResult", "find_wall", "heading_toward", "plug_cells", "plug_toward", "pocket_into_wall"]
