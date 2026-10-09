"""Pickaxe wear: the only pickaxe is never mined below a safe floor without a replacement path.

Pre-existing bug, fixed 2026-10-08 [early-fixes] FIX-3 (sim eval of the early-game study, Direct v2 @ guarded, flags
off): a coded fallback mined 80-99 cobblestone with the only (wooden) pickaxe until it broke; with the wood used up
the run could never craft the stone pickaxe and ended at the cap.

:func:`wear_stop` is checked before every mining action with a pickaxe (a gather break, a staircase step, a strip-mine
leg). It answers a reason to stop when all of these hold:

* the pickaxe is the only one held (every pickaxe kind, the hotbar read and the verified inventory);
* its uses left (fact ``tool.durability`` of its tier minus the damage the HUD read from its durability bar) would
  fall below ``OverworldConfig.pickaxe_floor_uses`` after the action's cost;
* no replacement path: the goal graph cannot plan a stone or wooden pickaxe from what is held (stations this run
  placed count as held while a short walk back: ``OverworldConfig.station_walk_back_b`` / ``_dy``) with nothing gathered but the block being mined, and at most as many of those as the uses
  left. So gathering the 3 cobblestone of a stone pickaxe with a nearly spent wooden one goes on when the sticks are
  held, and stops when they are not (the floor keeps the uses for later).

An unknown reading (no damage read, the inventory unread, no fact for the tier) never stops: the check fails open.
The pixel HUD reader detects the bar but does not yet pass the damage on (DEBT 2026-10-08 [early-fixes]), so live the
floor applies only once it does; the sim reports it.
"""

from __future__ import annotations

from collections.abc import Callable

from rsg.core.items import SlotState
from rsg.core.units import BlockPos
from rsg.motor.context import HUD
from rsg.skills.survival.base import DEADLY, SkillFailure

from .base import FieldRun

PICKAXE_SUFFIX = "_pickaxe"
REPLACEMENTS: tuple[str, ...] = ("minecraft:stone_pickaxe", "minecraft:wooden_pickaxe")
"""Pickaxes a replacement path may craft (cheapest raw materials first)."""
STAIRCASE_STEP_COST = 3  # a staircase step clears the front column: head, feet and the block below
STRIP_BLOCK_COST = 4  # one block of the 2-wide, 2-high trench


async def _held(run: FieldRun) -> tuple[dict[str, int], list[tuple[str, int | None]]]:
    """(counts by item: the larger of the hotbar read and the verified inventory; the hotbar's pickaxe stacks with
    their damage), from the motor's last snapshot when it read the hotbar (every reach and probe takes one), else a
    fresh capture."""
    last = run.mc.last
    s = last if last is not None and last.hotbar is not None else await run.snap(HUD)
    counts: dict[str, int] = {}
    picks: list[tuple[str, int | None]] = []
    for slot in s.hotbar or ():
        if slot.state is SlotState.STACK and slot.stack is not None:
            st = slot.stack
            counts[st.item] = counts.get(st.item, 0) + st.count
            if st.item.endswith(PICKAXE_SUFFIX):
                picks.append((st.item, st.damage))
    inv = run.view.inventory
    if inv.known:
        led: dict[str, int] = {}
        for (item, variant), n in inv.counts().items():
            if variant is None:
                led[item] = led.get(item, 0) + n
        for item, n in led.items():
            counts[item] = max(counts.get(item, 0), n)
    return counts, picks


def _none(cell: BlockPos) -> bool:
    return False


def uses_left(run: FieldRun, tool: str, picks: list[tuple[str, int | None]]) -> int | None:
    """Uses ``tool`` has left from the HUD's damage reading (None: not read, or no durability fact)."""
    dur = run.ff.tool_durability(tool)
    if dur is None:
        return None
    dmg = [d for item, d in picks if item == tool]
    if len(dmg) != 1 or dmg[0] is None:
        return None
    return max(0, dur - int(dmg[0]))


