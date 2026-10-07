"""Inventory, window slot numbering and clicks, crafting (grid and recipe book), smelting."""

import pytest

from rsg.bodies.sim.inventory import PlayerInventory, SimStack, Window
from rsg.bodies.sim.testkit import flat_world, give, set_block
from rsg.core.units import Dimension


@pytest.fixture()
def w():
    return flat_world(1)


def test_add_fills_partial_stacks_then_hotbar_then_main(w):
    inv = w.player.inventory
    assert inv.add(SimStack("minecraft:cobblestone", 100)) == 0
    assert inv.main[0].count == 64 and inv.main[1].count == 36
    assert inv.add(SimStack("minecraft:ender_pearl", 20)) == 0
    assert inv.main[2].count == 16 and inv.main[3].count == 4  # pearls stack to 16
    assert inv.add(SimStack("minecraft:stone_axe", 1)) == 0 and inv.main[4].item == "minecraft:stone_axe"
    assert inv.count("minecraft:cobblestone") == 100
    assert inv.remove("minecraft:cobblestone", 70) == 70 and inv.count("minecraft:cobblestone") == 30


def test_inventory_window_uses_protocol_slot_ids(w):
    give(w, ("minecraft:cobblestone", 10), ("minecraft:golden_boots", 1))
    w.action_open_inventory()
    win = w.player.window
    assert win.kind == "inventory" and sorted(win.refs) == list(range(46))
    assert win.peek(36).item == "minecraft:cobblestone"  # hotbar slot 0 -> window 36
    # shift-click boots from the hotbar equips them
    w.action_gui_click(37, False, True)
    assert w.player.inventory.armor["feet"].item == "minecraft:golden_boots"
    assert win.peek(8).item == "minecraft:golden_boots"


def test_left_right_clicks_pickup_place_split_and_drop(w):
    give(w, ("minecraft:cobblestone", 10))
    w.action_open_inventory()
    w.action_gui_click(36, True, False)  # right: pick up half
    assert w.player.inventory.cursor.count == 5 and w.player.window.peek(36).count == 5
    w.action_gui_click(9, True, False)  # right on empty: place one
    assert w.player.window.peek(9).count == 1 and w.player.inventory.cursor.count == 4
    w.action_gui_click(9, False, False)  # left on same kind: merge all
    assert w.player.window.peek(9).count == 5 and w.player.inventory.cursor is None
    w.action_gui_click(9, False, False)
    w.action_gui_click(-999, False, False)  # drop the cursor outside the window
    assert w.player.inventory.count("minecraft:cobblestone") == 5
    assert w.action_gui_click(99, False, False) == "sim.bad_slot"
    w.action_close_screen()
    assert w.action_gui_click(9, False, False) == "sim.no_screen"


def test_manual_grid_crafting_and_shift_output(w):
    give(w, ("minecraft:oak_log", 2))
    w.action_open_inventory()
    w.action_gui_click(36, False, False)  # pick up logs
    w.action_gui_click(1, True, False)  # one log into the 2x2 grid
    w.action_gui_click(36, False, False)  # put the rest back
    assert w.player.window.peek(0).item == "minecraft:oak_planks" and w.player.window.peek(0).count == 4
    w.action_gui_click(0, False, True)
    assert w.player.inventory.count("minecraft:oak_planks") == 4
    # sticks: planks above planks (shaped, any planks via tag)
    w.action_gui_click(36 if w.player.inventory.main[0].item == "minecraft:oak_planks" else 37, False, False)
    w.action_gui_click(1, True, False)
    w.action_gui_click(3, True, False)
    assert w.player.window.peek(0).item == "minecraft:stick"
    w.action_close_screen()  # 1.16.1: grid items return to the inventory, the cursor stack is THROWN
    assert w.player.inventory.count("minecraft:oak_planks") == 2 and w.player.inventory.count("minecraft:oak_log") == 1
    thrown = [e for e in w.entities.values() if e.kind == "item" and not e.removed and e.stack.item == "minecraft:oak_planks"]
    assert len(thrown) == 1 and thrown[0].stack.count == 2


def test_closing_a_screen_throws_the_cursor_stack(w):
    give(w, ("minecraft:ender_pearl", 12))
    w.action_open_inventory()
    w.action_gui_click(36, False, False)  # pick the pearls up onto the cursor
    assert w.player.inventory.cursor.count == 12
    w.action_close_screen()
    assert w.player.inventory.cursor is None and w.player.inventory.count("minecraft:ender_pearl") == 0
    items = [e for e in w.entities.values() if e.kind == "item" and not e.removed]
    assert len(items) == 1 and items[0].stack.item == "minecraft:ender_pearl" and items[0].stack.count == 12
    assert w.events("item_dropped")[-1].data["count"] == 12


