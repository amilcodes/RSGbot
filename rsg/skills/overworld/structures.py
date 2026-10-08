"""Structure loot: the shipwreck, the buried treasure at chunk-relative (9, 9), the ruined portal.

* ``overworld.loot_shipwreck``: the wreck's chests (treasure first: iron and gold; the map chest
  for the treasure map; supply for food), reached by walking through the hull's planks; under
  water the HUD air supply is watched and the skill backs out before it runs low.
* ``overworld.buried_treasure``: the held treasure map's marker (or a recorded treasure) gives
  the area to a couple of blocks (fact ``map.treasure_blocks_per_pixel``); the cell itself is
  the fixed chunk offset (fact ``buried_treasure.chunk_offset``: (9, 9)) of the chunk read off
  the F3 ``Chunk:`` line (fact ``f3.chunk_line_in_chunk_position``). It is dug from the side,
  widening into a step rather than ever digging under the feet (``gate.dig.never_straight_down``).
* ``overworld.ruined_portal_look``: one look, its chest (a lighter 73% of the time, a gold armour
  piece 61%: fact ``loot.ruined_portal``), the obsidian in the frame counted and recorded.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict

from rsg.core.ledger import CoordKind
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, ChunkPos, Dimension, Vec3, chunk_coord
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import estimate_position, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor import run_primitive
from rsg.motor.reflexes.skills import breath_avoidance
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure

from .base import FieldRun, FieldSkill, field_spec
from .common import approach, break_block, can_target, count_of, look_for_block, loot_chest, search_blocks, walk_through
from .events import StructureLooted
from .signals import nearest_record
from .village import find_structure

CHEST = "minecraft:chest"
MAP = "minecraft:filled_map"
MAP_VARIANT = "buried_treasure"
MARKER = "map.treasure_marker"
DETECTIONS = ObsChannel.DETECTIONS


def _triple(b: BlockPos) -> tuple[int, int, int]:
    return (b.x, b.y, b.z)


def _merge(into: dict[str, int], got: dict[tuple[str, str | None], int]) -> None:
    for (item, _), n in got.items():
        into[item] = into.get(item, 0) + n


# --- shipwreck -------------------------------------------------------------------------------------------------------------


async def surface(run: FieldRun) -> None:
    """Swim up for air (the motor's breath reflex), best effort."""
    r = await run_primitive(breath_avoidance(run.mc))
    run.keep(r)


async def leave_pit(run: FieldRun) -> None:
    """Climb out after looting below the surroundings (a hull, a dug hole): pillar up toward the
    highest open neighbour level, best effort (the survival module's climb)."""
    from rsg.skills.survival.common import climb_toward

    s, feet = await run.feet()
    here = feet_block(feet)
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        for up in (2, 3):
            c = here.offset(dx, up, dz)
            pr = await run.m.blocks.probe(c.offset(0, -1, 0))
            if pr.state is CellState.SOLID:
                above = await run.m.blocks.probe(c)
                if above.state is CellState.EMPTY:
                    item = None
                    for it in run.cfg.building_blocks:
                        if await count_of(run, it):
                            item = it
                            break
                    if await climb_toward(run, Vec3(c.x + 0.5, float(c.y), c.z + 0.5), item):
                        return
    run.note("stayed where the loot was (no climb needed or possible)")


class LootShipwreckParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    want_map: bool = True


async def air_ok(run: FieldRun) -> bool:
    """The HUD air supply is above half (unknown air counts as not ok under water)."""
    s = await run.snap(HUD)
    hud = s.hud
    if hud is None:
        return False
    if not hud.underwater:
        return True
    if hud.air is None:
        return False
    return hud.air > run.mc.facts.num("player.max_air_bubbles") / 2


async def _loot_shipwreck(run: FieldRun, p: LootShipwreckParams) -> Outcome:
    await run.require_overworld()
    center = await find_structure(run, "shipwreck", "structure.shipwreck")
    await approach(run, center, tol=6.0)
    taken: dict[str, int] = {}
    chests = 0
    looked: set[BlockPos] = set()
    spots = [None] + [Vec3(center.x + 8.0 * math.cos(a), center.y, center.z + 8.0 * math.sin(a)) for a in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2)]
    for spot in spots + ["inside"]:
        if spot == "inside":
            if chests:
                break
            # chests sit inside the hull: walk to the wreck's middle, breaking through the planks
            try:
                await walk_through(run, Vec3(center.x, center.y, center.z), tol=1.0, max_breaks=8)
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                run.note(f"into the hull: {f.reason}")
        elif spot is not None:
            try:
                await approach(run, spot, tol=2.0)
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                continue
        for cell in await look_for_block(run, [CHEST], near=center, radius=14.0, pitches=(20.0, 45.0, 0.0)):
            if cell in looked:
                continue
            looked.add(cell)
            if not await air_ok(run):
                await surface(run)
                raise SkillFailure("overworld.breath_low", "air supply low under water (surfaced)", partial=bool(run.evidence))
            try:
                got = await loot_chest(run, cell, run.ocfg.wanted_loot)
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                run.note(f"chest {cell.x},{cell.y},{cell.z}: {f.reason}")
                continue
            chests += 1
            _merge(taken, got)
        if chests >= 3:
            break
    if taken:
        await leave_pit(run)
    s = await run.snap(F3)
    # the wreck's position is an estimate (record or detection), not an F3 read: CALCULATED
    run.ctx.coords.propose(CoordKind.SHIPWRECK, Dimension.OVERWORLD, center, confidence=0.8, provenance=Provenance.CALCULATED, stamp=s.stamp, proposer=run.name, attrs={"looted": True, "chests": chests})
    run.publish(StructureLooted(skill=run.name, structure="shipwreck", chests=chests, taken=taken))
    run.data.update({"chests": chests, "taken": taken, "map": taken.get(MAP, 0) > 0})
    if not taken:
        raise SkillFailure("overworld.no_container", f"{chests} chests opened, nothing taken", partial=bool(run.evidence))
    return run.succeeded(f"{chests} wreck chests; took {taken}")


