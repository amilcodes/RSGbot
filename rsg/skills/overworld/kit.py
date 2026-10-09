"""``overworld.craft_kit`` and ``overworld.gather``: the goal-graph plan, executed and verified.

``craft_kit`` reads the inventory (a full inventory-screen read), asks the knowledge module's
goal graph (``rsg.knowledge.goal_graph.GoalGraph``, built from the run's recipe and acquisition
facts) for the plan that turns it into the Overworld exit gate's kit (bucket, flint and steel,
iron pickaxe, shield, stone axe, boat, bed, 64 cobblestone) or into explicit targets, and runs
the plan's craft and smelt steps whose inputs are held: the recipe book first, the manual grid
as the motor's fallback, a crafting table or furnace placed (and picked up again) when a step
needs one. Gather steps run with ``gather=True``, the default (logs from trees in view, stone around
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
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import load_phase_table
from rsg.core.observation import ScreenType
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Facing, Vec3
from rsg.motor import run_primitive
from rsg.motor.geometry import feet_block
from rsg.motor.primitives import gui as mgui
from rsg.motor.primitives.blocks import CellState
from rsg.skills.survival.base import DEADLY, DEADLY_OR_BLIND, SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.common import read_inventory
from rsg.skills.survival.items import ItemKey

from .base import FieldRun, FieldSkill, field_spec
from .common import approach, best_tool, break_block, can_target, count_of, look_for_block, reach_cell, reach_trunk
from .events import KitCrafted
from .wear import STAIRCASE_STEP_COST, wear_stop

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


class OverworldMemory:
    """Run-scoped memory of the overworld skills (the runner puts one in the skill context extras
    as ``overworld_memory``): stations placed by earlier ``craft_kit`` calls, so a later call walks
    back to its crafting table instead of crafting a second one (live S1 2026-10-06: a re-chosen
    call gathered another log for a new table). Positions are only hints: a station is probed
    before it is used."""

    def __init__(self) -> None:
        self.stations: list[tuple[BlockPos, str]] = []


OVERWORLD_MEMORY_KEY = "overworld_memory"


def station_memory(run: FieldRun) -> list[tuple[BlockPos, str]]:
    mem = run.ctx.extras.get(OVERWORLD_MEMORY_KEY)
    return mem.stations if isinstance(mem, OverworldMemory) else []


STATION_SITES: tuple[tuple[int, int, int], ...] = (
    (0, 0, 2), (2, 0, 0), (0, 0, -2), (-2, 0, 0), (1, 0, 1), (-1, 0, 1), (1, 0, -1), (-1, 0, -1),
    (1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1),
    (1, 1, 0), (-1, 1, 0), (0, 1, 1), (0, 1, -1), (1, -1, 0), (-1, -1, 0), (0, -1, 1), (0, -1, -1),
)
"""Station placement sites relative to the feet: two out on the level first (room to stand), then
adjacent cells, then one up or down (a staircase's previous step or next floor: live 2026-10-06
the stone tools were never crafted because every level site in a 1-wide staircase is rock)."""


async def ensure_station(run: FieldRun, block: str, placed: list[tuple[BlockPos, str]]) -> BlockPos:
    """A crafting table or furnace within reach: one this call placed (walked back to), one in
    view, else one placed from the inventory. While one is held, a remembered station is used only
    when it can be targeted from here: placing the held one (~2 s) beats a walk back (live S1
    2026-10-07: from a staircase pit craft_kit spent its whole 60 s step on walk_to motor.blocked
    x10 towards the table at the surface, a table in the inventory)."""
    held_early = await count_of(run, block)
    for cell, b in reversed(placed):
        if b != block:
            continue
        probe = await run.m.blocks.probe(cell)
        if probe.state is CellState.SOLID and probe.block_id != block:
            continue
        if held_early:
            if await can_target(run, cell):
                probe = await run.m.blocks.probe(cell)
                if probe.state is CellState.SOLID and probe.block_id == block:
                    return cell
            run.note(f"{block} held: not walking back to the one at {cell.x},{cell.y},{cell.z}")
            continue
        try:
            await reach_cell(run, cell, tries=4)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            run.note(f"placed {block} at {cell.x},{cell.y},{cell.z} out of reach ({f.reason})")
            continue
        probe = await run.m.blocks.probe(cell)
        if probe.state is CellState.SOLID and probe.block_id == block:
            return cell
    have = await count_of(run, block)
    _, feet = await run.feet()
    if not have:
        for c in await look_for_block(run, [block], near=feet, radius=6.0, pitches=(30.0,)):
            try:
                await reach_cell(run, c, tries=3)
                return c
            except SkillFailure:
                continue
        raise SkillFailure("overworld.no_station", f"no {block} in view or held", partial=bool(run.evidence))
    b = Builder(run, materials=(block,))
    s, feet = await run.feet()
    here = feet_block(feet)
    last = "no site"
    body = {here, here.offset(0, 1, 0)}
    for dx, dy, dz in STATION_SITES:
        cell = BlockPos(here.x + dx, here.y + dy, here.z + dz)
        if cell in body:
            continue
        if await b.probe(cell) is not False or await b.probe(cell.offset(0, -1, 0)) is not True:
            continue
        if dy > 0 and await b.probe(cell.offset(0, 1, 0)) is not False:
            continue  # keep a site one up usable (and reachable) only with air above it
        try:
            await b.place(cell, item=block)
        except SkillFailure as f:
            last = f.reason
            continue
        placed.append((cell, block))
        return cell
    raise SkillFailure("overworld.no_station", f"could not place a {block} ({last})", partial=bool(run.evidence))


def station_near(cell: BlockPos, feet: Vec3, walk_b: float, walk_dy: int) -> bool:
    """A remembered station is a short walk back from ``feet``: within ``walk_b`` blocks horizontally and ``walk_dy``
    blocks up or down (``OverworldConfig.station_walk_back_b`` / ``station_walk_back_dy``)."""
    here = feet_block(feet)
    return abs(cell.y - here.y) <= walk_dy and math.hypot(cell.x + 0.5 - feet.x, cell.z + 0.5 - feet.z) <= walk_b


def near_stations(run: FieldRun, feet: Vec3) -> Callable[[BlockPos], bool]:
    """:func:`station_near` with the run's overworld config, for :func:`plan_counts`."""
    walk_b, walk_dy = run.ocfg.station_walk_back_b, run.ocfg.station_walk_back_dy
    return lambda cell: station_near(cell, feet, walk_b, walk_dy)


