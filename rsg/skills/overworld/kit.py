"""``overworld.craft_kit`` and ``overworld.gather``: the goal-graph plan, executed and verified.

``craft_kit`` reads the inventory (a full inventory-screen read), asks the knowledge module's
goal graph (``rsg.knowledge.goal_graph.GoalGraph``, built from the run's recipe and acquisition
facts) for the plan that turns it into the Overworld exit gate's kit (bucket, flint and steel,
iron pickaxe, shield, stone axe, boat, bed, 64 cobblestone) or into explicit targets, and runs
the plan's craft and smelt steps whose inputs are held: the recipe book first, the manual grid
as the motor's fallback, a crafting table or furnace placed (and picked up again) when a step
needs one. Gather steps run only with ``gather=True`` (logs from trees in view, stone around
the feet, ores in view, gravel for flint, hay bales); what remains is reported, never assumed.
The exit-gate kit is complete only when the whole item part *and* the food budget
(``food_points_min`` of the gate, about 245 points, fact ``food.hour_budget_points``) are
verified from the inventory read; an unknown inventory or food count is never "complete".

``gather`` is the gathering half on its own: one raw material up to a count. Iron ore is only
mined at or below the top of its height range (fact ``ore.iron_y_range``: never on mountain
faces); ore seen only above it ends the gather with ``overworld.iron_above_range``.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import load_phase_table
from rsg.core.observation import ScreenType
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Vec3
from rsg.motor import run_primitive
from rsg.motor.geometry import feet_block
from rsg.motor.primitives import gui as mgui
from rsg.motor.primitives.blocks import CellState
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.common import read_inventory
from rsg.skills.survival.items import ItemKey

from .base import FieldRun, FieldSkill, field_spec
from .common import best_tool, break_block, collect, count_of, look_for_block, reach_cell
from .events import KitCrafted

OVERWORLD_PHASE = "overworld_kit"
CRAFTING_TABLE = "minecraft:crafting_table"
FURNACE = "minecraft:furnace"
IRON_ORE = "minecraft:iron_ore"
FOOD_KEY = "food_points"
"""Key of the food-budget shortfall in :func:`kit_missing` (points, rounded up)."""
FUEL_FACTS = {"coal": "fuel.coal_items_smelted", "wood": "fuel.wood_items_smelted"}
COAL_FUELS = ("minecraft:coal", "minecraft:charcoal")
WOOD_FUEL_SUFFIXES = ("_planks", "_log")


def _plain(counts: dict[ItemKey, int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for (item, variant), n in counts.items():
        if variant is None and n > 0:
            out[item] = out.get(item, 0) + n
    return out


def goal_graph(run: FieldRun) -> Any:
    """The knowledge module's goal graph over the run's facts (NotConfigured without recipes)."""
    from rsg.knowledge.goal_graph import GoalGraph

    return GoalGraph(run.ctx.facts)


def kit_plan(run: FieldRun, counts: dict[str, int], targets: dict[str, int] | None) -> Any:
    g = goal_graph(run)
    if targets:
        return g.plan(targets, counts)
    phase = load_phase_table().phase(OVERWORLD_PHASE)
    return g.plan_for_exit_gate(phase, counts)


def kit_missing(run: FieldRun, counts: dict[str, int] | None, targets: dict[str, int] | None) -> dict[str, int]:
    """What is still short: of the explicit targets, or of the Overworld exit gate's item part
    plus its food budget (``food_points`` -> the points missing, rounded up). An unknown
    inventory (``counts`` None) or an unknown food count is reported as missing, never as met."""
    from rsg.knowledge.goal_graph import exit_gate_check

    g = goal_graph(run)
    if counts is None:
        return dict(targets) if targets else {"inventory_unknown": 1}
    if targets:
        return {k: v - counts.get(k, 0) for k, v in targets.items() if counts.get(k, 0) < v}
    phase = load_phase_table().phase(OVERWORLD_PHASE)
    chk = exit_gate_check(phase, counts, graph=g)
    out = {gi.item: gi.min for gi in chk.missing}
    fmin = chk.food_points_min if chk.food_points_min is not None else run.ff.food_hour_points
    if chk.food_points is None:
        out[FOOD_KEY] = int(math.ceil(fmin))
    elif chk.food_points < fmin:
        out[FOOD_KEY] = int(math.ceil(fmin - chk.food_points))
    return out


# --- stations ----------------------------------------------------------------------------------------------------------


async def ensure_station(run: FieldRun, block: str, placed: list[tuple[BlockPos, str]]) -> BlockPos:
    """A crafting table or furnace within reach: one in view, else one placed from the inventory."""
    _, feet = await run.feet()
    for c in await look_for_block(run, [block], near=feet, radius=6.0, pitches=(30.0,)):
        try:
            await reach_cell(run, c, tries=3)
            return c
        except SkillFailure:
            continue
    have = await count_of(run, block)
    if not have:
        raise SkillFailure("overworld.no_station", f"no {block} in view or held", partial=bool(run.evidence))
    b = Builder(run, materials=(block,))
    s, feet = await run.feet()
    here = feet_block(feet)
    last = "no site"
    for dx, dz in ((0, 2), (2, 0), (0, -2), (-2, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)):
        cell = BlockPos(here.x + dx, here.y, here.z + dz)
        if await b.probe(cell) is not False or await b.probe(cell.offset(0, -1, 0)) is not True:
            continue
        try:
            await b.place(cell, item=block)
        except SkillFailure as f:
            last = f.reason
            continue
        placed.append((cell, block))
        return cell
    raise SkillFailure("overworld.no_station", f"could not place a {block} ({last})", partial=bool(run.evidence))


async def pick_up(run: FieldRun, cell: BlockPos, block: str) -> None:
    r = await break_block(run, cell, block)
    if r.ok:
        await collect(run, Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5), wanted=[block], radius=3.0)


# --- crafting and smelting ------------------------------------------------------------------------------------------------


async def craft(run: FieldRun, item: str, n: int, station: str | None, placed: list[tuple[BlockPos, str]]) -> int:
    """Craft at least ``n`` of ``item`` (opening a crafting table for 3x3 recipes). Returns the count made."""
    pos: BlockPos | None = None
    if station == "crafting_table":
        pos = await ensure_station(run, CRAFTING_TABLE, placed)
        r = await run.m.gui.open_block(pos, (ScreenType.CRAFTING_TABLE,))
        run.keep(r)
        if not r.ok:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    try:
        r = await run_primitive(mgui.craft(run.mc, item, n, station=pos))
        run.keep(r)
        if not r.ok:
            raise SkillFailure("overworld.craft_failed", f"{item}: {r.reason} {r.detail}", partial=bool(run.evidence))
        return int(r.data.get("after", 0)) - int(r.data.get("before", 0))
    finally:
        s = await run.snap()
        if s.screen_type not in (None, ScreenType.IN_GAME):
            await run.m.gui.close()


def _fuel_choice(run: FieldRun, counts: dict[str, int], runs: int, exclude: str) -> tuple[str, int] | None:
    for item in COAL_FUELS:
        per = run.ff.num(FUEL_FACTS["coal"])
        need = max(1, math.ceil(runs / per))
        if counts.get(item, 0) >= need and item != exclude:
            return item, need
    per = run.ff.num(FUEL_FACTS["wood"])
    need = max(1, math.ceil(runs / per))
    for item, n in sorted(counts.items(), key=lambda t: (not t[0].endswith("_planks"), t[0])):
        if item != exclude and item.endswith(WOOD_FUEL_SUFFIXES) and n >= need:
            return item, need
    return None


async def smelt(run: FieldRun, input_item: str, runs: int, counts: dict[str, int], placed: list[tuple[BlockPos, str]]) -> int:
    fuel = _fuel_choice(run, counts, runs, input_item)
    if fuel is None:
        raise SkillFailure("overworld.craft_failed", f"no fuel for {runs} {input_item}", partial=bool(run.evidence))
    pos = await ensure_station(run, FURNACE, placed)
    r = await run.m.gui.open_block(pos, (ScreenType.FURNACE,))
    run.keep(r)
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    try:
        r = await run.m.gui.smelt(input_item, runs, fuel[0], fuel[1])
        run.keep(r)
        if not r.ok and not r.partial:
            raise SkillFailure("overworld.craft_failed", f"smelting {input_item}: {r.reason} {r.detail}", partial=bool(run.evidence))
        return int(r.data.get("taken", 0))
    finally:
        await run.m.gui.close()


# --- gathering -------------------------------------------------------------------------------------------------------------


async def gather_item(run: FieldRun, item: str, n: int) -> int:
    """Gather ``n`` of ``item`` from the goal graph's primary gather rule (chop, mine, harvest).

    Returns the count gained (inventory-verified). Kill, loot, barter and fill rules are not
    gathered here (other skills own them)."""
    g = goal_graph(run)
    rule = g.primary_acquisition(item)
    if rule is None:
        raise SkillFailure("overworld.no_source", f"no gather rule for {item}", partial=bool(run.evidence))
    _, acq = rule
    if acq.method not in ("chop", "mine", "harvest"):
        raise SkillFailure("overworld.no_source", f"{item} is gathered by {acq.method} (not here)", partial=bool(run.evidence))
    source = acq.source
    if acq.tool_any_of:
        tool = await best_tool(run, source)
        if tool is None or tool not in acq.tool_any_of:
            held = None
            for t in acq.tool_any_of:
                if await count_of(run, t):
                    held = t
                    break
            if held is None:
                raise SkillFailure("overworld.no_tool", f"{source} needs one of {', '.join(acq.tool_any_of)}", partial=bool(run.evidence))
    start = await count_of(run, item) or 0
    got = 0
    for _ in range(run.ocfg.mine_max_blocks_per_call):
        if got >= n:
            break
        cells = await _sources_near(run, source)
        if source == IRON_ORE:
            # iron only at or below its height range (never mountain faces): ore seen above it is left
            high = [c for c in cells if c.y > run.ff.iron_y_max]
            cells = [c for c in cells if c.y <= run.ff.iron_y_max]
            if high and not cells:
                if got == 0:
                    raise SkillFailure("overworld.iron_above_range", f"iron ore seen only above y {run.ff.iron_y_max} (e.g. {high[0].x},{high[0].y},{high[0].z})", partial=bool(run.evidence))
                break
        if not cells:
            break
        cell = cells[0]
        try:
            await reach_cell(run, cell, tries=4)
        except SkillFailure as f:
            if f.reason in ("core.death", "motor.took_damage", "motor.fell", "motor.f3_unreadable"):
                raise
            run.note(f"{source} at {cell.x},{cell.y},{cell.z} unreachable")
            continue
        r = await break_block(run, cell, source)
        if not r.ok:
            if r.reason in ("motor.lava_exposed", "core.death", "motor.took_damage"):
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            continue
        await collect(run, Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5), wanted=[item], radius=3.0)
        now = await count_of(run, item) or 0
        got = now - start
    return got


async def _sources_near(run: FieldRun, source: str) -> list[BlockPos]:
    """Visible blocks of ``source`` (detections); for plain stone, the floor around the feet."""
    if source in ("minecraft:stone",):
        s, feet = await run.feet()
        here = feet_block(feet)
        out: list[BlockPos] = []
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1), (2, 0), (0, 2), (-2, 0), (0, -2)):
            for dy in (0, -1):
                c = BlockPos(here.x + dx, here.y + dy, here.z + dz)
                p = await run.m.blocks.probe(c)
                if p.state is CellState.SOLID and p.block_id == source:
                    out.append(c)
            if len(out) >= 2:
                break
        return out
    return await look_for_block(run, [source], pitches=(10.0, 40.0))


# --- the skills ---------------------------------------------------------------------------------------------------------------


class CraftKitParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    items: dict[str, int] | None = None
    """Explicit targets (item id -> count); default: the Overworld exit gate's kit."""
    gather: bool = False
    """Also gather the plan's raw materials that are in view (logs, stone, ores, gravel, hay)."""
    pick_up_stations: bool | None = None


