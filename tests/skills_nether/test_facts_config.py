"""NetherFacts (run facts first, then the motor table, then the module table) and NetherConfig."""

import pytest

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase, lint_fact_dict
from rsg.skills.nether import NETHER_FACTS_PATH, NetherConfig, NetherFacts, load_nether_facts
from rsg.skills.nether.config import CONFIG_EXTRA_KEY


def test_module_fact_table_is_lint_clean():
    import yaml

    data = yaml.safe_load(NETHER_FACTS_PATH.read_text(encoding="utf-8"))
    assert data["version"] == "1.16.1"
    problems = [p for f in data["facts"] for p in lint_fact_dict(f)]
    assert problems == []
    fb = load_nether_facts()
    assert "spawner.spawn_volume" in fb


def test_nether_facts_values(full_facts):
    nf = NetherFacts(full_facts)
    assert nf.lava_sea_y == 32
    assert nf.region_size == 432
    assert nf.counter_threshold == 25.0  # untested V09: the conservative value
    assert nf.examine_ticks == 120
    assert nf.gold_anger_radius == 16.0
    assert nf.ingots_per_block == 9
    assert nf.nuggets_per_ingot == 9
    assert nf.boots_ingots == 4
    assert nf.boots_need_table and nf.nuggets_need_table
    assert nf.blaze_charge_ticks == 60
    assert nf.blaze_volley_ticks == 72
    assert nf.fire_res_blocks_fireball is True  # validated V04 (data/validation_results/V04.yaml: 0 HP over 3 volleys)
    assert nf.spawn_volume == (4.0, 1.0)
    assert nf.spawner_activation_radius == 16.0
    assert nf.blaze_melee_range == 2.0
    assert nf.axe_cooldown_ticks("minecraft:stone_axe") == 25
    # core fact axe.iron.cooldown_s = 1.11 s (1 / 0.9 attack speed; the run fact base wins over this
    # module's table): 22.2 ticks, rounded up to a full charge (never down)
    assert nf.axe_cooldown_ticks("minecraft:iron_axe") == 23
    assert nf.axe_cooldown_ticks(None) == 25
    assert nf.swings_to_kill(nf.blaze_health, "minecraft:stone_axe") == 3
    assert nf.mob_reach == 2.0  # untested: conservative
    assert nf.provoke_ticks == 5
    assert nf.chalice_gold_blocks == 16
    assert nf.rampart_count("stables") == 3 and nf.rampart_count("nope") is None
    assert set(nf.bastion_types) == {"bridge", "housing", "treasure", "stables"}
    assert nf.portal_frame_obsidian == 10
    assert "minecraft:netherrack" not in nf.fungus_soil
    assert nf.pie_is_tie_breaker_only
    assert {"spawner.spawn_volume", "nether.lava_sea_y"} <= nf.used_ids


def test_missing_fact_is_not_configured():
    nf = NetherFacts(FactBase([]), local=FactBase([]))
    with pytest.raises(NotConfigured):
        _ = nf.lava_sea_y
    assert not nf.has("nether.lava_sea_y")


def test_config_from_extras():
    assert NetherConfig.from_extras({}) == NetherConfig()
    c = NetherConfig.from_extras({CONFIG_EXTRA_KEY: {"batch_ingots": 8}})
    assert c.batch_ingots == 8
    m = NetherConfig(rod_target=8)
    assert NetherConfig.from_extras({CONFIG_EXTRA_KEY: m}) is m
    with pytest.raises(Exception):
        NetherConfig.from_extras({CONFIG_EXTRA_KEY: {"no_such_field": 1}})
    with pytest.raises(Exception):
        NetherConfig(bunker_window_gap=3)  # the gate policy allows 1-2 only
    assert "minecraft:netherrack" not in NetherConfig().booth_blocks
    assert not any("sword" in a for a in NetherConfig().axes)