def plan_counts(counts: dict[str, int], placed: list[tuple[BlockPos, str]], near: Callable[[BlockPos], bool] | None = None) -> dict[str, int]:
    """Inventory counts for planning: a station this call placed (and can walk back to) counts as
    held, so the plan does not craft a second one (sim 2026-10-06: a second crafting table).

    ``near``: when given, only the stations it accepts count (a short walk back, :func:`near_stations`); a table left
    at the surface above a staircase pit is not one (review 2026-10-08 [early-fixes])."""
    out = dict(counts)
    for cell, block in placed:
        if near is None or near(cell):
            out[block] = max(out.get(block, 0), 1)
    return out


async def kit_plan_near(run: FieldRun, counts: dict[str, int], placed: list[tuple[BlockPos, str]], targets: dict[str, int] | None) -> Any:
    """The kit plan, with a remembered station counted as held only when it is a short walk back, or when a new one
    would cost more gathering than the plan that walks back to it (a new table from held logs or planks costs no
    gathering; one from a log still to gather does, so the walk back stays: live S1 2026-10-06).

    Review 2026-10-08 [early-fixes]: FIX-1's budget reserve leaves the table at the surface; from a staircase pit 12
    blocks down the next craft counted it as held, planned no table, walked 52 s towards it and failed
    ``overworld.no_station`` with 2 logs and 3 planks held."""
    plan_all = kit_plan(run, plan_counts(counts, placed), targets)
    if not placed:
        return plan_all
    _, feet = await run.feet()
    near = near_stations(run, feet)
    far = [(c, b) for c, b in placed if not near(c) and counts.get(b, 0) < 1]
    if not far:
        return plan_all
    plan_near = kit_plan(run, plan_counts(counts, placed, near), targets)
    if plan_near.unresolved or any(n > plan_all.raw_materials.get(k, 0) for k, n in plan_near.raw_materials.items()):
        return plan_all
    for c, b in far:
        why = f"{b} at {c.x},{c.y},{c.z} is far: a new one from what is held"
        if why not in run.notes:  # re-planned every pass
            run.note(why)
    return plan_near


async def carry_stations(run: FieldRun, placed: list[tuple[BlockPos, str]]) -> None:
    """Pick up the stations this run placed that are still within reach, verified by the held
    count rising (``collect_drop``); a station out of reach stays remembered."""
    for cell, block in list(placed):
        try:
            if not await can_target(run, cell):
                continue
            before = await count_of(run, block) or 0
            r = await break_block(run, cell, block)
            if not r.ok:
                continue
            if await collect_drop(run, cell, [block], before):
                placed.remove((cell, block))
                run.trace(f"carried the {block} from {cell.x},{cell.y},{cell.z}")
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise


async def pick_up(run: FieldRun, cell: BlockPos, block: str) -> bool:
    """Break a placed station and pick it up, verified by the held count rising (:func:`collect_drop`, as
    :func:`carry_stations` does). True when the block was broken (it no longer stands there, picked up or not).

    It used the survival item sweep (``collect``: a camera scan for item detections, then a grid walk; never
    count-verified), which took 18-40 s of game time after the item was already crafted, so a 40 s craft budget cut
    the call and a made kit read ``core.timeout`` (eval 2026-10-08)."""
    before = await count_of(run, block) or 0
    r = await break_block(run, cell, block)
    if not r.ok:
        return False
    if not await collect_drop(run, cell, [block], before):
        run.note(f"{block} broken at {cell.x},{cell.y},{cell.z} but not picked up")
    return True


def _ticks_left(run: FieldRun, t0: int) -> int:
    """Game ticks left of this call's budget (``run_skill_call`` times the call out after it), from the body's start."""
    return run.ctx.call.tick_budget - (run.now_tick() - t0)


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


OVERWORLD_WOODS = ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")
LOG_IDS = tuple(f"minecraft:{w}_log" for w in OVERWORLD_WOODS)
STONE = "minecraft:stone"


def source_ids(run: FieldRun, item: str, source: str) -> tuple[list[str], list[str]]:
    """(blocks to look for, items that count as gathered) for one gather step. A log step takes
    any Overworld wood when ``gather_any_wood`` (the plan's oak is only the goal graph's pick)."""
    if run.ocfg.gather_any_wood and item in LOG_IDS and source in LOG_IDS:
        rest = [i for i in LOG_IDS if i != source]
        return [source, *rest], [item, *[i for i in LOG_IDS if i != item]]
    return [source], [item]


async def count_items(run: FieldRun, items: list[str]) -> int:
    """Sum of :func:`count_of` over ``items`` (unknown counts as 0), from ONE capture: the
    six log kinds read one by one took six full captures (~1 s of in-game time) per check,
    and the drop collection checks after every step (micro-bench T1 2026-10-06)."""
    from .common import HUD

    s = await run.snap(HUD)
    total = 0
    for it in items:
        hb = s.hotbar_count(it, None)
        led = run.view.inventory.count(it, None)
        if hb is not None or led is not None:
            total += max(hb or 0, led or 0)
    return total


