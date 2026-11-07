"""Items and GUI screens on SimBody: select, use, throw, eat, full inventory read, craft,
smelt, chests and set_fov. Every success is confirmed from the HUD or the screen read."""

import pytest

from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import chest, flat_world, give, set_block
from rsg.core.clock import PauseReason, PauseVariant
from rsg.core.errors import NotConfigured
from rsg.core.evidence import EvidenceKind
from rsg.core.observation import Observation, Reading, ScreenType
from rsg.core.outcome import OutcomeStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.core.skill import run_skill_call
from rsg.core.units import BlockPos, Dimension
from rsg.motor import FOV_EXTRA_KEY
from rsg.motor.skills import MOTOR_SKILLS


def skill(name):
    return next(s for s in MOTOR_SKILLS if s.spec.name == name)


def filler(w, n=9):
    for _ in range(n):
        give(w, ("minecraft:dirt", 1))


async def test_select_from_the_hotbar_and_from_the_main_inventory(rig):
    w = flat_world(seed=1)
    filler(w)  # hotbar full of dirt
    give(w, ("minecraft:cobblestone", 20), ("minecraft:stone_axe", 1))
    r = await rig(w)
    res = await r.m.items.select("minecraft:dirt")
    assert res.ok and res.data["slot"] == 0
    res = await r.m.items.select("minecraft:stone_axe")
    assert res.ok, res
    assert w.player.inventory.held.item == "minecraft:stone_axe"
    assert w.player.window is None  # the inventory screen was closed again
    assert w.player.inventory.count("minecraft:dirt") == 9  # the swapped stack went back
    res = await r.m.items.select("minecraft:bow")
    assert not res.ok and res.reason == "motor.item_missing"
    res = await r.m.items.select("minecraft:iron_sword")
    assert not res.ok and res.reason == "motor.refused_sword"


async def test_use_with_expected_count_and_unverified_use(rig):
    w = flat_world(seed=1)
    give(w, ("minecraft:cobblestone", 5))
    r = await rig(w)
    from rsg.core.units import Facing

    await r.m.aim.look_to(Facing(0, 60))
    res = await r.m.items.use(1, expect_count_delta=-1)
    assert res.ok and res.verified
    res = await r.m.items.use(1)
    assert res.ok and not res.verified
    assert res.to_outcome(r.ctx.call).status is OutcomeStatus.UNVERIFIED


async def test_throw_snowball_and_pearl_refusal_in_the_end(rig):
    w = flat_world(seed=2)
    give(w, ("minecraft:snowball", 3))
    r = await rig(w)
    res = await r.m.items.throw("minecraft:snowball")
    assert res.ok and res.data["after"] == 2 and res.deltas[0].delta == -1
    w2 = flat_world(seed=2, dim=Dimension.END, floor="minecraft:end_stone")
    give(w2, ("minecraft:ender_pearl", 3))
    r2 = await rig(w2)
    res = await r2.m.items.throw("minecraft:ender_pearl")
    assert not res.ok and res.reason == "motor.refused_pearl_in_end"
    assert w2.player.inventory.count("minecraft:ender_pearl") == 3
    # a throw whose landing the caller knows is over ground (pearl_in, pearl_down) passes allow_end
    w3 = flat_world(seed=2, dim=Dimension.END, floor="minecraft:end_stone")
    give(w3, ("minecraft:ender_pearl", 3))
    r3 = await rig(w3)
    res = await r3.m.items.throw("minecraft:ender_pearl", allow_end=True)
    assert res.ok and res.data["after"] == 2, res


async def test_eat_until_full_with_the_food_table(rig):
    w = flat_world(seed=3)
    give(w, ("minecraft:bread", 4), ("minecraft:rotten_flesh", 4))
    w.player.hunger = 9
    r = await rig(w)
    res = await r.m.items.eat()
    assert res.ok, res
    assert w.player.hunger >= 19
    assert set(res.data["eaten"]) == {"minecraft:bread"}  # rotten flesh is risky: never chosen
    assert w.player.inventory.count("minecraft:rotten_flesh") == 4
    assert all(e.kind is EvidenceKind.HUD_CHANGE for e in res.evidence)
    res = await r.m.items.eat()
    assert not res.ok and res.reason == "motor.not_hungry"


