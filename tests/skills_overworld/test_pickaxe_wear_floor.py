"""The only pickaxe is never mined below its wear floor without a replacement path (:mod:`rsg.skills.overworld.wear`).

Pre-existing bug, fixed 2026-10-08 [early-fixes] FIX-3 (sim eval of the early-game study, Direct v2 @ guarded, flags
off): a coded fallback mined 80-99 cobblestone with the only (wooden) pickaxe until it broke; with no wood left the
stone pickaxe could never be made. The sim's HUD reports the tool damage (the pixel HUD does not yet: DEBT).
"""

from __future__ import annotations

from typing import Any

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.skills.overworld import CRAFT_KIT, GATHER, STAIRCASE_DOWN
from rsg.skills.overworld.kit import OVERWORLD_MEMORY_KEY, OverworldMemory

WOOD_PICK = "minecraft:wooden_pickaxe"
STONE_PICK = "minecraft:stone_pickaxe"
COBBLE = "minecraft:cobblestone"
TABLE = "minecraft:crafting_table"
FLOOR = 8  # OverworldConfig.pickaxe_floor_uses


def _wear(w: Any, item: str, left: int) -> None:
    """Damage the held stack of ``item`` so ``left`` uses remain (fact tool.durability: wooden 59, stone 131)."""
    dur = {WOOD_PICK: 59, STONE_PICK: 131}[item]
    st = next(s for s in w.player.inventory.main if s is not None and s.item == item)
    st.damage = dur - left


def _left(w: Any, item: str) -> int | None:
    dur = {WOOD_PICK: 59, STONE_PICK: 131}[item]
    st = [s for s in w.player.inventory.main if s is not None and s.item == item]
    return None if not st else dur - st[0].damage


def _count(w: Any, item: str) -> int:
    return sum(s.count for s in w.player.inventory.main if s is not None and s.item == item)


async def test_the_gather_stops_at_the_floor_when_no_replacement_can_be_made(make_harness, run_skill) -> None:
    """9 uses left, no sticks or wood: one cobblestone (down to 8 = the floor), then ``overworld.tool_worn``. The old
    loop mined all 6 and left the pickaxe at 3 uses (or broke it on a longer ask)."""
    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1))
    _wear(w, WOOD_PICK, 9)
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": COBBLE, "count": 6})
    assert out.status is not OutcomeStatus.SUCCEEDED and out.reason == "overworld.tool_worn", (out.reason, out.detail)
    assert "wooden_pickaxe has 8 uses left (floor 8)" in out.detail and "1 of 6" in out.detail, out.detail
    assert _left(w, WOOD_PICK) == FLOOR and _count(w, COBBLE) == 1


async def test_mining_toward_a_craftable_replacement_goes_on(make_harness, run_skill) -> None:
    """Sticks and a crafting table held: 3 cobblestone make a stone pickaxe, so the worn wooden one may be spent."""
    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1), ("minecraft:stick", 2), ("minecraft:crafting_table", 1))
    _wear(w, WOOD_PICK, 9)
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": COBBLE, "count": 6})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert _count(w, COBBLE) >= 6 and (_left(w, WOOD_PICK) or 0) < FLOOR


async def test_a_spare_pickaxe_lifts_the_floor(make_harness, run_skill) -> None:
    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1), (STONE_PICK, 1))
    _wear(w, WOOD_PICK, 9)
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": COBBLE, "count": 3})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)


async def test_the_staircase_stops_before_it_digs_the_pickaxe_below_the_floor(make_harness, run_skill) -> None:
    """12 uses left (3 a step): one step down, then ``overworld.tool_worn`` with the pickaxe still above the floor.
    The old descent dug on until the band (or the pickaxe broke)."""
    w = flat_world(seed=8)
    fill(w, -12, 40, -12, 12, 69, 24, "minecraft:stone")
    give(w, (STONE_PICK, 1))
    _wear(w, STONE_PICK, 12)
    h = await make_harness(w)
    out = await run_skill(h, STAIRCASE_DOWN, {"heading": "south", "target_y_min": 55, "target_y_max": 58, "strip_mine": False, "mine_ores": False})
    assert out.reason == "overworld.tool_worn", (out.reason, out.detail)
    assert "stone_pickaxe has" in out.detail and w.player.y > 58
    assert (_left(w, STONE_PICK) or 0) >= FLOOR


