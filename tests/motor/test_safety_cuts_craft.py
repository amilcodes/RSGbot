"""Safety cuts 2026-10-09, item 4: crafting never fails on an unrelated UNKNOWN inventory slot.

The craft goes ahead when its inputs are confirmed in readable slots (unchanged: tests/motor/test_unreadable_slots.py)
and is verified by its result: a slot that turns unreadable after the click (the new result's icon, a hover
highlight) no longer fails a craft that consumed its inputs (it raised motor.screen_unreadable while counting).
A full inventory read may return lower-bound counts (``partial_ok``) so a planner does not stop on one unknown slot.
"""

from rsg.bodies.sim.testkit import flat_world, give


async def test_a_result_whose_slot_reads_unknown_is_verified_by_the_inputs_consumed(rig):
    w = flat_world(seed=41, unreadable_items=["minecraft:crafting_table"])
    give(w, ("minecraft:oak_planks", 4))
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:crafting_table", 1)
    assert res.ok, res
    assert res.data["after"] == res.data["before"] + 1 and res.data["unknown_positions"], res.data
    assert res.deltas and res.deltas[0].item == "minecraft:crafting_table" and res.deltas[0].delta == 1
    assert w.player.inventory.count("minecraft:crafting_table") == 1


async def test_nothing_made_is_still_a_failure(rig):
    w = flat_world(seed=42, unreadable_items=["minecraft:crafting_table"])
    give(w, ("minecraft:oak_planks", 2))  # not enough for a table: the inputs are not there
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:crafting_table", 1)
    assert not res.ok, res
    assert w.player.inventory.count("minecraft:crafting_table") == 0


async def test_a_full_read_with_an_unknown_slot_gives_lower_bounds_on_request(rig):
    w = flat_world(seed=43, unreadable_items=["minecraft:granite"])
    give(w, ("minecraft:granite", 8), ("minecraft:oak_log", 3))
    r = await rig(w)
    res = await r.m.gui.read_full_inventory()
    assert not res.ok and res.reason == "motor.screen_unreadable"  # the default stays strict
    res = await r.m.gui.read_full_inventory(partial_ok=True)
    assert res.ok, res
    assert res.data["complete"] is False and res.data["unknown_slots"]
    assert res.data["counts"].get("minecraft:oak_log") == 3 and "minecraft:granite" not in res.data["counts"]