async def test_eat_without_food_facts_is_not_configured(rig):
    w = flat_world(seed=3)
    give(w, ("minecraft:bread", 4))
    w.player.hunger = 9
    r = await rig(w, knowledge=False)
    with pytest.raises(NotConfigured):
        await r.m.items.eat()
    out = await run_skill_call(skill("motor.eat"), r.ctx)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.not_configured"
    # an explicit food and target needs no table
    w.player.hunger = 9
    r2 = await rig(w, knowledge=False)
    res = await r2.m.items.eat(food="minecraft:bread", until_hunger=14)
    assert res.ok and w.player.hunger >= 14


async def test_read_full_inventory_hands_the_worldmodel_a_full_read(rig):
    w = flat_world(seed=4)
    give(w, ("minecraft:iron_ingot", 7), ("minecraft:cobblestone", 70))
    r = await rig(w, inventory_mode="observed")
    assert not r.h.views.latest().inventory.known
    res = await r.m.gui.read_full_inventory()
    assert res.ok, res
    assert res.data["counts"] == {"minecraft:iron_ingot": 7, "minecraft:cobblestone": 70}
    assert res.evidence[0].kind is EvidenceKind.INVENTORY_READ
    view = r.h.views.latest()
    assert view.inventory.known and view.inventory.count("minecraft:iron_ingot") == 7
    assert w.player.window is None


async def test_craft_by_recipe_book_and_by_hand(rig):
    w = flat_world(seed=5)
    give(w, ("minecraft:oak_log", 3), ("minecraft:iron_ingot", 4), ("minecraft:stick", 2), ("minecraft:cobblestone", 3), ("minecraft:flint", 1))
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:oak_planks", 4)
    assert res.ok and res.data["made_by"] == "recipe_book", res
    res = await r.m.gui.craft("minecraft:flint_and_steel", 1, use_recipe_book=False)
    assert res.ok and res.data["made_by"] == "manual", res
    assert w.player.inventory.count("minecraft:flint_and_steel") == 1
    res = await r.m.gui.craft("minecraft:bucket")
    assert not res.ok and res.reason == "motor.screen_not_open"  # a 3x3 recipe needs the table
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CRAFTING_TABLE,))
    assert res.ok, res
    res = await r.m.gui.craft("minecraft:stone_axe", use_recipe_book=False)
    assert res.ok and res.data["made_by"] == "manual", res
    res = await r.m.gui.craft("minecraft:diamond_sword")
    assert not res.ok and res.reason == "motor.refused_sword"
    res = await r.m.gui.craft("minecraft:golden_boots", use_recipe_book=False)
    assert not res.ok and res.reason == "motor.missing_ingredients"
    await r.m.gui.close()
    inv = w.player.inventory
    assert inv.count("minecraft:stone_axe") == 1 and inv.count("minecraft:oak_planks") == 4


async def test_smelt_and_chests(rig):
    w = flat_world(seed=6)
    give(w, ("minecraft:iron_ore", 3), ("minecraft:coal", 1), ("minecraft:ender_pearl", 5))
    set_block(w, 0, 70, 2, "minecraft:furnace")
    chest(w, 2, 70, 2, [SimStack("minecraft:gold_ingot", 12)])
    r = await rig(w)
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.FURNACE,))
    assert res.ok, res
    res = await r.m.gui.smelt("minecraft:iron_ore", 3, "minecraft:coal", 1)
    assert res.ok, res
    assert w.player.inventory.count("minecraft:iron_ingot") == 3
    assert res.deltas[0].item == "minecraft:iron_ingot" and res.deltas[0].delta == 3
    await r.m.gui.close()
    res = await r.m.gui.open_block(BlockPos(2, 70, 2), (ScreenType.CHEST_SMALL,))
    assert res.ok, res
    res = await r.m.gui.chest_take("minecraft:gold_ingot", 5)
    assert res.ok and res.data["moved"] == 5
    res = await r.m.gui.chest_put("minecraft:ender_pearl", 2)
    assert res.ok and res.data["moved"] == 2
    res = await r.m.gui.chest_put("minecraft:blaze_rod")
    assert not res.ok
    await r.m.gui.close()
    inv = w.player.inventory
    assert inv.count("minecraft:gold_ingot") == 5 and inv.count("minecraft:ender_pearl") == 3


