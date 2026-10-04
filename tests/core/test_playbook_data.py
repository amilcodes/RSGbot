"""Fidelity tests: the frozen core data reproduces the reports' tables and rules."""

import re

import pytest

from rsg.core.catalogs import (
    load_alarms,
    load_benchmarks,
    load_gate_catalog,
    load_invariants,
    load_phase_table,
    load_rejected_claims,
    load_validation_facts,
)
from rsg.core.knowledge import DeadlineKind, FactBase, FactStatus, PhaseId, lint_text_against_rejected_claims
from rsg.core.ruleset import TimingTier


@pytest.fixture(scope="module")
def table():
    return load_phase_table()


@pytest.fixture(scope="module")
def facts():
    return FactBase.load_core()


EXPECTED = {
    # phase: (total budget, exit-gate items or condition names, deadline -> fallback)
    PhaseId.OVERWORLD_KIT: (
        (8, 14),
        {"minecraft:bucket", "minecraft:flint_and_steel", "minecraft:iron_pickaxe", "minecraft:shield", "minecraft:stone_axe", "tag:boats", "tag:beds", "minecraft:cobblestone"},
        {"ow.structure_box": "ow.go_structureless", "ow.iron_deadline": "ow.staircase_y40_50", "ow.kit_deadline": "core.forced_replan", "ow.dusk": "ow.sleep_or_seal_in"},
    ),
    PhaseId.PORTAL: ((2, 6), {"supervisor.portal_lit", "supervisor.respawn_set_near", "supervisor.spare_kit_chest_near"}, {"portal.surface_lava": "portal.cave_lava_y10"}),
    PhaseId.NETHER_SEARCH: ((3, 6), {"minecraft:golden_boots", "supervisor.structure_bearing_known"}, {"nether.quadrants_exhausted": "nether.step_out_432"}),
    PhaseId.PEARLS: (
        (6, 20),
        {"minecraft:ender_pearl"},
        {"pearls.stables": "pearls.leave_bastion", "pearls.gold_gone": "pearls.warped_forest", "pearls.barter_budget": "pearls.warped_forest", "pearls.endermen_budget": "pearls.overworld_endermen"},
    ),
    PhaseId.FORTRESS: ((8, 16), {"minecraft:blaze_rod"}, {"fortress.two_blazes_charging": "fortress.break_los", "fortress.low_health": "fortress.seal_and_eat"}),
    PhaseId.EXIT_LOCATE: ((9, 16), {"supervisor.eye_sank"}, {"exit.bedrock_no_bricks": "exit.remeasure"}),
    PhaseId.STRONGHOLD: ((3, 6), {"supervisor.frames_filled_but_one", "supervisor.respawn_set_near", "supervisor.spare_kit_chest_near"}, {"stronghold.branch_depth": "stronghold.back_to_five_way"}),
    PhaseId.END_ARRIVAL: ((1, 2), {"supervisor.inside_pillar_ring"}, {"end.gap": "end.sneak_bridge_west", "end.buried": "end.staircase_west"}),
    PhaseId.DRAGON: ((5, 10), {"supervisor.credits_seen"}, {"dragon.death": "dragon.respawn_reenter"}),
}


def test_nine_phases_with_report_values(table):
    assert [p.id for p in table.phases] == list(PhaseId)
    assert table.total_budget_minutes == (45, 90)
    for p in table.phases:
        budget, gate, deadlines = EXPECTED[p.id]
        assert p.budget_minutes["total"] == budget, p.id
        names = {i.item for i in p.exit_gate.items} | {c.name for c in p.exit_gate.conditions}
        assert gate <= names, (p.id, names)
        assert {d.id: d.fallback for d in p.deadlines} == deadlines, p.id