def test_recipe_book_respects_grid_size_and_tags(w):
    give(w, ("minecraft:birch_log", 2), ("minecraft:cobblestone", 3))
    w.action_open_inventory()
    w.action_recipe_book_craft("minecraft:birch_planks", 8)
    w.action_recipe_book_craft("minecraft:stick", 4)
    w.action_recipe_book_craft("minecraft:stone_pickaxe", 1)  # needs 3x3: refused in the 2x2 grid
    assert w.player.inventory.count("minecraft:stone_pickaxe") == 0
    w.action_close_screen()
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    assert w.player.window.kind == "crafting_table"
    w.action_recipe_book_craft("minecraft:stone_pickaxe", 1)
    assert w.player.inventory.count("minecraft:stone_pickaxe") == 1
    assert w.player.inventory.count("minecraft:cobblestone") == 0


def test_open_crafting_table_screen_shows_the_recipe_book_result(w):
    """Regression (DEBT P0-2, 2026-10-07): the recipe book replaced the inventory's slot list, so an
    open crafting table kept showing the inventory before the craft; the motor (which no longer
    re-opens a table, live 2026-10-06) fell back to a manual craft with the wrong recipe
    (``nether.gold_boots`` from ore: "no gold_block for gold_ingot")."""
    from rsg.bodies.sim.perception import screen_state

    give(w, ("minecraft:gold_nugget", 38))
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    assert w.player.window.kind == "crafting_table"
    w.action_recipe_book_craft("minecraft:gold_ingot", 4)
    shown = {}
    for sid, slot in screen_state(w).slots.items():
        if slot.stack is not None:
            shown[slot.stack.item] = shown.get(slot.stack.item, 0) + slot.stack.count
    assert shown.get("minecraft:gold_ingot") == 4 and shown.get("minecraft:gold_nugget") == 2, shown


def test_kit_recipes_cost_eight_iron(w):
    give(w, ("minecraft:iron_ingot", 8), ("minecraft:flint", 1), ("minecraft:oak_planks", 20), ("minecraft:stick", 4))
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    for item in ("minecraft:bucket", "minecraft:flint_and_steel", "minecraft:iron_pickaxe", "minecraft:shield"):
        w.action_recipe_book_craft(item, 1)
        assert w.player.inventory.count(item) == 1, item
    assert w.player.inventory.count("minecraft:iron_ingot") == 8 - int(w.rules.num("kit.iron_ingots"))


def test_bed_and_eye_recipes(w):
    give(w, ("minecraft:string", 12), ("minecraft:oak_planks", 3), ("minecraft:ender_pearl", 2), ("minecraft:blaze_rod", 1))
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    w.action_recipe_book_craft("minecraft:white_wool", 3)
    w.action_recipe_book_craft("minecraft:white_bed", 1)
    w.action_recipe_book_craft("minecraft:blaze_powder", 2)
    w.action_recipe_book_craft("minecraft:ender_eye", 2)
    inv = w.player.inventory
    assert inv.count("minecraft:white_bed") == 1 and inv.count("minecraft:ender_eye") == 2 and inv.count("minecraft:ender_pearl") == 0


def test_furnace_smelts_one_item_per_fact_seconds(w):
    give(w, ("minecraft:iron_ore", 3), ("minecraft:coal", 1))
    set_block(w, 0, 70, 2, "minecraft:furnace")
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    win = w.player.window
    assert win.kind == "furnace" and sorted(win.refs) == list(range(39))
    w.action_gui_click(30, False, True)  # shift ore -> input
    w.action_gui_click(31, False, True)  # shift coal -> fuel
    assert win.peek(0).item == "minecraft:iron_ore" and win.peek(1).item == "minecraft:coal"
    w.run(w.rules.smelt_ticks * 3 - 1)
    assert win.peek(2).count == 2
    w.run(2)
    assert win.peek(2).count == 3 and win.peek(0) is None
    w.action_gui_click(2, False, True)
    w.action_gui_click(2, False, False)
    assert w.player.inventory.count("minecraft:iron_ingot") + (w.player.inventory.cursor.count if w.player.inventory.cursor else 0) == 3


def test_chest_window_and_quick_move(w):
    from rsg.bodies.sim.testkit import chest

    chest(w, 0, 70, 2, [SimStack("minecraft:bread", 5), SimStack("minecraft:iron_ingot", 3)])
    w.player.yaw, w.player.pitch = 0.0, 30.0
    w.press_use()
    w.release_use()
    win = w.player.window
    assert win.kind == "chest_small" and sorted(win.refs) == list(range(63))
    for sid in range(27):
        if win.peek(sid):
            w.action_gui_click(sid, False, True)
    assert w.player.inventory.count("minecraft:bread") == 5 and w.player.inventory.count("minecraft:iron_ingot") == 3
    assert w.player.inventory.main[8] is not None  # vanilla quick-move fills from the last hotbar slot
    w.action_gui_click(62, False, True)
    assert sum(s.count for s in w.store(Dimension.OVERWORLD).entity_at(0, 70, 2).data["slots"] if s) > 0
