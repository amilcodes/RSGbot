"""``nether.exit_home_portal``: leave the Nether through the original (home) portal.

The research's decision rule: return through the entry portal (known coordinates, the respawn
point beside it on the Overworld side, zero obsidian). The portal is the Nether portal linked
to the respawn base in the coordinate book (or the latest recorded one). The player travels
back (the travel skill's fixed-height route), walks in through the walled portal's doorway, and
waits until the F3 dimension reads the Overworld (the evidence). A portal seen unlit (no portal
block where the coordinate book has one) is relit with a carried lighter.

Educated travel (a second portal toward a measured bearing) is the strategist's choice and is
not done here; the outcome reports whether it would be possible (``educated_travel_available``:
the obsidian for a frame, fact ``portal.frame``, and a lighter carried).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor.geometry import BlockFace, Face
from rsg.motor.primitives.blocks import CellState, probe_cell
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.common import portal_transit, read_inventory, travel_to
from rsg.skills.survival.signals import active_respawn, portal_pair

from .base import F3, NetherRun, NetherSkill, make_spec
from .events import LeftNether
from .travel import travel

NAME = "nether.exit_home_portal"
PORTAL_BLOCK = "minecraft:nether_portal"
LIGHTERS = ("minecraft:flint_and_steel", "minecraft:fire_charge")
OBSIDIAN = "minecraft:obsidian"


class ExitParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    transit_ticks: int | None = Field(None, ge=80, le=2000)


def home_entry(run: NetherRun) -> CoordEntry | None:
    """The home Nether portal entry: linked to the respawn base, else the latest recorded one."""
    bed = active_respawn(run.view)
    if bed is not None:
        _, np_ = portal_pair(run.view, bed.pos)
        if np_ is not None:
            return np_
    entries = run.view.coords.query(CoordKind.NETHER_PORTAL, Dimension.NETHER)
    if entries:
        # prefer the entry that knows the walled doorway (the arrival skill records it)
        return max(entries, key=lambda e: (bool(e.attrs.get("doorway")), e.stamp.wall))
    return None


def home_portal(run: NetherRun, here: Vec3) -> Vec3 | None:
    e = home_entry(run)
    return e.pos if e is not None else None


def doorway_route(portal: Vec3, attrs: dict[str, Any]) -> tuple[Vec3, Vec3, Vec3] | None:
    """(outside point, doorway point, portal cell point) for a portal walled with one doorway.

    The doorway cells sit in a face plane one block off the portal plane; the outside point is
    two blocks further out along that normal, so the final approach goes straight in through
    the doorway instead of tunnelling into the wall.
    """
    door = attrs.get("doorway") or []
    if not door:
        return None
    low = min((BlockPos(int(c[0]), int(c[1]), int(c[2])) for c in door), key=lambda c: c.y)
    pc = portal.block()
    axis = attrs.get("axis")
    if axis == "x":
        n = (0, 1 if low.z > pc.z else -1)
    elif axis == "z":
        n = (1 if low.x > pc.x else -1, 0)
    else:
        return None
    inside = BlockPos(low.x - n[0], low.y, low.z - n[1])
    out = BlockPos(low.x + 2 * n[0], low.y, low.z + 2 * n[1])
    return out.feet_center(), low.feet_center(), inside.feet_center()


async def relight(run: NetherRun, portal: Vec3) -> bool:
    """Light the frame with a carried lighter: use it on the top face of the frame's bottom block."""
    counts = await read_inventory(run)
    lighter = next((l for l in LIGHTERS if counts.get((l, None), 0) > 0), None)
    if lighter is None:
        return False
    cell = portal.block()
    r = await run.m.items.select(lighter)
    run.keep(r)
    if not r.ok:
        return False
    r = await run.m.aim.look_at_point(BlockFace(cell.offset(0, -1, 0), Face.UP).center(0.02))
    run.keep(r)
    r = await run.m.items.use(1)
    run.keep(r)
    p = await probe_cell(run.mc, cell)
    return p.state is CellState.SOLID and p.block_id == PORTAL_BLOCK