async def gather_item(run: FieldRun, item: str, n: int, *, req: Any = None, at: BlockPos | None = None) -> int:
    """Gather ``n`` of ``item`` from the goal graph's primary gather rule (chop, mine, harvest).

    Returns the count gained (inventory-verified). Kill, loot, barter and fill rules are not
    gathered here (other skills own them). Logs: any Overworld wood counts (``gather_any_wood``).
    Nothing in view: the camera scan is repeated from up to ``explore_legs`` spots further out.
    Stone with none around the feet: a staircase is dug down (never straight down) until enough
    cobblestone came out of the cleared front columns.

    Early-game study (flags in ``run.flags``; all off: exactly the loop above): ``collect_loop`` (R4) runs the any-stance
    collect loop instead (:mod:`.collect`); ``progress_stop`` (R3) stops this loop on progress (``run.progress``: count
    met, fruitless routes in a row with the failing target blacklisted, the break budget) instead of the iteration
    bound; ``pending_drops`` (R5) resolves each drop through :mod:`.drops`; ``req`` (R2, the open request of
    ``overworld.gather``) carries the blacklist, the trunk column, dead trunks, legs and the last scan across attempts.
    ``at`` (R4 only) is a pointed seed cell. How the loop stopped is left in ``run.gather_stop`` for the receipt."""
    g = goal_graph(run)
    rule = g.gather_rule(item)  # any log kind via the logs tag (the primary rule is keyed per item: oak only)
    if rule is None:
        raise SkillFailure("overworld.no_source", f"no gather rule for {item}", partial=bool(run.evidence))
    _, acq = rule
    if acq.method not in ("chop", "mine", "harvest"):
        raise SkillFailure("overworld.no_source", f"{item} is gathered by {acq.method} (not here)", partial=bool(run.evidence))
    source = acq.source
    tool_needed: str | None = None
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
            tool_needed = held
        else:
            tool_needed = tool
    blocks, counted = source_ids(run, item, source)
    chk = resume_check(run, req, source) if req is not None else None  # R2: drop the saved targets that no longer fit, first
    run.full_scan_due = bool(chk is not None and chk.full_scan)  # R2: the first scan of a resumed attempt elsewhere is full
    if "collect_loop" in run.flags:
        from .collect import collect_loop

        return await collect_loop(run, item, n, source=source, blocks=blocks, counted=counted, tool=tool_needed, req=req, at=at)
    # R5 (pending_drops; None otherwise): each drop is tracked until the inventory count confirms it or it is abandoned
    drops = _drop_tracker(run, counted, req, blocks) if "pending_drops" in run.flags else None
    await _open_drops(drops, req, item)
    start = await count_items(run, counted)
    got = 0
    # R3 (progress_stop; None otherwise): the stop rule of this loop, its counters kept in the open request (R2)
    pol = run.start_progress(n) if "progress_stop" in run.flags else None
    if req is not None:
        _resume_counts(req, item, start)
    legs = int(req.state.get("gather.legs", 0)) if req is not None else 0
    skip: set[BlockPos] = {BlockPos(*c) for c in req.blacklist} if req is not None else set()  # cells that could not be reached or broken: never chosen again this call
    # trunks (columns) whose approach already failed: another log of the same tree is not walked at
    # again this call (live S1 2026-10-07: the next scan chose the same leaf-hidden tree, and the
    # player ran at it, backed off and repeated)
    dead_cols: dict[tuple[int, int], int] = req.state.setdefault("gather.dead_cols", {}) if req is not None else {}
    column: list[BlockPos] = req.state.setdefault("gather.column", []) if req is not None else []  # the rest of a trunk above a log just broken: probed before any new scan
    resumed_scan = [BlockPos(*c) for c in req.scan_cells()] if req is not None and req.resumed else []
    stop: str | None = None
    run.wear_stop = None  # the pickaxe wear floor (:mod:`.wear`) stops this loop with TOOL_WORN
    for _ in range(run.ocfg.mine_max_blocks_per_call if pol is None else 4 * run.ocfg.mine_max_blocks_per_call):
        if got >= n:
            break
        if run.wear_stop:
            stop = "TOOL_WORN"
            break
        if pol is not None:
            stop = pol.stop(got, now_s=run.now_tick() / 20.0)
            if stop is not None:
                break
        cells = await _column_next(run, column, blocks) if column else []
        from_column = bool(cells)
        if not cells and resumed_scan:
            # R2: a resumed attempt probes its last scan's cells (one F3 probe each) instead of a new camera scan
            cells = await _still_there(run, resumed_scan, blocks)
            resumed_scan = []
        if not cells:
            cells = [c for c in await _sources_near(run, blocks, explored=_explored(run, legs)) if c not in skip and dead_cols.get((c.x, c.z), 0) < TRUNK_APPROACH_MAX]
            if req is not None:
                req.remember_scan([(c.x, c.y, c.z) for c in cells], run.now_tick() / 20.0, at=_feet_at(run))
        if pol is not None:
            cells = [c for c in cells if not pol.blacklisted((c.x, c.y, c.z))]
        if source == IRON_ORE:
            # iron only at or below its height range (never mountain faces): ore seen above it is left
            high = [c for c in cells if c.y > run.ff.iron_y_max]
            cells = [c for c in cells if c.y <= run.ff.iron_y_max]
            if high and not cells:
                if got == 0:
                    raise SkillFailure("overworld.iron_above_range", f"iron ore seen only above y {run.ff.iron_y_max} (e.g. {high[0].x},{high[0].y},{high[0].z})", partial=bool(run.evidence))
                break
        if not cells:
            if source == STONE:
                dug = await dig_for_stone(run, item, n - got, tool_needed, counted)
                got = await count_items(run, counted) - start
                _gained(run, item, got)
                if run.wear_stop:
                    stop = "TOOL_WORN"  # never an explore leg after it: walking a leg clears blocks with the same pickaxe
                    break
                if dug and got < n:
                    continue
                if got < n and legs < run.ocfg.explore_legs:
                    # no heading could be dug from here (caves, water, a pit: live S1 attempt 6): move on and dig again
                    legs += 1
                    _save_legs(req, legs)
                    if await explore_leg(run, legs, purpose=f"exposed {source.split(':')[-1]} (hillsides, cliffs, caves)"):
                        continue
                stop = stop or "NO_TARGET_IN_VIEW"
                break
            if legs >= run.ocfg.explore_legs:
                stop = "NO_TARGET_IN_VIEW"
                break
            legs += 1
            _save_legs(req, legs)
            if not await explore_leg(run, legs, purpose=source.split(":")[-1].replace("_", " ")):
                stop = "NO_TARGET_IN_VIEW"
                break
            continue
        cell = cells[0]
        start_d = _eye_d(run, cell) if run.receipt is not None else None
        try:
            if all(b.endswith("_log") for b in blocks) and not from_column:
                cell = await reach_trunk(run, cell, blocks, tries=4)
            else:
                await reach_cell(run, cell, tries=4)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            run.note(f"{source} at {cell.x},{cell.y},{cell.z} unreachable ({f.detail or f.reason})")
            skip.add(cell)
            dead_cols[(cell.x, cell.z)] = dead_cols.get((cell.x, cell.z), 0) + 1
            _route_end(run, pol, req, cell, start_d, gained=0, broke=False, why=f.reason)
            continue
        last = run.mc.last
        if last is not None and last.targeted_block == cell and last.targeted_block_id in blocks:
            bid = last.targeted_block_id  # reach_cell just targeted it (F3): no second probe look
        else:
            p = await run.m.blocks.probe(cell)
            bid = p.block_id if p.state is CellState.SOLID and p.block_id in blocks else source
        if not from_column and bid.endswith("_log"):
            cell, bid = await trunk_base(run, cell, bid, blocks)
        if drops is not None:
            await drops.resolve_all()  # R5: never break while a drop is pending (this loop resolves each one at once)
        if await wear_stop(run, tool_needed, item):
            stop = "TOOL_WORN"
            break
        r = await break_block(run, cell, bid)
        if not r.ok and r.reason in ("motor.refused_overhead", "motor.refused_underfoot") and await step_off(run, cell):
            # standing in the trunk's column (the drop pickup walks there): step aside and retry
            r = await break_block(run, cell, bid)
        if not r.ok:
            if r.reason in ("motor.lava_exposed", "core.death", "motor.took_damage"):
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            run.note(f"{source} at {cell.x},{cell.y},{cell.z} not broken ({r.reason})")
            skip.add(cell)
            _route_end(run, pol, req, cell, start_d, gained=0, broke=False, why=r.reason)
            continue
        if pol is not None:
            pol.note_break(wanted=True)
        before = start + got - (drops.unconfirmed if drops is not None else 0)  # the count read (unseen drops are not in it)
        # quick, count-verified collection only: the survival module's item sweep needs item
        # detections the weight-less detector never makes and cost minutes per log live (S1 attempt 7)
        if drops is not None:
            d = await drops.note_break(cell, before)
            await drops.resolve(d)
        else:
            await collect_drop(run, cell, counted, before)
        now = await count_items(run, counted)
        got = drops.gain(now, start) if drops is not None else now - start
        _gained(run, item, got, drops)
        if req is not None:
            req.counts = {item: now}
        _route_end(run, pol, req, cell, start_d, gained=start + got - before, broke=True)
        if bid.endswith("_log"):
            # a trunk goes on up: the next logs are probed in place, not found by another camera scan
            # (live S1 2026-10-06: a 30-60 s scan after every log)
            # the log below first (its drop lands on the ground, where the player can reach it; a
            # drop resting on a lower log stayed out of reach live), then up the trunk
            column[:] = [cell.offset(0, -1, 0)] + [cell.offset(0, dy, 0) for dy in (1, 2, 3)]
    if drops is not None:
        await drops.resolve_all()
        if await drops.confirm_unconfirmed():
            got = drops.gain(await count_items(run, counted), start)
        _gained(run, item, got, drops)
    unconf = drops.unconfirmed if drops is not None else 0
    run.gather_unconfirmed = unconf  # R5: the gain no inventory read confirmed (_gather never succeeds on it)
    if run.receipt is not None and (pol is not None or unconf):
        run.gather_stop = loop_end_code(got, n, unconf, stop)  # the loop's own codes only under the R3 stop rule
    return got


