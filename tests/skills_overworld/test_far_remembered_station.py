"""A remembered station far away is not a held one (review 2026-10-08 [early-fixes] of FIX-1 / FIX-3).

FIX-1's budget reserve leaves the crafting table standing when a craft runs short of budget; it stays in the station
memory. ``plan_counts`` counted every remembered station as held, so:

* craft_kit from a staircase pit 12 blocks below that table planned no new table, walked 52 s towards the old one and
  failed ``overworld.no_station`` with the logs and planks for a new one in the inventory;
* the pickaxe wear floor saw a replacement path through the far table and mined the only pickaxe until it broke
  (tests/skills_overworld/test_pickaxe_wear_floor.py).

A remembered station now counts for craft_kit's plan only when it is a short walk back (``station_walk_back_b`` /
``_dy``). craft_kit still
walks back to a far one when a new one would need gathering (live S1 2026-10-06), and leaves a far one where it is
after the kit is made.
"""

from __future__ import annotations

from typing import Any

from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos, Vec3
from rsg.skills.overworld import CRAFT_KIT
from rsg.skills.overworld.config import OverworldConfig
from rsg.skills.overworld import kit as K
from rsg.skills.overworld.kit import OVERWORLD_MEMORY_KEY, OverworldMemory

TABLE = "minecraft:crafting_table"
WOOD_PICK = "minecraft:wooden_pickaxe"
STONE_PICK = "minecraft:stone_pickaxe"
COBBLE = "minecraft:cobblestone"


def _count(w: Any, item: str) -> int:
    return sum(s.count for s in w.player.inventory.main if s is not None and s.item == item)


def test_station_near_is_a_short_walk_on_the_level() -> None:
    feet = Vec3(0.5, 57.0, 0.5)
    assert K.station_near(BlockPos(3, 58, 2), feet, 16.0, 2)
    assert not K.station_near(BlockPos(0, 70, 2), feet, 16.0, 2)  # the surface above a 12-block pit
    assert not K.station_near(BlockPos(30, 57, 0), feet, 16.0, 2)
    placed = [(BlockPos(0, 70, 2), TABLE)]
    assert K.plan_counts({}, placed) == {TABLE: 1}  # no reach test: every remembered station
    assert K.plan_counts({}, placed, lambda c: K.station_near(c, feet, 16.0, 2)) == {}


async def test_a_craft_in_a_pit_makes_a_new_table_instead_of_walking_to_the_one_left_above(make_harness, run_skill) -> None:
    """Old: FAILED kit_incomplete (craft stone_pickaxe: overworld.no_station) after ~52 s IGT of walking towards it."""
    w = flat_world(seed=12)
    give(w, ("minecraft:oak_log", 3))
    h = await make_harness(w, inventory_mode="observed")
    mem = OverworldMemory()
    cfg = OverworldConfig(station_pickup_reserve_s=19.0)  # the reserve leaves the table standing at the surface
    out = await run_skill(h, CRAFT_KIT, {"items": {WOOD_PICK: 1}, "gather": False}, budget=400, overworld_config=cfg, **{OVERWORLD_MEMORY_KEY: mem})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert [b for _, b in mem.stations] == [TABLE]
    left = mem.stations[0][0]
    p = w.player
    x, z = int(p.x) + 20, int(p.z) + 20
    fill(w, x - 3, 50, z - 3, x + 3, 69, z + 3, "minecraft:stone")
    fill(w, x - 2, 57, z - 2, x + 2, 58, z + 2, "minecraft:air")
    place_player(w, x + 0.5, 57.0, z + 0.5)
    give(w, (COBBLE, 3), ("minecraft:stick", 2), ("minecraft:oak_log", 2))
    t0 = w.tick
    out2 = await run_skill(h, CRAFT_KIT, {"items": {STONE_PICK: 1}, "gather": False}, budget=1200, **{OVERWORLD_MEMORY_KEY: mem})
    assert out2.status is OutcomeStatus.SUCCEEDED, (out2.reason, out2.detail)
    assert _count(w, STONE_PICK) == 1
    assert (w.tick - t0) / 20.0 < 20.0
    assert "is far: a new one from what is held" in out2.detail
    # the new table was picked up; the far one stays remembered (not walked back to after the kit was made)
    assert _count(w, TABLE) == 1
    assert [(c, b) for c, b in mem.stations] == [(left, TABLE)]


async def test_a_far_table_is_still_walked_back_to_when_a_new_one_needs_gathering(make_harness, run_skill) -> None:
    """No wood held: crafting a new table means gathering a log, so the remembered table is used (live S1 2026-10-06)."""
    w = flat_world(seed=13)
    p = w.player
    tx, ty, tz = int(p.x) + 24, int(p.y), int(p.z)
    set_block(w, tx, ty, tz, TABLE)
    mem = OverworldMemory()
    mem.stations.append((BlockPos(tx, ty, tz), TABLE))
    give(w, (COBBLE, 3), ("minecraft:stick", 2))
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, CRAFT_KIT, {"items": {STONE_PICK: 1}, "gather": False}, budget=1200, **{OVERWORLD_MEMORY_KEY: mem})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert _count(w, STONE_PICK) == 1
    assert "is far" not in out.detail
