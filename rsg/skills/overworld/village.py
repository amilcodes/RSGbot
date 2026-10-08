"""``overworld.loot_village``: tools first, then the blacksmith chest, beds and hay.

Beds of every colour count (fact ``tag.items.beds``). When several chests are found, those
next to a blacksmith marker (a grindstone) are opened first: that is the iron chest.

The golem is not touched here: ``overworld.golem_pillar`` builds the pillar of the gated safe
height first and ``overworld.kill_golem`` (tagged ``attack_golem``, offered by
``gate.golem.pillar_first`` only while standing on that pillar) fights it. A village alone gives
7+ iron only about a third of the time (fact ``loot.iron_7plus``), so the skill reports the iron
it took and whether a golem was seen, and the arbiter decides on the golem.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor.context import F3
from rsg.motor.primitives.blocks import CellState
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure

from .base import FieldRun, FieldSkill, field_spec
from .common import approach, break_block, collect, count_of, held_any, look_for_block, loot_chest, reach_cell, search_blocks, sweep, sweep_checked
from .events import StructureLooted
from .kit import craft
from .signals import nearest_record

CHEST = "minecraft:chest"
HAY = "minecraft:hay_block"
GOLEM = "entity.minecraft.iron_golem"


class LootVillageParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    chests: int | None = Field(None, ge=0, le=12)
    beds: int | None = Field(None, ge=0, le=9)
    hay: int | None = Field(None, ge=0, le=20)
    tools_first: bool = True


async def find_structure(run: FieldRun, kind: str, cls: str) -> Vec3:
    """The structure's position: the nearest record not looted yet, else a ``structure.<kind>``
    detection (``overworld.perception_unknown`` when the detection channel is unreadable in
    every capture: an unavailable detector is never "no structure")."""
    _, feet = await run.feet()
    rec = nearest_record(run.view, kind, feet)
    if rec is not None:
        return rec.pos
    seen = await sweep(run, pitches=(0.0,), step_deg=45.0, prefixes=(cls,))
    pts = [s.pos for s in seen if s.pos is not None]
    if not pts:
        raise SkillFailure("overworld.no_structure", f"no {kind} recorded or in view")
    return min(pts, key=lambda q: q.horizontal_distance(feet))


async def tools_first(run: FieldRun) -> list[str]:
    """Craft an axe (the golem weapon and wood tool) and a pickaxe when none is held and the
    materials are; best effort (missing materials are only noted)."""
    made: list[str] = []
    for kind, options in (("axe", ("minecraft:stone_axe", "minecraft:wooden_axe")), ("pickaxe", ("minecraft:stone_pickaxe", "minecraft:wooden_pickaxe"))):
        if await held_any(run, run.ocfg.tools_by_kind[kind]):
            continue
        for item in options:
            try:
                if await craft(run, item, 1, "crafting_table", []) > 0:
                    made.append(item)
                    break
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                run.note(f"{item} not crafted ({f.reason})")
    return made


async def _loot_village(run: FieldRun, p: LootVillageParams) -> Outcome:
    await run.require_overworld()
    cfg = run.ocfg
    center = await find_structure(run, "village", "structure.village")
    await approach(run, center, tol=cfg.approach_tolerance_blocks)
    made = await tools_first(run) if p.tools_first else []
    iron_before = await count_of(run, "minecraft:iron_ingot") or 0
    taken: dict[str, int] = {}
    chests = 0
    max_chests = cfg.max_chests_per_structure if p.chests is None else p.chests
    looked: set[BlockPos] = set()
    cells = await search_blocks(run, [CHEST], center, radius=cfg.chest_search_radius_blocks, enough=max(1, max_chests)) if max_chests else []
    if len(cells) > 1 and cfg.blacksmith_markers:
        cells = await blacksmith_first(run, cells, center)
    for cell in cells:
        if cell in looked or chests >= max_chests:
            continue
        looked.add(cell)
        try:
            got = await loot_chest(run, cell, cfg.wanted_loot)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            run.note(f"chest {cell.x},{cell.y},{cell.z}: {f.reason}")
            continue
        chests += 1
        for (item, _), n in got.items():
            taken[item] = taken.get(item, 0) + n
    beds = await _take_blocks(run, center, run.ff.bed_ids, cfg.max_beds if p.beds is None else p.beds, taken)
    hay = await _take_blocks(run, center, (HAY,), cfg.max_hay_bales if p.hay is None else p.hay, taken)
    look = await sweep_checked(run, pitches=(0.0, 20.0), step_deg=60.0, prefixes=(GOLEM,))
    golem_seen: bool | None = None if look.blind else bool(look.seen)
    iron_after = await count_of(run, "minecraft:iron_ingot") or 0
    s = await run.snap(F3)
    # the village position is an estimate (record or detection), not an F3 read: CALCULATED
    run.ctx.coords.propose(CoordKind.VILLAGE, Dimension.OVERWORLD, center, confidence=0.8, provenance=Provenance.CALCULATED, stamp=s.stamp, proposer=run.name, attrs={"looted": True, "chests": chests, "iron_taken": iron_after - iron_before, "golem_seen": golem_seen})
    run.publish(StructureLooted(skill=run.name, structure="village", chests=chests, taken=taken))
    run.data.update({"chests": chests, "taken": taken, "beds": beds, "hay": hay, "iron": iron_after, "golem_seen": golem_seen, "tools_made": made})
    if not taken:
        raise SkillFailure("overworld.no_container", f"no chest, bed or hay taken ({chests} chests opened)", partial=bool(run.evidence))
    return run.succeeded(f"{chests} chests, {beds} beds, {hay} hay; iron {iron_before} -> {iron_after}")


async def blacksmith_first(run: FieldRun, chests: list[BlockPos], center: Vec3) -> list[BlockPos]:
    """``chests`` with those next to a blacksmith marker (a grindstone) first; the order is kept
    otherwise (nothing changes when no marker is in view)."""
    try:
        markers = await look_for_block(run, run.ocfg.blacksmith_markers, near=center, radius=run.ocfg.chest_search_radius_blocks)
    except SkillFailure as f:
        if f.reason in DEADLY_OR_BLIND:
            raise
        run.note(f"no blacksmith look ({f.reason})")
        return chests
    if not markers:
        return chests
    r = run.ocfg.blacksmith_marker_blocks

    def near_marker(c: BlockPos) -> bool:
        return any(abs(c.x - m.x) + abs(c.z - m.z) <= r and abs(c.y - m.y) <= 2 for m in markers)

    return sorted(chests, key=lambda c: 0 if near_marker(c) else 1)


async def _take_blocks(run: FieldRun, center: Vec3, ids: tuple[str, ...], limit: int, taken: dict[str, int]) -> int:
    """Break up to ``limit`` visible blocks of ``ids`` and pick up their drops."""
    n = 0
    broken: list[BlockPos] = []
    if limit <= 0:
        return 0
    for cell in await search_blocks(run, ids, center, radius=run.ocfg.chest_search_radius_blocks, enough=limit):
        if n >= limit:
            break
        if any(abs(cell.x - c.x) + abs(cell.y - c.y) + abs(cell.z - c.z) == 1 for c in broken) and (await run.m.blocks.probe(cell)).state is CellState.EMPTY:
            continue  # the other half of a bed already taken
        try:
            await reach_cell(run, cell, tries=4)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            run.note(f"{ids[0]} at {cell.x},{cell.y},{cell.z}: {f.reason} ({f.detail})")
            continue
        p = await run.m.blocks.probe(cell)
        bid = p.block_id
        before = await count_of(run, bid) if bid else None
        if bid not in ids:
            run.note(f"{cell.x},{cell.y},{cell.z} reads {bid}, not {ids[0]}")
            continue
        r = await break_block(run, cell, bid)
        broken.append(cell)
        if not r.ok:
            run.note(f"{bid} at {cell.x},{cell.y},{cell.z} not broken ({r.reason})")
            continue
        if bid:
            await collect(run, Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5), wanted=[bid], radius=3.0)
            after = await count_of(run, bid)
            if before is not None and after is not None and after > before:
                taken[bid] = taken.get(bid, 0) + (after - before)
                n += 1
            else:
                run.note(f"{bid} broken at {cell.x},{cell.y},{cell.z} but no drop picked up ({before} -> {after})")
    return n


LOOT_VILLAGE = FieldSkill(
    field_spec("overworld.loot_village", "Village: tools first, then the blacksmith chest, beds and hay bales (the golem is a separate, gated skill)", LootVillageParams, 3600, 9600, tags=("open_chest",), risk=RiskClass.LOW, milestones=("ow.bed",)),
    _loot_village,
)

__all__ = ["LOOT_VILLAGE", "LootVillageParams", "blacksmith_first", "find_structure", "tools_first"]