def loop_end_code(got: int, n: int, unconfirmed: int, stop: str | None) -> str | None:
    """How a gathering loop ended, for the receipt: COUNT_MET only when the count is met by CONFIRMED gain;
    DROP_UNCONFIRMED when it is met only with drops no inventory read confirmed (or nothing else stopped it);
    otherwise the stop rule's code."""
    if got >= n and got - unconfirmed >= n:
        return "COUNT_MET"
    if unconfirmed and (got >= n or stop is None):
        return "DROP_UNCONFIRMED"
    return stop


def _eye_d(run: FieldRun, cell: BlockPos) -> float | None:
    """Eye-to-block distance from the last F3 position (no capture; None when unknown): a route's start / end (R1)."""
    from rsg.motor.geometry import distance_to_block

    last = run.mc.last
    pos = last.position if last is not None else None
    return None if pos is None else distance_to_block(run.mc.eye(pos), cell)


def _gained(run: FieldRun, item: str, got: int, drops: Any = None) -> None:
    """R1: the request's gain so far on the receipt (a cut call still reports it); R5 marks unconfirmed drops."""
    if run.receipt is None:
        return
    unconf = drops is not None and drops.unconfirmed > 0
    run.receipt.gained(item, got, confirmed=not unconf)
    if drops is not None:
        drops.report()


def _route_end(run: FieldRun, pol: Any, req: Any, cell: BlockPos, start_d: float | None, *, gained: int, broke: bool, why: str = "") -> None:
    """One route (approach + break + pickup at one target) ended: R3 counts it (a fruitless one blacklists the failing
    target), R2 keeps the blacklist, R1 records it for the receipt (R6 layer L2 reads routes)."""
    t = (cell.x, cell.y, cell.z)
    if pol is not None:
        pol.note_route(t, gained=gained, broke=broke)
    elif req is not None and not broke:
        req.blacklist.add(t)
    if run.receipt is not None and start_d is not None:
        end_d = _eye_d(run, cell)
        run.receipt.route((cell.x + 0.5, cell.y + 0.5, cell.z + 0.5), start_d, end_d if end_d is not None else start_d, broke, why)


