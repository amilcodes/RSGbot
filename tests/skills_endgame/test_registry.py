"""Names, specs, tags and reason codes are contracts: the phase cards, gates, invariants and
phase table name these skills, and the gates read their tags."""

import re
from pathlib import Path

import pytest
import yaml

from rsg.core.knowledge import load_phase_table
from rsg.core.outcome import reason_registered
from rsg.core.skill import RiskClass, SkillRegistry
from rsg.core.units import Dimension
from rsg.gates.signals import GATE_TAG_VOCABULARY
from rsg.skills.endgame import ENDGAME_REASONS, ENDGAME_SKILL_NAMES, ENDGAME_SKILLS, endgame_reason, get_skill, register

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "rsg" / "skills" / "endgame"
TAGS = {s.spec.name: set(s.spec.gate_tags) for s in ENDGAME_SKILLS}


def test_register_everything_once():
    reg = SkillRegistry()
    names = register(reg)
    assert names == list(ENDGAME_SKILL_NAMES)
    assert len(set(names)) == len(names) == 20
    assert get_skill("endgame.triangulate").spec.name == "endgame.triangulate"
    with pytest.raises(KeyError):
        get_skill("endgame.nope")


def test_the_spec_skill_cards_all_exist():
    wanted = {
        "endgame.craft_eyes", "endgame.throw_and_align", "endgame.triangulate", "endgame.follow_eye",
        "endgame.dig_to_stronghold", "endgame.stronghold_dfs", "endgame.stronghold_backtrack",
        "endgame.portal_room", "endgame.fill_frames_but_one", "endgame.end_arrival", "endgame.end_bridge_west",
        "endgame.end_staircase_west", "endgame.shoot_crystals", "endgame.caged_crystal", "endgame.first_perch_watch",
        "endgame.perch_melee", "endgame.perch_bed", "endgame.exit_portal", "endgame.respawn_and_reenter",
        "endgame.remeasure_stronghold",
    }  # fmt: skip
    assert wanted == set(ENDGAME_SKILL_NAMES)


def test_required_names_from_core_data():
    names = set(ENDGAME_SKILL_NAMES)
    table = load_phase_table()
    # phases.yaml fallback skills owned by this namespace
    for fid in ("exit.remeasure", "stronghold.back_to_five_way", "end.sneak_bridge_west", "end.staircase_west", "dragon.respawn_reenter"):
        assert table.fallback(fid).target in names, fid
    data = ROOT / "rsg" / "core" / "data"
    gates = yaml.safe_load((data / "gates.yaml").read_text())["gates"]
    owned = {e for g in gates for e in g.get("exceptions", []) or [] if e.startswith("endgame.")}
    assert owned == {"endgame.perch_bed", "endgame.caged_crystal"} and owned <= names
    invariants = (data / "invariants.yaml").read_text()
    assert set(re.findall(r"endgame\.[a-z_]+", invariants)) <= names


def test_every_card_skill_of_this_namespace_exists():
    names = set(ENDGAME_SKILL_NAMES)
    wanted: set[str] = set()
    for p in (ROOT / "data" / "cards").glob("*.yaml"):
        doc = yaml.safe_load(p.read_text())
        wanted |= {s for s in doc["card"].get("allowed_skills", []) if s.startswith("endgame.")}
        for skills in (doc.get("routes") or {}).values():
            wanted |= {s for s in skills if s.startswith("endgame.")}
    assert len(wanted) >= 18, "the cards name the endgame skills"
    assert wanted <= names, wanted - names


def test_specs_follow_the_conventions():
    for s in ENDGAME_SKILLS:
        spec = s.spec
        assert spec.name.startswith("endgame.")
        assert spec.realtime_safe_idle and callable(s.safe_idle)
        assert set(spec.gate_tags) <= GATE_TAG_VOCABULARY, spec.name
        assert 0 < spec.default_tick_budget <= spec.max_tick_budget
        assert "sword" not in spec.gate_tags
        spec.validate_params({})  # forced calls send no params
        assert len(spec.summary) <= 200