def test_specific_numbers(table):
    ow = table.phase("overworld_kit")
    assert {i.item: i.min for i in ow.exit_gate.items}["minecraft:cobblestone"] == 64
    assert ow.exit_gate.food_points_min == 245
    assert table.deadline("ow.structure_box").threshold == 2.0
    assert table.deadline("ow.iron_deadline").kind is DeadlineKind.IGT_MINUTES and table.deadline("ow.iron_deadline").threshold == 8.0
    assert table.deadline("ow.kit_deadline").threshold == 12.0
    dusk = table.deadline("ow.dusk")
    assert dusk.kind is DeadlineKind.DAY_TIME_TICK and dusk.threshold == 12523 and dusk.status == "conflicting"
    assert dusk.bounds[1] == 12523  # the strategist may only make dusk earlier
    assert table.fallback("ow.staircase_y40_50").params == {"target_y_min": 40, "target_y_max": 50}
    assert table.deadline("portal.surface_lava").threshold == 3.0
    assert table.fallback("portal.cave_lava_y10").params == {"max_y": 10}
    assert table.fallback("nether.step_out_432").params == {"step_blocks": 432}
    pearls = table.phase("pearls").exit_gate.items[0]
    assert (pearls.min, pearls.min_if_following_eyes) == (14, 16)
    assert table.phase("pearls").budget_minutes["barter"] == (6, 12)
    assert table.phase("pearls").budget_minutes["endermen"] == (10, 20)
    rods = table.phase("fortress").exit_gate.items[0]
    assert (rods.min, rods.min_if_following_eyes) == (7, 8)
    assert table.deadline("fortress.low_health").condition.args == {"hp": 10}
    assert table.deadline("stronghold.branch_depth").condition.args == {"max_rooms": 10}
    boots = table.phase("nether_search").exit_gate.items[0]
    assert boots.worn


def test_deadlines_are_code_owned_and_bounded(table):
    for p in table.phases:
        for d in p.deadlines:
            assert d.fallback  # every deadline is bound to a named fallback
            if d.bounds is not None:
                lo, hi = d.bounds
                assert lo <= d.threshold <= hi
                with pytest.raises(ValueError):
                    d.validate_adjustment(hi + 1)
            elif d.kind is not DeadlineKind.CONDITION:
                with pytest.raises(ValueError):
                    d.validate_adjustment(1.0)
    assert table.anti_stall.replan_after_expiries == 1
    assert table.anti_stall.scripted_fallback_after_expiries == 2
    assert table.anti_stall.abort_after_expiries == 3


def test_condition_predicates_are_namespaced(table):
    for name in table.condition_predicate_names():
        assert name.startswith(("supervisor.", "core.")), name


def test_twenty_one_validation_facts(facts):
    vf = load_validation_facts()
    assert len(vf) == 21
    assert [v.id for v in vf] == [f"V{i:02d}" for i in range(1, 22)]
    for v in vf:
        assert v.status in ("conflicting", "untested")
        assert v.sources and v.test.procedure and v.test.pass_criterion and v.conservative_branch
        assert v.scenario_ref.startswith("rsg.validation.scenarios.")
        for fid in v.fact_ids:
            assert fid in facts, (v.id, fid)
    referenced = {facts.get(i).test_ref for i in facts.ids() if facts.get(i).test_ref}
    assert {f"V{i:02d}" for i in range(1, 22)} <= referenced


def test_conservative_branches_for_untested_safety_facts(facts):
    expect = {
        "end_crystal.melee_outcome": "lethal",
        "shield.blocks_bed_explosion": False,
        "fire_resistance.blocks_blaze_fireball": False,
        "blaze.fireball_damage_easy": 5,
        "dragon.breath_damage_per_second": 6,
        "golem.safe_pillar_height": 4,
        "bug.mc2310_corner_hits": True,
        "validation.pause_frame_f3esc": False,
        "daycycle.first_outdoor_spawn_tick": 13000,
    }
    for fid, val in expect.items():
        lk = facts.value(fid)
        assert lk.value == val and lk.used_conservative, fid