def _save_legs(req: Any, legs: int) -> None:
    if req is not None:
        req.state["gather.legs"] = legs


def stone_ring_near(feet: Any) -> Any:
    """The cells :func:`_sources_near`'s probe ring for plain stone finds first from ``feet``: the 8 columns round the
    feet cell, one level up to one down (it looks 2 b out only when these hold fewer than 2 stone). A resumed stone
    gather keeps only saved cells among them (R2): a farther one costs a walk the cheap ring does not need."""
    fb = feet_block(feet)
    return lambda t: max(abs(t[0] - fb.x), abs(t[2] - fb.z)) <= 1 and abs(t[1] - fb.y) <= 1


def _feet_at(run: FieldRun) -> Any:
    """The feet of the last F3 read (no capture): where a scan was taken from (R2 marks)."""
    last = run.mc.last
    return last.position if last is not None else None


def _explored(run: FieldRun, legs: int) -> bool:
    """The cheaper after-a-leg scan rows once a leg was walked, except for the first scan of a resumed attempt whose last
    scan was taken elsewhere (R2, ``run.full_scan_due``: that one is the full scan a new request would make)."""
    if getattr(run, "full_scan_due", False):
        run.full_scan_due = False
        return False
    return legs > 0


def resume_check(run: FieldRun, req: Any, source: str) -> Any:
    """R2 (FIX-4): before a resumed gather probes or walks to anything it saved, the saved targets are judged against
    where the player stands now (:meth:`rsg.skills.request.RequestState.revalidate`): stale ones, ones above a committed
    descent and out of reach, and (stone) ones the fresh probe ring would not find first are dropped. The receipt says
    ``resumed (n targets kept, m dropped: why)``. Attempt 1: nothing to check."""
    from rsg.skills.request import ResumeSettings

    from .common import in_reach_here

    if not req.resumed:
        return None
    last = run.mc.last
    pos = last.position if last is not None else None  # open_request's F3 read: no second capture
    reach = (lambda t: in_reach_here(run, pos, BlockPos(*t), margin=0.0)) if pos is not None else None
    near = stone_ring_near(pos) if source == STONE and pos is not None else None
    done = req.state.get("collect.opened", ())  # R4: cells this request already broke are not saved targets
    chk = req.revalidate(pos, run.now_tick() / 20.0, reach=reach, near=near, done=done, settings=ResumeSettings.from_extras(run.ctx.extras))
    run.trace(f"resumed {req.request_id} attempt {req.attempt}: {chk.text()}")
    if run.receipt is not None:
        run.receipt.resumed = chk.text()
    return chk


def _resume_counts(req: Any, item: str, now: int) -> None:
    """R2: attempt 1 sets the baseline; a resumed attempt rebases it when the count changed in between."""
    if req.resumed:
        req.rebase({item: now})
    else:
        req.set_baseline({item: now})


async def _still_there(run: FieldRun, cells: list[BlockPos], blocks: list[str]) -> list[BlockPos]:
    """R2: known cells from an earlier attempt, each re-probed once (F3) before use: never trusted blind."""
    out: list[BlockPos] = []
    for c in cells:
        p = await run.m.blocks.probe(c)
        if p.state is CellState.SOLID and p.block_id in blocks:
            out.append(c)
    return out


async def _open_drops(drops: Any, req: Any, item: str) -> None:
    """R5 + R2: before an attempt reads its start count, the one inventory read for drops an earlier attempt left
    unconfirmed; the request's checkpoint count moves by what it showed (they were this request's, not a change from
    outside, so the baseline must not be rebased over them)."""
    if drops is None:
        return
    shown = await drops.open_attempt()
    if shown and req is not None and item in req.counts:
        req.counts[item] = int(req.counts[item]) + shown


def _drop_tracker(run: FieldRun, counted: list[str], req: Any, blocks: list[str] = ()) -> Any:
    from .drops import DropTracker

    return DropTracker(run, counted, req=req, keep=tuple(blocks))


TRUNK_APPROACH_MAX = 1
"""Failed approaches to one trunk (block column) before the gather leaves that tree for this call."""


async def trunk_base(run: FieldRun, cell: BlockPos, block_id: str, blocks: list[str], *, max_down: int = 4) -> tuple[BlockPos, str]:
    """The lowest log of the trunk under ``cell`` down to the feet level (F3 probes, one per level).

    A log found high on a trunk (the spotter's pixel or the crosshair scan hit it above the feet)
    is not broken first: its drop came to rest on the log below, out of reach of the quick
    collection (live T1 2026-10-06 trial 01: 12 s of walking round the trunk for one log).
    From the base up, every drop falls through the opened column to the ground."""
    _, feet = await run.feet()
    floor_y = math.floor(feet.y + 1e-3)
    low, low_id = cell, block_id
    for _ in range(max_down):
        if low.y <= floor_y:
            break
        below = low.offset(0, -1, 0)
        p = await run.m.blocks.probe(below)
        if p.state is not CellState.SOLID or p.block_id not in blocks:
            break
        low, low_id = below, str(p.block_id)
    if low != cell:
        run.trace(f"log at {cell.x},{cell.y},{cell.z}: the trunk's lowest log {low.x},{low.y},{low.z} first")
    return low, low_id


DROP_WAIT_TICKS = 8
DROP_STEPS: tuple[tuple[float, float, float], ...] = ((0.0, 0.0, 0.9), (0.0, 0.0, 0.35), (0.9, 0.0, 0.35), (-0.9, 0.0, 0.35), (0.0, 0.9, 0.35), (0.0, -0.9, 0.35))
"""(dx, dz, tolerance) round the broken cell. The first step stops beside the cell: a drop resting
in it is inside the pickup reach (about 1.4 blocks from the player's centre), and the player does
not end up under the rest of the trunk, where the next log would be overhead (refused, a step off)."""