async def test_chests_in_the_nether_are_guarded(rig):
    w = flat_world(seed=7, dim=Dimension.NETHER, floor="minecraft:netherrack")
    chest(w, 0, 70, 2, [SimStack("minecraft:gold_ingot", 3)])
    r = await rig(w)
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CHEST_SMALL,))
    assert not res.ok and res.reason == "motor.refused_guarded_block"
    assert w.player.window is None
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CHEST_SMALL,), allow_guarded=True)
    assert res.ok


async def test_gui_primitives_need_their_screen(rig):
    r = await rig(flat_world(seed=8))
    res = await r.m.gui.smelt("minecraft:iron_ore", 1, "minecraft:coal", 1)
    assert not res.ok and res.reason == "motor.wrong_screen"
    res = await r.m.gui.chest_put("minecraft:dirt")
    assert not res.ok and res.reason == "motor.wrong_screen"


async def test_set_fov_through_the_options_menu(rig):
    w = flat_world(seed=9)
    r = await rig(w)
    res = await r.m.settings.set_fov(30)
    assert res.ok and not res.verified and res.data["fov_verified"] is False
    assert w.client.fov == 30.0  # truth: the slider moved
    assert not r.h.clock.paused and r.h.clock.pause_count == 1
    assert res.to_outcome(r.ctx.call).status is OutcomeStatus.UNVERIFIED


async def test_set_fov_verified_when_perception_publishes_it(rig):
    w = flat_world(seed=9)
    r = await rig(w)
    body = r.ctx.body
    orig = body.capture

    async def capture():
        obs = await orig()
        fov = Reading.ok(w.client.fov, provenance=Provenance.SIM, stamp=obs.stamp, source="perception.settings")
        return Observation(frame_id=obs.frame_id, stamp=obs.stamp, body_kind=obs.body_kind, readings=obs.readings, extras={FOV_EXTRA_KEY: fov})

    body.capture = capture
    res = await r.m.settings.set_fov(40)
    assert res.ok and res.verified and res.data["fov_verified"]


async def test_set_fov_refusals(rig):
    r = await rig(flat_world(seed=9), tier=TimingTier.REALTIME)
    res = await r.m.settings.set_fov(30)
    assert not res.ok and res.reason == "motor.realtime_no_menu"
    r2 = await rig(flat_world(seed=9))
    r2.h.pause.variant = PauseVariant.F3_ESC
    # F3+Esc preferred (practice profile): the FOV switch takes its own pause WITH the Esc menu
    res = await r2.m.settings.set_fov(30)
    assert res.ok and r2.world.client.fov == 30.0
    assert r2.h.pause.accountant.records[-1].variant is PauseVariant.ESC_MENU and r2.h.pause.variant is PauseVariant.F3_ESC
    # ... but an F3+Esc pause another owner holds has no menu
    await r2.h.pause.pause(PauseReason.OPERATOR)
    res = await r2.m.settings.set_fov(110)
    assert not res.ok and res.reason == "motor.menu_unavailable"
    await r2.h.pause.resume()
    res = await r2.m.settings.set_fov(10)  # the slider range comes from the options.fov_range fact
    assert not res.ok and res.reason == "motor.fov_out_of_range"


async def test_craft_opens_a_closed_recipe_book_first(rig):
    """Regression (live PixelBody run 2026-10-06): the recipe book starts closed on a real client
    and PixelBody.recipe_book_craft refuses a closed book (pixel.recipe_book_closed), so every
    craft fell back to manual placement. craft() now clicks inventory.recipe_book_toggle first."""
    from rsg.core.body import PrimitiveResult

    w = flat_world(seed=5)
    give(w, ("minecraft:oak_log", 2))
    r = await rig(w)
    assert w.client.recipe_book_open is False
    raw = r.h.body
    orig = raw.recipe_book_craft

    async def pixel_like(item_id, count=1):
        if not w.client.recipe_book_open:
            return PrimitiveResult.failure("pixel.recipe_book_closed")
        return await orig(item_id, count)

    raw.recipe_book_craft = pixel_like
    res = await r.m.gui.craft("minecraft:oak_planks", 4)
    assert res.ok and res.data["made_by"] == "recipe_book", res
    assert w.client.recipe_book_open is True
    assert w.player.inventory.count("minecraft:oak_planks") == 4