async def test_a_kit_gather_stops_at_the_floor_and_says_why(make_harness, run_skill) -> None:
    """The eval's coded pick ran a kit with 64 cobblestone in it on the only wooden pickaxe until it broke. A kit that
    asks for more cobblestone than the pickaxe has uses above the floor (and no wood for a replacement) stops there
    with ``overworld.tool_worn`` (not a bare ``kit_incomplete``), the pickaxe kept."""
    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1))
    _wear(w, WOOD_PICK, 20)
    h = await make_harness(w)
    out = await run_skill(h, CRAFT_KIT, {"items": {COBBLE: 30}}, budget=6000)
    assert out.reason == "overworld.tool_worn", (out.reason, out.detail)
    assert "wooden_pickaxe has 8 uses left" in out.detail and _left(w, WOOD_PICK) == FLOOR
    assert 1 <= _count(w, COBBLE) <= 20 - FLOOR  # the 12 uses above the floor went into stone and the staircase's dirt


async def test_the_r4_collect_loop_stops_at_the_floor_too(make_harness, run_skill) -> None:
    """The next live A/B's study arm runs gathers through R4's collect loop (``collect_loop`` + ``progress_stop``)."""
    from rsg.skills.receipt import STUDY_FLAGS_EXTRAS_KEY

    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1))
    _wear(w, WOOD_PICK, 9)
    h = await make_harness(w)
    h.extras[STUDY_FLAGS_EXTRAS_KEY] = frozenset({"collect_loop", "progress_stop"})
    out = await run_skill(h, GATHER, {"item": COBBLE, "count": 6})
    assert out.reason == "overworld.tool_worn", (out.reason, out.detail)
    assert _left(w, WOOD_PICK) == FLOOR


async def test_the_wear_floor_ignores_a_far_remembered_table(make_harness, run_skill) -> None:
    """Review 2026-10-08 [early-fixes]: a wooden pickaxe with 9 uses left, sticks but no table or wood held, and a
    remembered table 40 blocks away sealed in stone (one FIX-1's budget reserve left). Old: the floor counted that table
    as held, the gather mined the pickaxe until it broke, and the stone pickaxe craft then timed out reaching it."""
    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1), ("minecraft:stick", 2))
    _wear(w, WOOD_PICK, 9)
    fill(w, 39, 69, 39, 41, 73, 41, "minecraft:stone")
    set_block(w, 40, 71, 40, TABLE)
    mem = OverworldMemory()
    mem.stations.append((BlockPos(40, 71, 40), TABLE))
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": COBBLE, "count": 12}, **{OVERWORLD_MEMORY_KEY: mem})
    assert out.reason == "overworld.tool_worn", (out.reason, out.detail)
    assert _left(w, WOOD_PICK) == FLOOR  # kept at the floor, not broken


async def test_the_wear_floor_counts_a_table_a_short_walk_away(make_harness, run_skill) -> None:
    """The same with the remembered table a few blocks away on the level: a stone pickaxe can be crafted there from
    the cobblestone mined, so the floor lets the gather go on below 8 uses."""
    w = flat_world(seed=3)
    give(w, (WOOD_PICK, 1), ("minecraft:stick", 2))
    _wear(w, WOOD_PICK, 9)
    p = w.player
    tx, ty, tz = int(p.x) + 3, int(p.y), int(p.z)
    set_block(w, tx, ty, tz, TABLE)
    mem = OverworldMemory()
    mem.stations.append((BlockPos(tx, ty, tz), TABLE))
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": COBBLE, "count": 3}, **{OVERWORLD_MEMORY_KEY: mem})
    assert out.reason != "overworld.tool_worn", (out.reason, out.detail)
    assert _count(w, COBBLE) >= 3