VERSION_DELTAS = {
    "barter.pearl.weight": ("1.16.2", 20, 10),
    "barter.pearl.count_range": ("1.16.2", [4, 8], [2, 4]),
    "barter.total_weight": ("1.16.2", 423, 459),
    "piglin_brute.exists": ("1.16.2", False, True),
    "eye.target_chunk_offset": ("1.19", [8, 8], [0, 0]),
    "portal.nether_side_link_radius": ("1.16.2", 128, 16),
    "shield.blocks_bed_explosion": ("1.19.3", False, True),
    "ore.iron_y_range": ("1.18", [0, 63], None),
    "caves.lava_flood_y_range": ("1.18", [1, 10], None),
    "f3.chunk_line_in_chunk_position": ("1.18.2", True, False),
    "structure.fortress_replaces_failed_bastion": ("1.18.2", False, True),
    "dragon.head_melee_full_damage": ("1.21.4", True, False),
}


def test_version_deltas_pinned(facts):
    for fid, (changed_in, value, changed_to) in VERSION_DELTAS.items():
        f = facts.get(fid)
        assert f.version == "1.16.1" and f.changed_in == changed_in and f.value == value, fid
        if changed_to is not None:
            assert f.changed_to == changed_to, fid
    assert facts.get("f3.pie_chart_chord").value == "shift+f3"
    assert facts.get("barter.pearl.weight_corrupted_40_of_469").status is FactStatus.REJECTED


def test_rejected_claims_and_card_lint():
    claims = load_rejected_claims()
    kinds = {c.kind.value for c in claims}
    assert kinds == {"guide_error", "corrupted_value", "superseded_design"}
    ids = {c.id for c in claims}
    assert {"RC-G1", "RC-G2", "RC-G3", "RC-C1"} <= ids
    bad = [
        "The portal room is at most five corridors from the entrance.",
        "Perch chance increases with distance from the fountain.",
        "Travel east to find a fortress.",
        "Pearls barter at 40/469.",
        "Detonate the bed from behind a shield block.",
        "Four beds kill it without destroying the crystals.",
        "Smelt seven iron.",
        "Critical items always stay in the inventory.",
        "The game never pauses.",
        "Pearl onto the island.",
    ]
    for text in bad:
        assert lint_text_against_rejected_claims(text, claims), text
    good = "Shoot all ten crystals, then hit the perched dragon from beside an obsidian block; search ten rooms deep."
    assert lint_text_against_rejected_claims(good, claims) == []


def test_superseded_design_items_are_explicit():
    by_id = {c.id: c for c in load_rejected_claims()}
    assert "Eight iron" in by_id["RC-S1"].correction
    assert "45-90" in by_id["RC-S2"].correction
    assert "obsidian" in by_id["RC-S3"].correction
    assert "ten crystals" in by_id["RC-S4"].correction
    assert "sealed chest" in by_id["RC-S5"].correction
    assert "pause" in by_id["RC-S6"].correction.lower()


GATE_RULES = {
    "gate.bed.outside_overworld": {"uses_bed"},
    "gate.crystal.no_melee": {"melee_crystal"},
    "gate.weapon.no_sword": {"sword"},
    "gate.zpiglin.no_fireball_deflect": {"deflect_fireball"},
    "gate.piglin.gold_before_view": {"approach_piglins"},
    "gate.piglin.no_container_or_gold_near": {"open_chest", "break_gold_block", "break_chest", "mine_nether_gold"},
    "gate.piglin.never_hit": {"attack_piglin"},
    "gate.bastion.stables_skip": {"enter_bastion"},
    "gate.bastion.no_treasure_room": {"enter_treasure_room"},
    "gate.dig.never_straight_down": {"dig_down_1x1"},
    "gate.dig.never_underfoot_or_overhead": {"break_block_underfoot", "break_block_overhead"},
    "gate.edge.sneak_near_edge": {"unsneaked_move_near_edge"},
    "gate.lava.no_fight_with_lava_behind": {"combat"},
    "gate.lava.fire_res_first": {"lava_adjacent"},
    "gate.end.never_pearl_over_void": {"pearl_throw"},
    "gate.dragon.never_on_pillar_while_flying": {"stand_on_pillar"},
    "gate.dragon.never_jump_near": {"jump_near_dragon"},
    "gate.portal.scaffold_not_wood": {"place_flammable_near_lava"},
    "gate.portal.water_before_lava": {"place_lava_frame_cell"},
    "gate.pumpkin.never_wear": {"wear_pumpkin"},
    "gate.end.camera_down_while_moving": {"look_horizon_move"},
    "gate.enderman.never_look_at_head": {"look_at_enderman"},
    "gate.shelter.geometry": {"shelter_1x1"},
    "gate.dragon.perched_only": {"attack_dragon"},
    "gate.dragon.first_perch_in_open": {"hide"},
}