def replacement_path(run: FieldRun, counts: dict[str, int], mining_item: str | None, minable: int, near: Callable[[BlockPos], bool] | None = None) -> str | None:
    """A pickaxe the goal graph can plan from ``counts`` (placed stations count as held, only those ``near`` accepts
    when given) gathering nothing but up to ``minable`` of ``mining_item``; None when there is none (or the plan cannot
    be made)."""
    from .kit import goal_graph, plan_counts, station_memory

    try:
        g = goal_graph(run)
        have = plan_counts(counts, station_memory(run), near)
        for cand in REPLACEMENTS:
            plan = g.plan({cand: have.get(cand, 0) + 1}, have)
            if plan.unresolved:
                continue
            raw = {k: v for k, v in plan.raw_materials.items() if v > 0}
            if all(k == mining_item for k in raw) and sum(raw.values()) <= minable:
                return cand
    except Exception:  # noqa: BLE001 - no plan is no proof of a path; the caller stops only on a known reading
        return None
    return None


async def _limit(run: FieldRun, tool: str | None) -> tuple[int, dict[str, int], int] | None:
    """(uses of ``tool`` left above the floor, the held counts, uses left) when the floor applies (the only pickaxe,
    its damage read), else None."""
    floor = run.ocfg.pickaxe_floor_uses
    if floor <= 0 or tool is None or not tool.endswith(PICKAXE_SUFFIX):
        return None
    counts, picks = await _held(run)
    left = uses_left(run, tool, picks)
    if left is None:
        return None  # no damage reading (live today: DEBT 2026-10-08 [early-fixes]): fail open
    if sum(n for item, n in counts.items() if item.endswith(PICKAXE_SUFFIX)) > 1:
        return None  # a spare pickaxe
    return left - floor, counts, left


def _stop(run: FieldRun, tool: str, spare: int) -> str:
    floor = run.ocfg.pickaxe_floor_uses
    short = tool.split(":", 1)[-1]
    why = (
        f"{short} has {spare + floor} uses left (floor {floor}) and is the only pickaxe; no replacement pickaxe can be "
        f"crafted from what is held: get its other materials first (sticks / planks from logs), or a spare pickaxe"
    )
    run.wear_stop = why
    run.note(f"pickaxe wear floor: {why}")
    return why


async def wear_stop(run: FieldRun, tool: str | None, mining_item: str | None, *, cost: int = 1) -> str | None:
    """Why the next mining action (``cost`` uses of ``tool``, yielding ``mining_item``) must not run, or None.

    Also records the reason in ``run.wear_stop`` (the gather ends with ``overworld.tool_worn``)."""
    n, why = await wear_steps(run, tool, mining_item, 1, step_cost=cost)
    return why if n == 0 else None


async def wear_steps(run: FieldRun, tool: str | None, mining_item: str | None, want: int, *, step_cost: int) -> tuple[int, str | None]:
    """(steps of ``step_cost`` uses that may run, at most ``want``; the stop reason when none may)."""
    from .kit import near_stations, station_memory

    lim = await _limit(run, tool)
    if lim is None:
        return want, None
    spare, counts, left = lim
    n = min(want, max(0, spare // step_cost))
    if n >= want:
        return want, None
    near = None
    if station_memory(run):
        # a remembered table counts only a short walk back (review 2026-10-08 [early-fixes]: one left 40 blocks away
        # lifted the floor and the only pickaxe was mined until it broke); feet unknown: none counts
        try:
            near = near_stations(run, (await run.feet())[1])
        except SkillFailure as f:
            if f.reason in DEADLY:
                raise
            near = _none
    if replacement_path(run, counts, mining_item, left, near) is not None:
        return want, None
    if n > 0:
        return n, None
    assert tool is not None
    return 0, _stop(run, tool, spare)


__all__ = ["REPLACEMENTS", "STAIRCASE_STEP_COST", "STRIP_BLOCK_COST", "replacement_path", "uses_left", "wear_steps", "wear_stop"]