async def _craft_kit(run: FieldRun, p: CraftKitParams) -> Outcome:
    await run.require_overworld()
    goal_graph(run)  # NotConfigured without recipe facts: UNAVAILABLE, nothing touched
    counts = _plain(await read_inventory(run))
    targets = dict(p.items) if p.items else None
    made: dict[str, int] = {}
    placed: list[tuple[BlockPos, str]] = []
    for _pass in range(3):
        plan = kit_plan(run, counts, targets)
        progressed = False
        for step in plan.steps[: run.ocfg.craft_max_steps]:
            if step.kind == "gather":
                if not p.gather:
                    continue
                try:
                    got = await gather_item(run, step.item, step.count)
                except SkillFailure as f:
                    if f.reason in ("core.death", "motor.took_damage", "motor.fell"):
                        raise
                    run.note(f"gather {step.item}: {f.reason}")
                    got = 0
                if got > 0:
                    made[step.item] = made.get(step.item, 0) + got
                    progressed = True
                continue
            short = {k: v for k, v in step.inputs.items() if counts.get(k, 0) < v}
            if step.kind == "smelt":
                ing = goal_graph(run).recipes[step.recipe_id.removeprefix("recipe.")].ingredients[0].any_of[0] if step.recipe_id else None
                if ing is None or counts.get(ing, 0) < step.runs:
                    continue
                try:
                    got = await smelt(run, ing, step.runs, counts, placed)
                except SkillFailure as f:
                    if f.reason in ("core.death", "motor.took_damage"):
                        raise
                    run.note(f"smelt {step.item}: {f.reason}")
                    continue
            else:
                if short:
                    continue
                try:
                    got = await craft(run, step.item, step.count, step.station, placed)
                except SkillFailure as f:
                    if f.reason in ("core.death", "motor.took_damage"):
                        raise
                    run.note(f"craft {step.item}: {f.reason}")
                    continue
            if got > 0:
                made[step.item] = made.get(step.item, 0) + got
                progressed = True
                counts = _plain(await read_inventory(run))
        if not progressed:
            break
    pick = run.ocfg.pick_up_stations if p.pick_up_stations is None else p.pick_up_stations
    if pick:
        for cell, block in placed:
            probe = await run.m.blocks.probe(cell)
            if probe.state is CellState.SOLID and probe.block_id == block:
                try:
                    await reach_cell(run, cell, tries=3)
                    await pick_up(run, cell, block)
                except SkillFailure as f:
                    if f.reason in ("core.death", "motor.took_damage", "motor.fell"):
                        raise
                    run.note(f"{block} left at {cell.x},{cell.y},{cell.z} ({f.reason})")
    counts = _plain(await read_inventory(run))
    missing = kit_missing(run, counts, targets)
    run.publish(KitCrafted(skill=run.name, made=made, missing=missing))
    run.data.update({"made": made, "missing": missing})
    if missing:
        raise SkillFailure("overworld.kit_incomplete", f"missing {missing}", partial=bool(made) and bool(run.evidence))
    return run.succeeded(f"kit complete (made {made})")


