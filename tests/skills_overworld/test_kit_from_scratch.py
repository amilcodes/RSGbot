"""Live segment S1 (wood to stone tools) on SimBody: ``overworld.craft_kit`` from an empty
inventory on generated terrain, gathering on.

Regressions of the 2026-10-06 S1 bring-up: the plan's oak step accepts any wood, counts are
re-read and the plan re-made after every step (stale counts re-gathered logs), stone comes from a
staircase dig when none is around the feet, the placed crafting table is walked back to and counts
as held in the plan (no second table), and a station can be placed one level up or down (the
1-wide staircase has no level site).
"""

import pytest

from rsg.bodies.sim import build_scenario
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.skills.overworld import CRAFT_KIT
from rsg.skills.overworld.kit import LOG_IDS, STATION_SITES, plan_counts

TARGETS = {"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1}


@pytest.mark.slow
@pytest.mark.parametrize("seed", [0, 2])
async def test_wood_to_stone_tools_from_nothing(make_harness, run_skill, seed):
    w = build_scenario("fresh_spawn", seed)
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, CRAFT_KIT, {"items": TARGETS, "gather": True})
    inv = w.player.inventory
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert inv.count("minecraft:stone_pickaxe") == 1 and inv.count("minecraft:stone_axe") == 1
    assert inv.count("minecraft:crafting_table") <= 1  # never a second table


def test_placed_station_counts_as_held():
    placed = [(BlockPos(1, 64, 1), "minecraft:crafting_table")]
    assert plan_counts({"minecraft:stick": 4}, placed) == {"minecraft:stick": 4, "minecraft:crafting_table": 1}
    assert plan_counts({}, []) == {}


def test_station_sites_include_other_levels():
    assert any(dy == 1 for _, dy, _ in STATION_SITES) and any(dy == -1 for _, dy, _ in STATION_SITES)
    assert "minecraft:birch_log" in LOG_IDS and "minecraft:spruce_log" in LOG_IDS


async def test_a_held_table_is_placed_instead_of_walking_back(make_harness, run_skill):
    """A remembered table far away and a table in the inventory: craft_kit places the held one
    here instead of walking back (live S1 2026-10-07: 60 s of walk_to motor.blocked from a
    staircase pit towards the table at the surface)."""
    from rsg.bodies.sim.testkit import flat_world, give, set_block
    from rsg.skills.overworld.kit import OVERWORLD_MEMORY_KEY, OverworldMemory

    w = flat_world(seed=3)
    p = w.player
    far = BlockPos(int(p.x) + 40, int(p.y), int(p.z) + 40)
    set_block(w, far.x, far.y, far.z, "minecraft:crafting_table")
    give(w, ("minecraft:crafting_table", 1), ("minecraft:oak_planks", 3), ("minecraft:stick", 2))
    mem = OverworldMemory()
    mem.stations.append((far, "minecraft:crafting_table"))
    h = await make_harness(w, inventory_mode="observed")
    x0, z0 = p.x, p.z
    out = await run_skill(h, CRAFT_KIT, {"items": {"minecraft:wooden_pickaxe": 1}, "gather": False}, **{OVERWORLD_MEMORY_KEY: mem})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.inventory.count("minecraft:wooden_pickaxe") == 1
    assert abs(w.player.x - x0) < 8 and abs(w.player.z - z0) < 8  # no walk towards the far table
