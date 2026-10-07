"""Game numbers come from facts (conservative values in force), tuning from the configs."""

import pytest

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.skills.overworld.config import OverworldConfig, PortalConfig
from rsg.skills.overworld.facts import FieldFacts, load_field_facts
from rsg.skills.overworld.testing import with_validated


def test_module_fact_table_loads_and_is_schema_valid():
    fb = load_field_facts()
    assert {"fluid.water_flow_interval_ticks", "fluid.water_flow_range_blocks", "map.treasure_blocks_per_pixel", "golem.height", "portal.min_interior", "block.preferred_tool"} <= set(fb.ids())


def test_conservative_values_are_in_force():
    # without validation overlays (data/validation_results/ gained live overlays on 2026-10-06,
    # e.g. V13 validated height 3; test_a_validated_overlay_wins covers that path)
    from rsg.knowledge.facts import load_fact_base

    ff = FieldFacts(load_fact_base(include_overlays=False))
    assert ff.golem_safe_height == 4  # V13 untested: the conservative 4, not the cited 3
    assert ff.used_conservative("golem.safe_pillar_height")
    assert ff.cast_time_box_ticks == 180 * 20  # V01 untested: the 180 s box
    assert ff.recast_on_cobble is True
    assert ff.golem_cannot_attack_above == 2.75
    assert ff.treasure_offset == (9, 9)
    assert ff.chunk_line_in_chunk is True
    assert ff.iron_y_max == 63 and ff.cave_lava_y_max == 10
    assert ff.frame_obsidian == 10 and ff.portal_interior == (2, 3)
    iw, ih = ff.portal_interior
    assert 2 * (iw + ih) == ff.frame_obsidian
    assert ff.kit_iron == 8 and ff.food_hour_points == 245
    assert ff.smelt_ticks == 200
    assert ff.axe_cooldown_ticks == 25
    assert ff.water_flow_interval_ticks == 5 and ff.water_flow_range == 7
    assert ff.enderman_height == 2.9
    assert ff.iron_7plus("buried_treasure") == 0.74 and ff.iron_7plus("nope") is None
    assert ff.ruined_portal_odds()["flint_and_steel_or_fire_charge"] == 0.73


def test_a_validated_overlay_wins(full_facts):
    ff = FieldFacts(with_validated(full_facts, "golem.safe_pillar_height", 3, "V13"))
    assert ff.golem_safe_height == 3 and not ff.used_conservative("golem.safe_pillar_height")
    ff2 = FieldFacts(with_validated(full_facts, "portal.bucket_cast_order", {"lava_trips": 10, "water_placements": 4, "seconds": [60, 120]}, "V01"))
    assert ff2.cast_time_box_ticks == 120 * 20


def test_missing_fact_is_not_configured():
    ff = FieldFacts(FactBase([]))
    with pytest.raises(NotConfigured):
        _ = ff.golem_safe_height
    with pytest.raises(NotConfigured):
        _ = ff.kit_iron
    # module-table facts still resolve without the run's fact base
    assert ff.water_flow_interval_ticks == 5


def test_tool_kind(full_facts):
    ff = FieldFacts(full_facts)
    assert ff.tool_kind("minecraft:iron_ore") == "pickaxe"
    assert ff.tool_kind("minecraft:oak_log") == "axe"
    assert ff.tool_kind("minecraft:sand") == "shovel"
    assert ff.tool_kind("minecraft:hay_block") == "hoe"
    assert ff.tool_kind("minecraft:white_bed") is None and ff.tool_kind(None) is None


def test_portal_scaffold_never_burns():
    with pytest.raises(ValueError):
        PortalConfig(scaffold_blocks=("minecraft:oak_planks",))
    with pytest.raises(ValueError):
        PortalConfig(scaffold_blocks=())
    assert all("plank" not in b and "log" not in b for b in PortalConfig().scaffold_blocks)


def test_configs_from_extras():
    assert OverworldConfig.from_extras({}) == OverworldConfig()
    assert OverworldConfig.from_extras({"overworld_config": {"max_beds": 1}}).max_beds == 1
    pc = PortalConfig(recast_budget=1)
    assert PortalConfig.from_extras({"portal_config": pc}) is pc
    with pytest.raises(ValueError):
        OverworldConfig(survey_pitches=())
    with pytest.raises(ValueError):
        OverworldConfig(unknown=1)  # type: ignore[call-arg]


def test_weapons_are_axes_only():
    assert all(w.endswith("_axe") for w in OverworldConfig().weapons)
    assert not any("sword" in t for ts in OverworldConfig().tools_by_kind.values() for t in ts)


def test_beds_of_every_colour_and_golem_box(full_facts):
    ff = FieldFacts(full_facts)
    assert {"minecraft:white_bed", "minecraft:red_bed", "minecraft:black_bed"} <= set(ff.bed_ids)
    assert ff.golem_width == 1.4 and ff.golem_height == 2.7 and ff.golem_health == 100


def test_contact_water_window_from_facts():
    from types import SimpleNamespace

    from rsg.skills.portal.ops import water_window_ticks

    run = SimpleNamespace(pcfg=PortalConfig(), ff=SimpleNamespace(water_flow_interval_ticks=5))
    assert water_window_ticks(run) == 5 * (PortalConfig().reservoir_front_blocks - 1)
    run = SimpleNamespace(pcfg=PortalConfig(contact_water_max_ticks=8), ff=None)
    assert water_window_ticks(run) == 8