async def collect_drop(run: FieldRun, cell: BlockPos, counted: list[str], before: int) -> bool:
    """Pick up the drop of the block just broken at ``cell``, verified by the hotbar count rising
    above ``before``: it is often picked up at once (the break is made from beside the cell);
    otherwise walk onto the cell's column at the feet level and a few points round it, looking
    at the count after each. True as soon as the count rose.

    Live S1 2026-10-06: the survival module's collection sweeps for item detections, which the
    classical detector (no weights) never produces, then grid-walks 25 points: minutes per log."""
    for step in (None, *DROP_STEPS):
        if step is None:
            await run.mc.wait(DROP_WAIT_TICKS)
        else:
            dx, dz, tol = step
            _, feet = await run.feet()
            goal = Vec3(cell.x + 0.5 + dx, feet.y, cell.z + 0.5 + dz)
            if tol > 0.5 and feet.horizontal_distance(goal) <= tol:
                continue  # already beside the cell (and the drop was not picked up: look closer)
            r = await run.m.move.walk_to(goal, tol)
            run.keep(r)
            if not r.ok and r.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            await run.mc.wait(DROP_WAIT_TICKS)
        if await count_items(run, counted) > before:
            return True
    run.trace(f"drop of {cell.x},{cell.y},{cell.z} not picked up by the quick collection")
    return False


async def step_off(run: FieldRun, cell: BlockPos) -> bool:
    """Leave the column of ``cell`` for a level stand beside it from which it can be targeted
    (the motor never breaks a block overhead or underfoot). True when such a stand was reached."""
    from .common import can_target, walk_through

    _, feet = await run.feet()
    here = feet_block(feet)
    ring = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1), (2, 0), (-2, 0), (0, 2), (0, -2))
    for dx, dz in ring:
        stand = BlockPos(cell.x + dx, here.y, cell.z + dz)
        try:
            await walk_through(run, Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5), tol=0.3, max_breaks=2)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            continue
        if await can_target(run, cell):
            return True
    return False


async def _column_next(run: FieldRun, column: list[BlockPos], blocks: list[str]) -> list[BlockPos]:
    """Pop the remembered trunk cells until one probes as a wanted log (empty list: none left)."""
    while column:
        c = column.pop(0)
        p = await run.m.blocks.probe(c)
        if p.state is CellState.SOLID and p.block_id in blocks:
            return [c]
    return []


async def explore_leg(run: FieldRun, leg: int, *, purpose: str | None = None) -> bool:
    """Walk one exploration leg (``explore_leg_blocks``) from here.

    The Claude vision spotter picks the heading first (:func:`~rsg.skills.overworld.vision.vision_explore_heading`:
    the most promising waypoint it marked on the frames, away from the pits and edges it
    reported, path-checked when hazards lie near it). Without a spotter heading, or when that
    leg is blocked: straight on along the current facing's cardinal heading, turning right each
    time a leg is blocked. False when no leg could be walked."""
    from rsg.motor.geometry import Heading
    from rsg.worldmodel.spatial import frontier_cardinal, unsafe_bearing

    from .vision import vision_explore_heading

    yaw = await vision_explore_heading(run, purpose, leg_blocks=run.ocfg.explore_leg_blocks)
    if yaw is not None:
        bad = unsafe_bearing(run.ctx.extras, None, None, yaw)  # spatial memory (commander.spatial_memory; None when off)
        if bad is not None:
            run.note(f"explore leg {leg}: spotter heading {yaw:.0f} skipped (spatial memory: {bad})")
            yaw = None
    if yaw is not None:
        _, here = await run.feet()
        hx, hz = Facing(yaw, 0.0).horizontal_direction()
        goal = Vec3(here.x + hx * run.ocfg.explore_leg_blocks, here.y, here.z + hz * run.ocfg.explore_leg_blocks)
        try:
            await approach(run, goal, tol=2.0)
            run.note(f"explore leg {leg}: walked toward the spotter's heading {yaw:.0f}")
            return True
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            _, now = await run.feet()
            if now.horizontal_distance(here) >= run.ocfg.explore_leg_blocks * 0.5:
                run.note(f"explore leg {leg}: spotter heading {yaw:.0f} cut short ({f.reason})")
                return True
            run.note(f"explore leg {leg}: spotter heading {yaw:.0f} blocked ({f.reason}); cardinal legs")

    s, feet = await run.feet()
    h = Heading.parse(s.facing.yaw if s.facing is not None else 0.0)
    fy = frontier_cardinal(run.ctx.extras, feet.x, feet.z, heading=h.yaw)  # least explored, unblocked cardinal (None when off)
    if fy is not None and Heading.parse(fy) is not h:
        h = Heading.parse(fy)
        run.note(f"explore leg {leg}: spatial memory prefers {h.name.lower()} (least explored, not blocked)")
    for _ in range(4):
        goal = Vec3(feet.x + h.dx * run.ocfg.explore_leg_blocks, feet.y, feet.z + h.dz * run.ocfg.explore_leg_blocks)
        try:
            await approach(run, goal, tol=2.0)
            run.note(f"explore leg {leg}: walked {h.name.lower()}")
            return True
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            _, here = await run.feet()
            if here.horizontal_distance(feet) >= run.ocfg.explore_leg_blocks * 0.5:
                run.note(f"explore leg {leg}: {h.name.lower()} cut short ({f.reason})")
                return True
            run.note(f"explore leg {leg}: {h.name.lower()} blocked ({f.reason})")
            h = h.right
            # face the new heading so the next leg (and its scan) starts there
            await run.m.aim.look_to(Facing(h.yaw, 0.0), tol_deg=3.0, stepping=False)
    return False