def test_dimension_preconditions():
    def dims(name: str) -> set[str]:
        return {p.args["dimension"] for p in get_skill(name).spec.preconditions if p.name == "core.in_dimension"}

    overworld = ("throw_and_align", "triangulate", "follow_eye", "remeasure_stronghold", "dig_to_stronghold", "stronghold_dfs", "stronghold_backtrack", "portal_room", "fill_frames_but_one")
    end = ("end_arrival", "end_bridge_west", "end_staircase_west", "shoot_crystals", "caged_crystal", "first_perch_watch", "perch_melee", "perch_bed")
    for n in overworld:
        assert dims(f"endgame.{n}") == {Dimension.OVERWORLD.value}, n
    for n in end:
        assert dims(f"endgame.{n}") == {Dimension.END.value}, n
    # crafting works anywhere; the exit portal reads the credits screen; the respawn starts dead
    for n in ("craft_eyes", "exit_portal", "respawn_and_reenter"):
        assert dims(f"endgame.{n}") == set(), n


def test_tags_the_gate_catalog_needs():
    # the bed and the dragon
    assert {"uses_bed", "attack_dragon"} <= TAGS["endgame.perch_bed"]
    assert {"attack_dragon", "melee"} <= TAGS["endgame.perch_melee"]
    # the caged climb is the pillar gate's exception: it must carry the tags the gate removes
    assert {"climb_pillar", "stand_on_pillar"} <= TAGS["endgame.caged_crystal"]
    assert "enter_fountain" in TAGS["endgame.exit_portal"]
    # the portal room places the respawn bed (Overworld) and the chest, beside the lava
    assert {"uses_bed", "open_chest", "lava_adjacent", "melee"} <= TAGS["endgame.portal_room"]
    # silverfish are swung at wherever the stronghold is walked
    for n in ("endgame.stronghold_dfs", "endgame.stronghold_backtrack", "endgame.fill_frames_but_one", "endgame.respawn_and_reenter"):
        assert "melee" in TAGS[n], n
    # nothing here punches crystals, pearls, jumps near the dragon, hides on the first perch,
    # crafts a sword or digs straight down
    forbidden = {"melee_crystal", "pearl_throw", "jump_attack", "jump_near_dragon", "hide", "shelter", "sword", "dig_down_1x1", "break_block_underfoot", "break_block_overhead", "look_horizon_move", "wear_pumpkin"}
    for name, tags in TAGS.items():
        assert not (tags & forbidden), (name, tags & forbidden)
    # the bed is only on the two bed skills
    assert {n for n, t in TAGS.items() if "uses_bed" in t} == {"endgame.perch_bed", "endgame.portal_room"}
    # only the perch skills damage the dragon
    assert {n for n, t in TAGS.items() if "attack_dragon" in t} == {"endgame.perch_melee", "endgame.perch_bed"}


def test_risk_classes():
    assert get_skill("endgame.caged_crystal").spec.risk is RiskClass.HIGH
    assert get_skill("endgame.perch_bed").spec.risk is RiskClass.HIGH
    assert get_skill("endgame.perch_melee").spec.risk is RiskClass.MEDIUM


def test_gate_catalog_integration():
    from rsg.gates import missing_exception_skills, undeclared_gate_tags

    specs = [s.spec for s in ENDGAME_SKILLS]
    missing = missing_exception_skills(list(ENDGAME_SKILL_NAMES))
    assert not any(m.startswith("endgame.") for m in missing), missing
    # every tag the End and dragon gates remove is declared by some endgame skill or is a
    # tag no endgame skill may carry (pearls, crystal melee, jumps, hiding, camera up)
    undeclared = set(undeclared_gate_tags(specs))
    for tag in ("uses_bed", "attack_dragon", "climb_pillar", "stand_on_pillar", "enter_fountain"):
        assert tag not in undeclared