LOOT_SHIPWRECK = FieldSkill(
    field_spec("overworld.loot_shipwreck", "Shipwreck: the treasure chest (iron), the map chest (treasure map), the supply chest; air watched", LootShipwreckParams, 3600, 9600, tags=("open_chest",), risk=RiskClass.MEDIUM),
    _loot_shipwreck,
)


# --- buried treasure ------------------------------------------------------------------------------------------------------


def treasure_cells(estimate: Vec3, offset: tuple[int, int], radius: float) -> list[tuple[int, int]]:
    """Columns at the fixed chunk offset of the chunks around ``estimate``, nearest first, within
    ``radius`` (the map's resolution) plus half a chunk."""
    cx, cz = chunk_coord(estimate.x), chunk_coord(estimate.z)
    out: list[tuple[float, tuple[int, int]]] = []
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            x, z = ChunkPos(cx + dx, cz + dz).relative_block(*offset)
            d = math.hypot(x + 0.5 - estimate.x, z + 0.5 - estimate.z)
            if d <= radius + 8.0:
                out.append((d, (x, z)))
    out.sort()
    return [c for _, c in out]


async def read_marker(run: FieldRun) -> Vec3 | None:
    """Hold the treasure map and read its X: the estimated world position (None when the
    detections were read and show no marker; ``overworld.perception_unknown`` when the detection
    channel is unreadable: an unavailable map reader is never "no marker")."""
    sel = await run.m.items.select(MAP, variant=MAP_VARIANT)
    run.keep(sel)
    if not sel.ok:
        sel = await run.m.items.select(MAP)
        run.keep(sel)
        if not sel.ok:
            return None
    s = await run.snap(F3, DETECTIONS)
    if s.detections is None:
        raise SkillFailure("overworld.perception_unknown", "the detection channel (map marker) is unreadable")
    marks = s.detections_of(MARKER)
    if not marks or s.position is None:
        return None
    d = marks[0]
    if d.world_yaw is None or d.distance_est is None:
        p = estimate_position(run.mc, s, d)
        return p
    y = math.radians(d.world_yaw)
    feet = s.position
    return Vec3(feet.x - math.sin(y) * d.distance_est, feet.y, feet.z + math.cos(y) * d.distance_est)


async def find_treasure_area(run: FieldRun) -> tuple[Vec3, str]:
    """(estimate, source): walk along the map's marker until the X is close, else the record."""
    has_map = (await count_of(run, MAP, MAP_VARIANT)) or (await count_of(run, MAP))
    if has_map:
        cfg = run.ocfg
        for _ in range(cfg.treasure_max_legs):
            est = await read_marker(run)
            if est is None:
                raise SkillFailure("overworld.marker_unseen", "the held map shows no treasure marker", partial=bool(run.evidence))
            s, feet = await run.feet()
            d = feet.horizontal_distance(est)
            if d <= cfg.treasure_map_switch_blocks:
                run.add_evidence([s.detection_evidence(f"treasure marker {d:.0f} blocks away")])
                return est, "map"
            step = min(d - cfg.treasure_map_switch_blocks / 2.0, cfg.treasure_walk_leg_blocks)
            goal = Vec3(feet.x + (est.x - feet.x) * step / d, feet.y, feet.z + (est.z - feet.z) * step / d)
            await approach(run, goal, tol=1.5)
        raise SkillFailure("overworld.unreachable", "the treasure marker stayed far after the walk legs", partial=bool(run.evidence))
    _, feet = await run.feet()
    rec = nearest_record(run.view, "buried_treasure", feet)
    if rec is None:
        raise SkillFailure("overworld.no_map", "no treasure map held and no buried treasure recorded")
    return rec.pos, "record"