async def test_a_book_shortfall_on_the_crafting_table_keeps_the_table_open(rig):
    """Regression (live PixelBody run 2026-10-06): when the recipe book made too few items on a
    crafting table, craft() closed the table and re-read a 2x2 inventory, so the manual fallback
    failed with 'needs a 3x3 grid' instead of working on (or reporting) the table's grid."""
    w = flat_world(seed=5)
    give(w, ("minecraft:oak_planks", 2), ("minecraft:stick", 2))  # one plank short of a wooden pickaxe
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    r = await rig(w)
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CRAFTING_TABLE,))
    assert res.ok, res
    res = await r.m.gui.craft("minecraft:wooden_pickaxe", 1)
    assert not res.ok and res.reason == "motor.missing_ingredients", res
    s = await r.mc.snap()
    assert s.screen_type is ScreenType.CRAFTING_TABLE
    await r.m.gui.close()  # the grid's planks go back to the inventory
    assert w.player.inventory.count("minecraft:oak_planks") == 2


@pytest.mark.parametrize("seed", [5, 6, 7])
async def test_open_block_accepts_the_targeted_block_when_the_fine_aim_does_not_settle(rig, seed):
    """Opening needs the F3 targeted block, not a 0.3 degree face-centre aim (live S1 2026-10-07:
    craft_kit failed 5x with ``motor.aim_not_converged`` while the crosshair was on the table)."""
    from rsg.motor.context import MotorConfig

    w = flat_world(seed=seed, look_noise_deg=3.0)
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    r = await rig(w, config=MotorConfig(aim_max_steps=1))
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CRAFTING_TABLE,))
    assert res.ok, res


async def test_read_full_inventory_closes_the_screen_it_opened_when_cancelled(rig):
    # live C1 2026-10-07: commander.reread was cancelled (supervisor interrupt) while the read waited for the
    # next view; the inventory stayed open and every later skill failed perception_unknown behind it
    import asyncio

    w = flat_world(seed=4)
    give(w, ("minecraft:cobblestone", 3))
    r = await rig(w, inventory_mode="observed")

    async def cancelled(*_a, **_k):
        assert w.player.window is not None  # the inventory is open at this point
        raise asyncio.CancelledError

    r.h.views.next_view = cancelled
    with pytest.raises(asyncio.CancelledError):
        await r.m.gui.read_full_inventory()
    assert w.player.window is None


async def test_gold_ingots_from_mined_nuggets_at_a_crafting_table(rig):
    """2026-10-17 (the user): mine nether gold ore, craft the nuggets into ingots, barter. Gold ingots have two recipes;
    the one whose inputs the slots hold is used (nine nuggets on a 3x3 grid, not a gold block)."""
    w = flat_world(seed=6)
    give(w, ("minecraft:gold_nugget", 27))
    set_block(w, 0, 70, 2, "minecraft:crafting_table")
    r = await rig(w)
    res = await r.m.gui.craft("minecraft:gold_ingot", 1, use_recipe_book=False)
    assert not res.ok and res.reason == "motor.screen_not_open"  # nine nuggets need the 3x3 grid
    await r.m.gui.close()
    res = await r.m.gui.open_block(BlockPos(0, 70, 2), (ScreenType.CRAFTING_TABLE,))
    assert res.ok, res
    res = await r.m.gui.craft("minecraft:gold_ingot", 1, use_recipe_book=False)
    assert res.ok and res.data["made_by"] == "manual", res
    res = await r.m.gui.craft("minecraft:gold_ingot", 2)
    assert res.ok, res
    await r.m.gui.close()
    inv = w.player.inventory
    assert inv.count("minecraft:gold_ingot") == 3 and inv.count("minecraft:gold_nugget") == 0
