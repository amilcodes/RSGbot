"""Safety cuts 2026-10-09, item 4 at skill level: craft_kit no longer stops on one unrelated UNKNOWN inventory slot
(its inventory read failed motor.screen_unreadable before any planning; overnight F1 held granite outside the icon
vocabulary). It plans on lower-bound counts and each craft is verified by its result."""

from rsg.bodies.sim.testkit import flat_world, give
from rsg.core.outcome import OutcomeStatus
from rsg.skills.overworld import CRAFT_KIT


async def test_craft_kit_crafts_around_an_unreadable_slot(make_harness, run_skill):
    w = flat_world(seed=44, unreadable_items=["minecraft:granite"])
    give(w, ("minecraft:granite", 8), ("minecraft:oak_log", 4))
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, CRAFT_KIT, {"items": {"minecraft:wooden_pickaxe": 1}, "gather": False})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:wooden_pickaxe") == 1
    assert w.player.inventory.count("minecraft:granite") == 8