async def chunk_column(run: FieldRun, estimate: Vec3) -> list[tuple[int, int]]:
    """Candidate treasure columns, checked against the F3 Chunk line (in-chunk position)."""
    if not run.ff.chunk_line_in_chunk:
        raise SkillFailure("overworld.chunk_unknown", "this version's F3 Chunk line does not show the in-chunk position")
    s, feet = await run.feet()
    f3 = s.f3
    if f3 is None or f3.chunk_relative is None:
        raise SkillFailure("overworld.chunk_unknown", "F3 Chunk line unreadable")
    rx, _, rz = f3.chunk_relative
    b = feet_block(feet)
    if (b.x & 15, b.z & 15) != (rx, rz):
        raise SkillFailure("overworld.chunk_unknown", f"F3 Chunk line {rx},{rz} disagrees with the XYZ line {b.x & 15},{b.z & 15}")
    run.add_evidence([s.f3_evidence(f"F3 Chunk line: in-chunk {rx},{rz}")])
    return treasure_cells(estimate, run.ff.treasure_offset, run.ff.treasure_map_blocks_per_pixel * 2.0)


async def dig_for_chest(run: FieldRun, tx: int, tz: int, surface_y: int) -> BlockPos | None:
    """Dig the treasure column from the side (never under the feet); the chest cell when found.

    From a stand beside the column the column is dug while each next cell shows; then the stand
    column itself is dug two levels from a second stand further out (a step down beside the
    column), which shows the column two levels deeper."""
    max_depth = run.ocfg.treasure_max_depth_blocks
    s, feet = await run.feet()
    dirs = sorted(((1, 0), (-1, 0), (0, 1), (0, -1)), key=lambda d: math.hypot(tx + 0.5 + d[0] - feet.x, tz + 0.5 + d[1] - feet.z))
    for dx, dz in dirs:
        s1 = BlockPos(tx + dx, surface_y + 1, tz + dz)
        s2 = BlockPos(tx + 2 * dx, surface_y + 1, tz + 2 * dz)
        try:
            await walk_through(run, Vec3(s1.x + 0.5, float(s1.y), s1.z + 0.5), tol=0.3)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            continue
        found = await _dig_column(run, tx, tz, surface_y, surface_y - max_depth)
        if isinstance(found, BlockPos):
            return found
        reached = found
        # widen: from the outer stand, dig the inner stand column down beside the treasure column
        try:
            await walk_through(run, Vec3(s2.x + 0.5, float(s2.y), s2.z + 0.5), tol=0.3)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            continue
        for y in range(surface_y, max(surface_y - 2, surface_y - max_depth) - 1, -1):
            c = BlockPos(s1.x, y, s1.z)
            p = await run.m.blocks.probe(c)
            if p.state is CellState.SOLID:
                if p.block_id == CHEST:
                    return c
                r = await break_block(run, c, p.block_id)
                if not r.ok:
                    break
        found = await _dig_column(run, tx, tz, reached, surface_y - max_depth)
        if isinstance(found, BlockPos):
            return found
    return None


async def _dig_column(run: FieldRun, tx: int, tz: int, from_y: int, floor_y: int) -> BlockPos | int:
    """Dig (tx, y, tz) downward from ``from_y`` while each cell can be targeted; the chest cell,
    or the lowest level reached."""
    y = from_y
    while y >= floor_y:
        c = BlockPos(tx, y, tz)
        p = await run.m.blocks.probe(c)
        if p.state is CellState.SOLID:
            if p.block_id == CHEST:
                return c
            r = await break_block(run, c, p.block_id)
            if not r.ok:
                return y
        elif p.state in (CellState.OCCLUDED, CellState.UNKNOWN):
            return y
        elif p.state is CellState.FLUID and p.block_id and "lava" in p.block_id:
            raise SkillFailure("motor.lava_exposed", f"lava in the treasure column at {c}", partial=bool(run.evidence))
        y -= 1
    return y


class BuriedTreasureParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