def test_gate_catalog_covers_every_hard_rule(facts):
    gates = {g.id: g for g in load_gate_catalog()}
    for gid, tags in GATE_RULES.items():
        assert gid in gates, gid
        assert tags <= set(gates[gid].removes_tags), gid
    bed = gates["gate.bed.outside_overworld"]
    assert bed.exceptions == ("endgame.perch_bed",) and bed.exception_predicate == "gates.bed_blast_cover_verified"
    assert {"RC-S3", "RC-S4"} <= set(bed.encodes_rejections)
    for g in gates.values():
        assert g.source_urls and g.predicate
        for fid in g.fact_ids:
            assert fid in facts, (g.id, fid)
        assert g.predicate.startswith(("gates.", "core."))


def test_invariants_a_to_g():
    inv = {i.id: i for i in load_invariants()}
    assert sorted(inv) == [f"INV-{c}" for c in "ABCDEFG"]
    assert "sealed chest beside the active respawn point" in inv["INV-A"].rule
    assert "RC-S5" in inv["INV-A"].supersedes
    assert "17" in inv["INV-E"].rule
    assert "3x3" in inv["INV-F"].rule


def test_alarm_table_by_tier():
    table = load_alarms()
    ids = {a.id for a in table.alarms}
    assert {"alarm.health_drop", "alarm.creeper_hiss", "alarm.blaze_shoots", "alarm.lava_in_view"} <= ids
    for a in table.alarms:
        assert a.action_for(TimingTier.PAUSE) == "pause"
        assert a.action_for(TimingTier.REALTIME).startswith("reflex.")
    reflexes = {a.realtime_tier_action for a in table.alarms}
    assert {"reflex.retreat_and_eat", "reflex.water_bucket_save", "reflex.lava_ledge_guard", "reflex.breath_avoidance"} <= reflexes
    assert table.get("alarm.creeper_hiss").trigger.params["key"] == "subtitles.entity.creeper.primed"


def test_benchmarks_and_pass_bars():
    b = load_benchmarks()
    assert sum(b["death_prior_mcsr"]["shares"].values()) == pytest.approx(1.0, abs=0.002)
    assert b["death_prior_mcsr"]["shares"]["bastion"] == 0.467
    assert b["pass_bars"]["pause_tier"]["igt_cap_minutes"] == 90
    assert b["pass_bars"]["realtime_tier"]["igt_cap_minutes"] == 60
    assert b["pass_bars"]["pause_tier"]["completion_rate_min"] == 0.90
    assert b["pass_bars"]["pause_tier"]["consecutive_fresh_unfiltered_seeds_min"] == 100
    assert b["pass_bars"]["set_piece_pass_rate_after_retries_min"] == 0.99
    assert [x["id"][:2] for x in b["six_builds"]] == ["B1", "B2", "B3", "B4", "B5", "B6"]
    assert b["elo_band_splits"]["bands"]["2100+"][-1] == "9:15"
    assert b["fast_mode_track"]["regime"] == "pixel_seed_selection"
    assert set(b["phase_to_segment"]) == {p.value for p in PhaseId}


def test_fact_notes_are_short_and_own_words(facts):
    for fid in facts.ids():
        f = facts.get(fid)
        if f.notes:
            assert len(f.notes) <= 600
        assert re.match(r"^https?://", f.source_url)