async def dig_for_stone(run: FieldRun, item: str, need: int, tool: str | None, counted: list[str]) -> bool:
    """Dig a 1-wide staircase down (``motor.staircase_down``, one step at a time) until ``need``
    more ``item`` (cobblestone) came out of the cleared front columns or ``stone_dig_max_steps``
    is reached. Returns True when at least one step was dug."""
    from rsg.motor.geometry import Heading

    s, feet = await run.feet()
    h = Heading.parse(s.facing.yaw if s.facing is not None else 0.0)
    start = await count_items(run, counted)
    dug = 0
    turns = 0
    rechecks = 0
    while dug < run.ocfg.stone_dig_max_steps:
        here_y = feet_block(feet).y
        if await wear_stop(run, tool, item, cost=STAIRCASE_STEP_COST):
            break  # the only pickaxe is at its wear floor (:mod:`.wear`); gather_item ends with TOOL_WORN
        r = await run.m.move.staircase_down(here_y - 1, h, tool=tool, max_steps=1)
        run.keep(r)
        staircase_receipt(run, r, here_y)
        if not r.ok:
            if r.reason in DEADLY_OR_BLIND or r.reason == "motor.lava_exposed":
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            if r.reason == "motor.hazards_unreadable" and rechecks < run.ocfg.stone_dig_rechecks:
                # the block was broken but the opened cell lay outside the verified view: run the
                # same step again; it re-probes every cell of the front column (an opened lava cell
                # reads as lava on the F3 targeted-fluid line and stops the step with lava_ahead)
                rechecks += 1
                continue
            if turns < 3 and r.reason in ("motor.opening_found", "motor.lava_ahead", "motor.unbreakable", "motor.no_support", "motor.target_occluded"):
                turns += 1
                h = h.right
                run.note(f"stone dig turned {h.name.lower()} ({r.reason})")
                continue
            run.note(f"stone dig stopped ({r.reason} {r.detail})")
            break
        dug += 1
        rechecks = 0
        s, feet = await run.feet()
        if await count_items(run, counted) - start >= need:
            break
    return dug > 0


def staircase_receipt(run: FieldRun, r: Any, from_y: int) -> None:
    """R1: one ``motor.staircase_down`` call's work on the receipt (steps, blocks broken, levels down, the feet level
    reached), added up over the call: what a stone gather by staircase or ``overworld.staircase_down`` produced (the
    eval of 2026-10-08 read "broke 0 target; routes 0" there after 6-8 cobblestone came out of the staircase)."""
    b = run.receipt
    if b is None:
        return
    data = r.data or {}
    b.count("staircase.steps", int(data.get("steps", 0) or 0), "steps")
    b.count("broken.staircase", int(data.get("broken", 0) or 0), "blocks")
    feet_y = data.get("feet_y")
    if isinstance(feet_y, (int, float)) and not isinstance(feet_y, bool):
        b.count("staircase.depth", max(0, from_y - int(feet_y)), "b")
        b.set("staircase.feet_y", int(feet_y))
    else:
        b.count("staircase.depth", 0, "b")


async def _sources_near(run: FieldRun, sources: list[str], *, explored: bool = False) -> list[BlockPos]:
    """Visible blocks of ``sources`` (detections / crosshair); for plain stone, the floor and
    walls around the feet."""
    if STONE in sources:
        s, feet = await run.feet()
        here = feet_block(feet)
        out: list[BlockPos] = []
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1), (2, 0), (0, 2), (-2, 0), (0, -2)):
            for dy in (1, 0, -1):
                c = BlockPos(here.x + dx, here.y + dy, here.z + dz)
                p = await run.m.blocks.probe(c)
                if p.state is CellState.SOLID and p.block_id in sources:
                    out.append(c)
            if len(out) >= 2:
                break
        return out
    # after an exploration leg the scan uses the cheaper rows (trunks and canopies at eye level)
    return await look_for_block(run, sources, pitches=(10.0, 40.0), scan_pitches=tuple(run.ocfg.explore_scan_pitches) if explored else None)


# --- the skills ---------------------------------------------------------------------------------------------------------------


class CraftKitParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    items: dict[str, int] | None = None
    """Explicit targets (item id -> count); default: the Overworld exit gate's kit."""
    gather: bool = True
    """Also gather the plan's raw materials (logs, stone, ores, gravel, hay; the vision spotter
    finds them first). On by default: a Claude strategist directive that names
    ``overworld.craft_kit`` without params must still get logs (live S1 2026-10-06 11:03: the
    Opus directive replaced the segment goal's ``gather: true``, craft_kit failed
    kit_incomplete in 5 s and no offered option gathered). ``gather: false`` = craft only."""
    pick_up_stations: bool | None = None