async def _buried_treasure(run: FieldRun, p: BuriedTreasureParams) -> Outcome:
    await run.require_overworld()
    est, source = await find_treasure_area(run)
    cols = await chunk_column(run, est)
    taken: dict[str, int] = {}
    chest: BlockPos | None = None
    for tx, tz in cols[:4]:
        await approach(run, Vec3(tx + 0.5, est.y, tz + 2.5), tol=1.0)
        s, feet = await run.feet()
        surface = feet_block(feet).y - 1
        chest = await dig_for_chest(run, tx, tz, surface)
        if chest is not None:
            break
    if chest is None:
        raise SkillFailure("overworld.treasure_not_found", f"no chest in the treasure columns near {est.x:.0f},{est.z:.0f} ({source})", partial=bool(run.evidence))
    if not await can_target(run, chest):
        raise SkillFailure("overworld.unreachable", f"the treasure chest at {_triple(chest)} cannot be targeted", partial=bool(run.evidence))
    got = await loot_chest(run, chest, run.ocfg.wanted_loot)
    _merge(taken, got)
    s = await run.snap(F3)
    run.ctx.coords.propose(CoordKind.BURIED_TREASURE, Dimension.OVERWORLD, Vec3(chest.x + 0.5, float(chest.y), chest.z + 0.5), confidence=0.95, provenance=s.reading(F3).provenance, stamp=s.stamp, proposer=run.name, attrs={"looted": True, "chunk_offset": list(run.ff.treasure_offset)})
    run.publish(StructureLooted(skill=run.name, structure="buried_treasure", chests=1, taken=taken))
    run.data.update({"chest": _triple(chest), "taken": taken, "source": source})
    if not taken:
        raise SkillFailure("overworld.chest_empty", "the treasure chest held nothing wanted", partial=bool(run.evidence))
    return run.succeeded(f"treasure at {_triple(chest)}: {taken}")


BURIED_TREASURE = FieldSkill(
    field_spec("overworld.buried_treasure", "Buried treasure: follow the map's X, read chunk-relative (9, 9) on the F3 Chunk line, dig from the side", BuriedTreasureParams, 2400, 7200, tags=("open_chest",), risk=RiskClass.LOW),
    _buried_treasure,
)


# --- ruined portal ---------------------------------------------------------------------------------------------------------


class RuinedPortalParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


async def _ruined_portal(run: FieldRun, p: RuinedPortalParams) -> Outcome:
    await run.require_overworld()
    center = await find_structure(run, "ruined_portal", "structure.ruined_portal")
    await approach(run, center, tol=4.0)
    obsidian = await look_for_block(run, ["minecraft:obsidian"], near=center, radius=8.0, pitches=(0.0, 20.0))
    crying = await look_for_block(run, ["minecraft:crying_obsidian"], near=center, radius=8.0, pitches=(0.0, 20.0))
    chests = await search_blocks(run, [CHEST], center, radii=(0.0, 5.0), radius=10.0, pitches=(20.0, 40.0))
    taken: dict[str, int] = {}
    opened = 0
    for cell in chests[:2]:
        try:
            got = await loot_chest(run, cell, run.ocfg.wanted_loot)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            run.note(f"chest {cell.x},{cell.y},{cell.z}: {f.reason}")
            continue
        opened += 1
        _merge(taken, got)
    s = await run.snap(F3)
    run.ctx.coords.propose(
        CoordKind.RUINED_PORTAL,
        Dimension.OVERWORLD,
        center,
        confidence=0.8,
        provenance=Provenance.CALCULATED,  # an estimated position (record or detection), not an F3 read
        stamp=s.stamp,
        proposer=run.name,
        attrs={"looted": bool(opened), "obsidian_seen": len(obsidian), "crying_obsidian_seen": len(crying), "obsidian_cells": [list(_triple(c)) for c in obsidian]},
    )
    run.publish(StructureLooted(skill=run.name, structure="ruined_portal", chests=opened, taken=taken))
    lighter = taken.get("minecraft:flint_and_steel", 0) + taken.get("minecraft:fire_charge", 0)
    run.data.update({"obsidian_seen": len(obsidian), "crying_obsidian_seen": len(crying), "chests": opened, "taken": taken, "lighter": lighter > 0})
    if not opened:
        raise SkillFailure("overworld.no_container", f"no chest opened ({len(chests)} seen); {len(obsidian)} obsidian in view", partial=bool(run.evidence))
    return run.succeeded(f"ruined portal: {len(obsidian)} obsidian seen, chest took {taken}")


RUINED_PORTAL_LOOK = FieldSkill(
    field_spec("overworld.ruined_portal_look", "One look at a ruined portal: its chest (lighter, gold) and the obsidian it offers", RuinedPortalParams, 1800, 4800, tags=("open_chest",), risk=RiskClass.LOW),
    _ruined_portal,
)

__all__ = ["BURIED_TREASURE", "LOOT_SHIPWRECK", "RUINED_PORTAL_LOOK", "air_ok", "dig_for_chest", "read_marker", "treasure_cells"]