CRAFT_KIT = FieldSkill(
    field_spec("overworld.craft_kit", "Craft the kit from the goal-graph plan: recipe book first, manual grid fallback; stations placed and picked up", CraftKitParams, 2400, 9600, risk=RiskClass.SAFE, milestones=("ow.bucket", "ow.flint_and_steel", "ow.iron_pickaxe", "ow.shield", "ow.boat", "ow.bed", "ow.kit_complete")),
    _craft_kit,
)


class GatherParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item: str
    count: int = Field(1, ge=1, le=64)


async def _gather(run: FieldRun, p: GatherParams) -> Outcome:
    await run.require_overworld()
    got = await gather_item(run, p.item, p.count)
    run.data.update({"item": p.item, "gained": got})
    if got <= 0:
        raise SkillFailure("overworld.no_source", f"no {p.item} gathered", partial=bool(run.evidence))
    if got < p.count:
        raise SkillFailure("core.partial_progress", f"{got} of {p.count} {p.item}", partial=True)
    return run.succeeded(f"{got} {p.item}")


GATHER = FieldSkill(
    field_spec("overworld.gather", "Gather one raw material in view (logs, stone, ores, gravel, hay) up to a count", GatherParams, 1200, 4800, tags=("lava_adjacent",), risk=RiskClass.LOW),
    _gather,
)

__all__ = ["CRAFT_KIT", "CraftKitParams", "GATHER", "GatherParams", "craft", "ensure_station", "gather_item", "goal_graph", "kit_missing", "kit_plan", "smelt"]