async def _craft_kit(run: FieldRun, p: CraftKitParams) -> Outcome:
    t0 = run.now_tick()
    if run.receipt is not None:
        # R1: the kit's own measures (crafted, smelted, gathered in total, a staircase dug for stone); the inner
        # gathering loops' counters (routes, target breaks, drops) are theirs, not the kit's (eval 2026-10-08)
        run.receipt.scope("crafted.", "smelted.", "gained.", "staircase.", "broken.staircase")
    await run.require_overworld()
    goal_graph(run)  # NotConfigured without recipe facts: UNAVAILABLE, nothing touched
    counts = _plain(await read_inventory(run, partial_ok=True))
    targets = dict(p.items) if p.items else None
    made: dict[str, int] = {}
    placed = station_memory(run)  # shared with earlier calls of this run (a fresh list without the runner's memory)
    for _pass in range(run.ocfg.craft_max_passes):
        plan = await kit_plan_near(run, counts, placed, targets)
        progressed = False
        run.trace(f"pass {_pass}: counts {counts}; plan {[(st.kind, st.item, st.count) for st in plan.steps]}")
        for step in plan.steps[: run.ocfg.craft_max_steps]:
            if step.kind == "gather":
                if not p.gather:
                    continue
                if any(st.station == "crafting_table" for st in plan.steps if st.kind == "craft") and placed:
                    # the table goes along: later station crafts happen where the gather ends (live S1
                    # attempt 10: 6 cobblestone at 495 s, then 100 s climbing back to the table)
                    await carry_stations(run, placed)
                try:
                    got = await gather_item(run, step.item, step.count)
                except SkillFailure as f:
                    if f.reason in DEADLY:
                        raise
                    run.note(f"gather {step.item}: {f.reason}")
                    got = 0
                finally:
                    if run.receipt is not None:
                        run.receipt.carry_gains()  # the next gather of the same item adds to this one's gain
                if got > 0:
                    made[step.item] = made.get(step.item, 0) + got
                    progressed = True
                    # re-read and re-plan: the plan's later steps name the planned wood (oak), the
                    # held logs may be another wood (live 2026-10-06; sim: stale counts re-gathered)
                    counts = _plain(await read_inventory(run, partial_ok=True))
                    break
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
                if run.receipt is not None:
                    run.receipt.count(f"{'smelted' if step.kind == 'smelt' else 'crafted'}.{step.item.split(':', 1)[-1]}", got, "items")
                progressed = True
                counts = _plain(await read_inventory(run, partial_ok=True))
                break
        if not progressed:
            break
    pick = run.ocfg.pick_up_stations if p.pick_up_stations is None else p.pick_up_stations
    if pick:
        reserve = int(round(run.ocfg.station_pickup_reserve_s * 20))
        near = near_stations(run, (await run.feet())[1]) if placed else None
        for cell, block in list(placed):
            if near is not None and not near(cell):
                # a station an earlier call left far away stays remembered: no walk back for it after the kit is made
                run.trace(f"{block} at {cell.x},{cell.y},{cell.z} is far: not picked up")
                continue
            if _ticks_left(run, t0) < reserve:
                # the kit is made: leaving the station beats a pick-up the budget cuts (core.timeout on a made kit)
                run.note(f"{block} left at {cell.x},{cell.y},{cell.z} (budget)")
                continue
            probe = await run.m.blocks.probe(cell)
            if probe.state is CellState.SOLID and probe.block_id == block:
                try:
                    await reach_cell(run, cell, tries=3)
                    if await pick_up(run, cell, block):
                        placed.remove((cell, block))
                except SkillFailure as f:
                    if f.reason in DEADLY:
                        raise
                    run.note(f"{block} left at {cell.x},{cell.y},{cell.z} ({f.reason})")
    counts = _plain(await read_inventory(run, partial_ok=True))
    missing = kit_missing(run, counts, targets)
    run.publish(KitCrafted(skill=run.name, made=made, missing=missing))
    run.data.update({"made": made, "missing": missing})
    if missing:
        worn = getattr(run, "wear_stop", None)
        if worn:  # a gather of the kit stopped at the pickaxe wear floor (:mod:`.wear`): say so, not just "missing"
            raise SkillFailure("overworld.tool_worn", f"missing {missing}; {worn}", partial=bool(made) and bool(run.evidence))
        raise SkillFailure("overworld.kit_incomplete", f"missing {missing}", partial=bool(made) and bool(run.evidence))
    return run.succeeded(f"kit complete (made {made})")


CRAFT_KIT = FieldSkill(
    field_spec("overworld.craft_kit", "Craft the kit from the goal-graph plan: recipe book first, manual grid fallback; stations placed and picked up", CraftKitParams, 12000, 12000, risk=RiskClass.SAFE, milestones=("ow.bucket", "ow.flint_and_steel", "ow.iron_pickaxe", "ow.shield", "ow.boat", "ow.bed", "ow.kit_complete")),
    _craft_kit,
)


class GatherParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item: str
    count: int = Field(1, ge=1, le=64)
    at: tuple[int, int, int] | None = None
    """A pointed seed cell (the study's R4, ``commander.collect_loop``): the first target, probed once before use.
    Ignored by the gather without the flag."""


async def _gather(run: FieldRun, p: GatherParams) -> Outcome:
    await run.require_overworld()
    # R2 (resumable_skills; None otherwise): a re-issued gather of the same item resumes its request
    req = await run.open_request(item=p.item)
    got = await gather_item(run, p.item, p.count, req=req, at=BlockPos(*p.at) if p.at is not None else None)
    run.data.update({"item": p.item, "gained": got})
    _exit_code(run, p.item, p.count, got)
    worn = getattr(run, "wear_stop", None)
    if worn and got < p.count:
        raise SkillFailure("overworld.tool_worn", f"{got} of {p.count} {p.item}; {worn}", partial=got > 0 and bool(run.evidence))
    if got <= 0:
        raise SkillFailure("overworld.no_source", f"no {p.item} gathered", partial=bool(run.evidence))
    if got < p.count:
        raise SkillFailure("core.partial_progress", f"{got} of {p.count} {p.item}", partial=True)
    unconf = int(getattr(run, "gather_unconfirmed", 0) or 0)
    if unconf and got - unconf < p.count:
        # R5: the count is met only with drops picked up out of the hotbar's sight that no inventory read confirmed
        return run.unverified(f"{got} {p.item}, {unconf} of them unconfirmed (picked up out of the hotbar's sight; the inventory read failed)")
    return run.succeeded(f"{got} {p.item}")


def _exit_code(run: FieldRun, item: str, want: int, got: int) -> None:
    """R1: how the gather ended, as the receipt's code (COUNT_MET, FRUITLESS_ROUTES, BREAK_BUDGET, IGT_CAP,
    NO_TARGET_IN_VIEW, NO_STANCE_IN_REACH, DROP_ABANDONED), with what it still owes. No code: the reason's own."""
    code = getattr(run, "gather_stop", None)
    if run.receipt is None or code is None:
        return
    left = want - got
    run.receipt.exit(code, owes=f"{left} more {item.split(':', 1)[-1]}" if left > 0 else "")


GATHER = FieldSkill(
    field_spec("overworld.gather", "Gather one raw material in view (logs, stone, ores, gravel, hay) up to a count", GatherParams, 1200, 4800, tags=("lava_adjacent",), risk=RiskClass.LOW),
    _gather,
)

__all__ = ["CRAFT_KIT", "CraftKitParams", "GATHER", "GatherParams", "craft", "ensure_station", "gather_item", "goal_graph", "kit_missing", "kit_plan", "smelt"]
