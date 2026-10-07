"""One unreadable player slot never blocks crafting or smelting (DEBT P0-1).

Live FULL_to_nether, 2026-10-07: F1 held granite (outside the icon vocabulary) and every craft
failed ``motor.screen_unreadable`` for ~900 s IGT; F2's wooden pickaxe wore down to a zero-width
durability bar, its slot read UNKNOWN, and every craft failed again until IGT 915. ``count_in``
returned None when any player slot was UNKNOWN. Now the slot is re-read, then set aside and
named; the craft goes ahead when its inputs are certainly in the readable slots, and the result
is counted over the slots readable before and after.

``SimConfig.unreadable_items`` makes the simulator's slot reader fail on those items the way the
pixel reader failed live.
"""

from rsg.bodies.sim.testkit import flat_world, give, set_block
from rsg.core.observation import ScreenType
from rsg.core.units import BlockPos

TABLE = BlockPos(0, 70, 2)
FURNACE = BlockPos(0, 70, 2)


async def test_granite_in_the_hotbar_does_not_block_planks_or_a_table(rig):
    w = flat_world(seed=31, unreadable_items=["minecraft:granite"])
    give(w, ("minecraft:granite", 8), ("minecraft:oak_log", 3))
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:oak_planks", 4)
    assert res.ok and res.verified, res
    assert res.data["unknown_positions"] == ["hotbar[0]"] and res.data["unknown_slots"] == [36]
    assert res.data["before"] == 0 and res.data["after"] == 4
    res = await r.m.gui.craft("minecraft:crafting_table", 1, use_recipe_book=False)  # by hand, around the granite
    assert res.ok and res.data["made_by"] == "manual", res
    inv = w.player.inventory
    assert inv.count("minecraft:crafting_table") == 1 and inv.count("minecraft:granite") == 8


async def test_a_worn_pickaxe_does_not_block_the_stone_pickaxe(rig):
    """F2's case: the worn wooden pickaxe reads UNKNOWN; the stone pickaxe is made at the table."""
    w = flat_world(seed=32, unreadable_items=["minecraft:wooden_pickaxe"])
    give(w, ("minecraft:wooden_pickaxe", 1), ("minecraft:cobblestone", 3), ("minecraft:stick", 2))
    set_block(w, TABLE.x, TABLE.y, TABLE.z, "minecraft:crafting_table")
    r = await rig(w)
    res = await r.m.gui.open_block(TABLE, (ScreenType.CRAFTING_TABLE,))
    assert res.ok, res
    res = await r.m.gui.craft("minecraft:stone_pickaxe", use_recipe_book=False)
    assert res.ok and res.data["made_by"] == "manual", res
    assert res.data["unknown_positions"] == ["hotbar[0]"]
    assert res.deltas[0].item == "minecraft:stone_pickaxe" and res.deltas[0].delta == 1
    await r.m.gui.close()
    assert w.player.inventory.count("minecraft:stone_pickaxe") == 1


async def test_inputs_hidden_in_the_unreadable_slot_fail_by_name(rig):
    """Proceed only when the inputs are certainly present: logs that read UNKNOWN are not."""
    w = flat_world(seed=33, unreadable_items=["minecraft:oak_log"])
    give(w, ("minecraft:dirt", 4), ("minecraft:oak_log", 3))
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:oak_planks", 4)
    assert not res.ok and res.reason == "motor.screen_unreadable", res
    assert "hotbar[1]" in res.detail and res.data["unknown_positions"] == ["hotbar[1]"]
    assert res.data["missing"] == ["#oak_logs: 0 of 1 readable"]
    assert w.player.inventory.count("minecraft:oak_planks") == 0  # nothing was clicked


async def test_a_slot_that_becomes_readable_is_never_counted_as_made(rig):
    """The set-aside slot holds the item being crafted and reads again after the craft: the old
    pickaxe must not count, only the new one in a slot readable before and after."""
    w = flat_world(seed=34, unreadable_items=["minecraft:wooden_pickaxe"])
    give(w, ("minecraft:wooden_pickaxe", 1), ("minecraft:oak_planks", 3), ("minecraft:stick", 2))
    set_block(w, TABLE.x, TABLE.y, TABLE.z, "minecraft:crafting_table")
    r = await rig(w)
    res = await r.m.gui.open_block(TABLE, (ScreenType.CRAFTING_TABLE,))
    assert res.ok, res
    book = r.h.body.recipe_book_craft

    async def book_then_readable(item, n):
        out = await book(item, n)
        w.config.unreadable_items = []  # the old pickaxe's slot reads again from here on
        return out

    r.h.body.recipe_book_craft = book_then_readable  # type: ignore[method-assign]
    res = await r.m.gui.craft("minecraft:wooden_pickaxe")
    assert res.ok, res
    assert (res.data["before"], res.data["after"]) == (0, 1)
    assert w.player.inventory.count("minecraft:wooden_pickaxe") == 2


async def test_smelting_sets_an_unreadable_slot_aside(rig):
    w = flat_world(seed=35, unreadable_items=["minecraft:diorite"])
    give(w, ("minecraft:diorite", 5), ("minecraft:iron_ore", 3), ("minecraft:coal", 1))
    set_block(w, FURNACE.x, FURNACE.y, FURNACE.z, "minecraft:furnace")
    r = await rig(w)
    res = await r.m.gui.open_block(FURNACE, (ScreenType.FURNACE,))
    assert res.ok, res
    res = await r.m.gui.smelt("minecraft:iron_ore", 3, "minecraft:coal", 1)
    assert res.ok, res
    assert res.data["unknown_positions"] == ["hotbar[0]"] and res.data["taken"] == 3
    assert w.player.inventory.count("minecraft:iron_ingot") == 3


async def test_smelting_input_hidden_in_the_unreadable_slot_fails_by_name(rig):
    w = flat_world(seed=36, unreadable_items=["minecraft:iron_ore"])
    give(w, ("minecraft:iron_ore", 3), ("minecraft:coal", 1))
    set_block(w, FURNACE.x, FURNACE.y, FURNACE.z, "minecraft:furnace")
    r = await rig(w)
    res = await r.m.gui.open_block(FURNACE, (ScreenType.FURNACE,))
    assert res.ok, res
    res = await r.m.gui.smelt("minecraft:iron_ore", 3, "minecraft:coal", 1)
    assert not res.ok and res.reason == "motor.screen_unreadable", res
    assert res.data["unknown_positions"] == ["hotbar[0]"] and "0 in the readable slots" in res.detail
