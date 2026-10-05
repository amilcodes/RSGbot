"""Game numbers come from facts (run FactBase, then the motor table, then the module table);
tuning comes from EndgameConfig; a missing fact is NotConfigured, never a literal."""

import pytest
from pydantic import ValidationError

from rsg.calculators.dragon import melee_hits_until_takeoff
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.units import Vec3
from rsg.skills.endgame import CONFIG_EXTRA_KEY, ENDGAME_FACTS_PATH, EndgameConfig, EndgameFacts, load_endgame_facts


@pytest.fixture(scope="module")
def ef(full_facts):
    return EndgameFacts(full_facts)


def test_module_table_loads_with_the_core_schema():
    fb = load_endgame_facts()
    assert ENDGAME_FACTS_PATH.exists()
    for fid in ("projectile.arrow", "projectile.snowball", "bow.power_formula", "bow.full_charge_ticks", "end_crystal.hitbox", "end_portal.frame_count", "end.exit_portal", "dragon.sitting_scan_box", "end.pillar_centres"):
        assert fid in fb, fid
        assert fb.get(fid).source_url.startswith("https://")


def test_eyes_and_strongholds(ef):
    assert ef.eye_target_offset == (8, 8)  # 1.16.1: the chunk centre
    assert ef.dig_offset == (3, 3) and ef.staircase_offset == (4, 4)
    assert ef.sink_distance == pytest.approx(12.0)
    assert ef.shatter_chance == pytest.approx(0.2)
    assert ef.frame_count == 12
    assert ef.eyes_per_rod == 2
    # validated by V16 (data/validation_results/V16.yaml, 202 strongholds on 1.16.1; room bounds
    # are only ever lowered by samples): the recorded 5 was too far out
    assert ef.portal_room_never_within == 2


def test_the_end(ef):
    assert ef.platform_center == Vec3(100.0, 49.0, 0.0) and ef.platform_facing == "west"
    assert ef.ring_radius == pytest.approx(42.0) and ef.pillar_count == 10
    assert ef.caged_tops == (79, 82)
    centres = ef.pillar_centres
    assert len(centres) == 10 and centres[0] == (42.0, 0.0) and centres[5] == (-42.0, -1.0)
    assert ef.exit_center_xz == (0.0, 0.0)
    assert ef.crystal_explosion_power == pytest.approx(6.0)


def test_the_dragon(ef):
    assert ef.dragon_health == pytest.approx(200.0)
    assert ef.death_animation_ticks == 200
    assert ef.crits_immune and ef.arrows_immune_perched
    assert ef.perch_probability(0) == pytest.approx(1 / 3) and ef.perch_probability(10) == pytest.approx(1 / 13)
    # "about five full-cooldown axe swings per perch": the swing that crosses the take-off damage ends it
    hits = melee_hits_until_takeoff(ef.axe_damage, ef.takeoff_damage)
    assert 5 <= hits <= 6
    assert ef.bed_shield_block == "minecraft:obsidian"
    assert ef.bed_damage_perched == 0.0  # V06 untested: conservative
    assert ef.breath_radius() > 0 and ef.scan_box[0] == pytest.approx(20.0)


def test_weapons_and_ballistics(ef):
    g, drag, speed = ef.arrow()
    assert (g, drag, speed) == (0.05, 0.99, 3.0)
    assert ef.bow_power(ef.bow_full_charge_ticks) == pytest.approx(1.0)
    assert 0.0 < ef.bow_power(10) < 1.0
    assert ef.silverfish_health <= ef.axe_damage  # an axe one-shots a silverfish
    assert ef.entity_reach == pytest.approx(3.0) and ef.block_reach == pytest.approx(4.5)


def test_fall_and_explosion_calculators(ef):
    assert ef.fall_damage(0.0) == 0.0 and ef.fall_damage(3.0) == 0.0
    assert ef.fall_damage(10.0) >= 7.0
    d = ef.explosion_safe_distance(ef.crystal_explosion_power, hp=20.0, margin_hp=16.0)
    assert 6.0 < d < 13.0


def test_lookup_order_run_facts_win(full_facts):
    """A knowledge import or validation overlay with the same id overrides the module table."""
    base = load_endgame_facts().get("end_portal.frame_count")
    run_facts = FactBase([full_facts.get(i) for i in full_facts.ids() if i != base.id] + [base.model_copy(update={"value": 99})])
    ef = EndgameFacts(run_facts)
    assert ef.frame_count == 99 and "end_portal.frame_count" in ef.used_ids
    # absent from the run's facts: the module table answers
    assert EndgameFacts(FactBase.load_core()).frame_count == 12


def test_missing_fact_is_not_configured():
    ef = EndgameFacts(FactBase.load_core())
    with pytest.raises(NotConfigured):
        ef.lookup("no.such.fact")
    assert not ef.has("no.such.fact")
    nofacts = EndgameFacts(None)
    with pytest.raises(NotConfigured):
        nofacts.fall_damage(10.0)
    with pytest.raises(NotConfigured):
        nofacts.explosion_safe_distance(6.0)


def test_config_from_extras():
    assert EndgameConfig.from_extras({}) == EndgameConfig()
    c = EndgameConfig.from_extras({CONFIG_EXTRA_KEY: {"dfs_max_depth": 8, "baseline_blocks": 250.0}})
    assert c.dfs_max_depth == 8 and c.baseline_blocks == 250.0
    m = EndgameConfig(eyes_target=15)
    assert EndgameConfig.from_extras({CONFIG_EXTRA_KEY: m}) is m
    with pytest.raises(ValidationError):
        EndgameConfig.from_extras({CONFIG_EXTRA_KEY: {"no_such_knob": 1}})
    with pytest.raises(ValidationError):
        EndgameConfig(alignment_fov=20)  # below the client's minimum FOV
    d = EndgameConfig()
    # the playbook's numbers
    assert (d.eyes_target, d.eyes_target_following) == (14, 16)
    assert d.alignment_fov == 30 and d.baseline_blocks == 300.0 and d.confirm_within_blocks == 150.0
    assert d.max_throws == 5 and d.dfs_max_depth == 10 and d.min_projectiles == 32
    assert d.fountain_exclusion_blocks == 20.0
    assert d.climb_dodge_blocks >= 4