def test_reason_codes_registered_and_used():
    for name in ENDGAME_REASONS:
        assert reason_registered(f"endgame.{name}")
    assert endgame_reason("bedrock_no_bricks") == "endgame.bedrock_no_bricks"
    with pytest.raises(KeyError):
        endgame_reason("no_such_reason")
    # every endgame.* reason string the package raises is registered (typos fail here)
    used: set[str] = set()
    for p in PKG.glob("*.py"):
        used |= set(re.findall(r'"(endgame\.[a-z_]+)"', p.read_text()))
    skill_names = set(ENDGAME_SKILL_NAMES)
    for code in used - skill_names:
        if code.startswith(("endgame.dig", "endgame.arrival", "endgame.portal_frames", "endgame.stronghold_search", "endgame.dragon", "endgame.crystals_alive", "endgame.bed_cover", "endgame.pillar_climb", "endgame.aim_target")) and not reason_registered(code):
            continue  # extras keys and event kinds, not reasons
        if code.startswith(("endgame.eye_measured", "endgame.stronghold_estimated", "endgame.room_visited", "endgame.portal_frames_read", "endgame.portal_activated", "endgame.arrival_classified", "endgame.crystals_counted", "endgame.crystal_destroyed", "endgame.bed_cover_read", "endgame.bed_cover_cleared", "endgame.perch_swing", "endgame.exit_portal_entered", "endgame.dig_progress")):
            continue
        assert reason_registered(code), code


def test_milestones_are_claimed_only_by_skills_whose_success_proves_them():
    ms = {s.spec.name: set(s.spec.milestones) for s in ENDGAME_SKILLS}
    # a landed perch is not the kill: only the credits (exit portal) prove dragon.killed
    assert ms["endgame.perch_melee"] == set() and ms["endgame.perch_bed"] == set()
    assert {n for n, m in ms.items() if "dragon.killed" in m} == {"endgame.exit_portal"}
    assert {"dragon.killed", "dragon.exit_portal_entered"} <= ms["endgame.exit_portal"]
    # the watch succeeds only on a perch seen from the confirmed watch spot
    assert ms["endgame.first_perch_watch"] == {"dragon.first_perch"}
    # the crystal skills succeed only with every pillar recorded destroyed
    assert {n for n, m in ms.items() if "dragon.crystals_cleared" in m} == {"endgame.shoot_crystals", "endgame.caged_crystal"}


def test_edge_and_ring_tags_follow_what_the_skills_do():
    # paths outside the pillar ring: only the arrival (the gate is off until it completes)
    assert {n for n, t in TAGS.items() if "leave_pillar_ring" in t} == {"endgame.end_arrival", "endgame.end_bridge_west", "endgame.end_staircase_west"}
    # measured drops taken by an unsneaked step off an edge (overland travel, the dig's
    # opening, the End walks between stations, the climb's descent, the fountain)
    unsneaked = {n for n, t in TAGS.items() if "unsneaked_move_near_edge" in t}
    assert unsneaked == {
        "endgame.triangulate", "endgame.follow_eye", "endgame.remeasure_stronghold", "endgame.dig_to_stronghold",
        "endgame.end_arrival", "endgame.end_bridge_west", "endgame.end_staircase_west",
        "endgame.shoot_crystals", "endgame.caged_crystal", "endgame.exit_portal",
    }  # fmt: skip
    # the perch skills never step off an edge unsneaked (breath escapes let the motor sneak
    # near edges, and never jump)
    assert not unsneaked & {"endgame.perch_melee", "endgame.perch_bed", "endgame.first_perch_watch"}


def test_dig_safety_rules_are_not_call_parameters():
    spec = get_skill("endgame.dig_to_stronghold").spec
    for bad in ({"require_sinking": False}, {"require_water": False}, {"max_entry_drop_damage_hp": 10.0}):
        with pytest.raises(Exception):
            spec.validate_params(bad)
    assert spec.validate_params({"x": 10.0, "z": -3.0})