async def approach_portal(run: NetherRun, entry: CoordEntry, here: Vec3) -> tuple[Vec3, Vec3]:
    """Get to the home portal: the fixed-height Nether travel while far, then a plain walk to the
    point outside the walled portal's doorway, through the doorway into the portal plane.
    Returns (the portal cell point to walk into, the standing point outside it)."""
    portal = entry.pos
    route = doorway_route(portal, entry.attrs)
    near = route[0] if route is not None else portal
    if here.horizontal_distance(near) > run.ncfg.exit_travel_switch_blocks:
        await travel(run, near, stop_blocks=run.ncfg.exit_travel_switch_blocks / 2.0)
    r = await travel_to(run, near, tol=0.8 if route is not None else 2.5)
    run.keep(r)
    _, outside = await run.position()
    if route is None:
        return portal, outside
    _, door, inside = route
    r = await run.m.move.walk_to(door, 0.35, sneak=True)  # into the doorway, not yet the portal
    run.keep(r)
    return inside, outside


async def _exit(run: NetherRun, p: ExitParams) -> Outcome:
    s = await run.snap(F3)
    if s.dimension is Dimension.OVERWORLD:
        run.add_evidence([s.f3_evidence("already in the Overworld")])
        return run.succeeded("already in the Overworld")
    if s.dimension is None:
        raise SkillFailure("nether.perception_unknown", "dimension unknown (F3 unreadable)")
    if s.dimension is not Dimension.NETHER:
        raise SkillFailure("nether.wrong_dimension", f"in {s.dimension.value}")
    s, here = await run.position()
    entry = home_entry(run)
    if entry is None:
        raise SkillFailure("nether.no_home_portal", "no Nether portal is recorded")
    counts = await read_inventory(run)
    run.data["educated_travel_available"] = counts.get((OBSIDIAN, None), 0) >= run.nf.portal_frame_obsidian and any(counts.get((l, None), 0) > 0 for l in LIGHTERS)
    portal, outside = await approach_portal(run, entry, here)
    ticks = p.transit_ticks or run.ncfg.portal_transit_ticks
    try:
        # the transit itself is the evidence (F3 dimension): no separate lit check first
        await portal_transit(run, Vec3(portal.x, portal.y, portal.z), Dimension.OVERWORLD, max_ticks=ticks)
    except SkillFailure as f:
        if f.reason != "survival.portal_failed":
            raise
        # not sent across: is the portal out (a ghast fireball)? Step back out of the frame and
        # look; relight it with a carried lighter
        r = await run.m.move.walk_to(outside, 0.4, sneak=True)
        run.keep(r)
        r = await run.m.aim.look_at_point(portal.block().center())
        run.keep(r)
        probe = await probe_cell(run.mc, portal.block())
        lit = probe.state is CellState.SOLID and probe.block_id == PORTAL_BLOCK
        if lit or not await relight(run, portal):
            raise SkillFailure("nether.portal_unlit", f"no transit at {portal.block()} ({'lit' if lit else 'unlit'}; relight {'not tried' if lit else 'failed'})", partial=bool(run.evidence)) from f
        await portal_transit(run, Vec3(portal.x, portal.y, portal.z), Dimension.OVERWORLD, max_ticks=ticks)
    run.publish(LeftNether(skill=run.name, portal=(portal.x, portal.y, portal.z), dimension_after=Dimension.OVERWORLD.value))
    run.data["portal"] = (portal.x, portal.y, portal.z)
    return run.succeeded("back in the Overworld through the home portal")


EXIT_HOME_PORTAL = NetherSkill(
    make_spec(
        NAME,
        "Leave the Nether through the original portal (relit if needed); reports whether educated travel is possible",
        ExitParams,
        6000,
        36_000,
        tags=("lava_adjacent",),
        risk=RiskClass.LOW,
        phases=("fortress", "exit_locate"),
        milestones=("exit.overworld_return",),
    ),
    _exit,
)

__all__ = ["EXIT_HOME_PORTAL", "ExitParams", "approach_portal", "doorway_route", "home_entry", "home_portal", "relight"]

