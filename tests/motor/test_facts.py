"""MotorFacts: the module's fact table loads lint-clean and the run's FactBase wins."""

import pytest

from rsg.core.errors import FactNotFound
from rsg.core.knowledge import Fact, FactBase, FactStatus
from rsg.motor.facts import MOTOR_FACTS_PATH, MotorFacts, load_motor_facts


def _fact(fid, value, status="cited", **kw):
    return Fact(id=fid, title=fid, value=value, version="1.16.1", source_url="https://example.org/x", status=FactStatus(status), **kw)


def test_motor_table_is_lint_clean_and_pinned():
    fb = FactBase.load([MOTOR_FACTS_PATH])
    for fid in fb.ids():
        f = fb.get(fid)
        assert f.version == "1.16.1" and f.source_url.startswith("http")
    assert "player.eye_height" in fb and "motor.gui.slot_layout" in fb and "motor.recipe_patterns" in fb


def test_no_id_collides_with_core_facts():
    core = FactBase.load_core()
    assert not set(load_motor_facts().ids()) & set(core.ids())


def test_run_factbase_wins_over_the_local_table():
    run = FactBase([_fact("player.block_reach", 5.0)])
    mf = MotorFacts(run)
    assert mf.block_reach == 5.0
    assert mf.eye_height == pytest.approx(1.62)  # from the local table
    assert "player.block_reach" in mf.used_ids


def test_conservative_values_are_used_for_untested_facts():
    run = FactBase([_fact("player.block_reach", 5.0, status="untested", conservative_value=4.0, safety_relevant=True)])
    assert MotorFacts(run).block_reach == 4.0


def test_core_facts_resolve_through_the_run_factbase():
    mf = MotorFacts(FactBase.load_core())
    fuse = mf.creeper_fuse()
    assert fuse["cancel_blocks"] == 7 and fuse["fuse_s"] == 1.5
    assert mf.smelt_seconds == 10
    assert mf.shield_raise_ticks == 5
    assert mf.lethal_fall_blocks == 23.5


def test_missing_ids_fail_loudly():
    mf = MotorFacts(FactBase([]))
    with pytest.raises(FactNotFound):
        mf.value("player.nonexistent")
    with pytest.raises(FactNotFound):
        mf.creeper_fuse()  # a core fact, absent from an empty run FactBase


def test_player_geometry_and_speeds():
    mf = MotorFacts(None)
    assert mf.sneak_eye_height < mf.eye_height
    assert mf.eye_height_for(True) == mf.sneak_eye_height
    assert mf.player_width == 0.6 and mf.player_height == 1.8
    assert mf.speed_bps("sneak") < mf.speed_bps("walk") < mf.speed_bps("sprint")
    assert mf.use_ticks("eat") == 32
    assert mf.f3_target_range == 20 and mf.facing_precision == 0.1


def test_slot_layouts():
    mf = MotorFacts(None)
    inv = mf.slot_layout("inventory")
    assert inv is not None and inv.grid_width == 2
    assert inv.hotbar_slot_id(0) == 36 and inv.hotbar_slot_id(8) == 44 and inv.hotbar_slot_id(9) is None
    assert inv.grid_cell(1, 1) == 4 and inv.grid_cell(2, 0) is None
    assert inv.section_of(20) == "main" and inv.section_of(45) == "offhand"
    assert inv.player_ids()[:9] == list(range(36, 45))
    table = mf.slot_layout("crafting_table")
    assert table.grid_cell(2, 2) == 9 and table.hotbar_slot_id(0) == 37
    furnace = mf.slot_layout("furnace")
    assert furnace.ids("input", "fuel", "output") == [0, 1, 2]
    chest = mf.slot_layout("chest_small")
    assert chest.ids("container") == list(range(27)) and chest.hotbar_slot_id(8) == 62
    assert mf.slot_layout("title") is None


def test_recipes_cover_the_route_kit_and_tags_resolve():
    mf = MotorFacts(None)
    for item in ("minecraft:crafting_table", "minecraft:stick", "minecraft:stone_pickaxe", "minecraft:iron_pickaxe", "minecraft:bucket", "minecraft:flint_and_steel", "minecraft:shield", "minecraft:stone_axe", "minecraft:oak_boat", "minecraft:white_bed", "minecraft:furnace", "minecraft:blaze_powder", "minecraft:ender_eye", "minecraft:golden_boots", "minecraft:chest"):
        r = mf.recipe(item)
        assert r is not None, item
        refs = list(r.get("shapeless", [])) + list(dict(r.get("key", {})).values())
        for ref in refs:
            assert mf.tag_members(ref), f"{item}: {ref} resolves to nothing"
    assert mf.recipe("minecraft:diamond_sword") is None
    assert "minecraft:cobblestone" in mf.tag_members("#stone_tool_materials")
    assert mf.tag_members("minecraft:stick") == ("minecraft:stick",)
    assert mf.tag_members("#no_such_tag") == ()


def test_recipe_counts_agree_with_the_knowledge_import(full_facts):
    mf = MotorFacts(None)
    table = mf.value("motor.recipe_patterns")
    checked = 0
    for item, rec in table.items():
        fid = "recipe." + item.split(":", 1)[1]
        if fid not in full_facts:
            continue
        imported = full_facts.value(fid).value
        if imported.get("result") != item or not str(imported.get("kind", "")).startswith("crafting"):
            continue
        assert imported["count"] == rec["count"], item
        if "pattern" in rec:
            assert imported["kind"] == "crafting_shaped", item
            needs_table = max(len(rec["pattern"]), max(len(r) for r in rec["pattern"])) > 2
            assert (imported["grid"] == 3) == needs_table, item
        else:
            assert imported["kind"] == "crafting_shapeless", item
        checked += 1
    assert checked >= 15


def test_block_lists():
    mf = MotorFacts(None)
    assert mf.is_falling_block("minecraft:gravel") and not mf.is_falling_block("minecraft:stone")
    assert mf.is_unbreakable("minecraft:bedrock") and mf.is_unbreakable("minecraft:obsidian")
    assert mf.is_piglin_guarded("minecraft:gold_block") and mf.is_piglin_guarded("minecraft:red_shulker_box")
    assert not mf.is_piglin_guarded("minecraft:netherrack") and not mf.is_piglin_guarded(None)
    assert mf.is_flammable("minecraft:oak_planks") and mf.is_flammable("minecraft:white_wool")
    assert not mf.is_flammable("minecraft:crimson_planks") and not mf.is_flammable("minecraft:cobblestone")
