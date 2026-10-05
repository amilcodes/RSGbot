"""Registration and the name contracts of docs/MODULES.md (fallbacks, gate exceptions, tags, milestones)."""

import pytest
from pydantic import ValidationError

from rsg.core.catalogs import load_gate_catalog
from rsg.core.knowledge import PhaseId, load_phase_table
from rsg.core.outcome import reason_registered
from rsg.core.skill import SkillRegistry
from rsg.gates.signals import GATE_TAG_VOCABULARY
from rsg.skills.nether import NETHER_SKILL_NAMES, NETHER_SKILLS, get_skill, register
from rsg.skills.nether.reasons import NETHER_REASONS, nether_reason

EXPECTED = {
    "nether.arrival",
    "nether.gold_boots",
    "nether.structure_search",
    "nether.search_step_out",
    "nether.travel",
    "nether.bastion_classify",
    "nether.bridge_chalice",
    "nether.reachable_gold",
    "nether.booth_barter",
    "nether.enderman_cell_hunt",
    "nether.bank_at_portal",
    "nether.fortress_approach",
    "nether.spawner_bunker",
    "nether.exit_home_portal",
}


def test_register_all_skills():
    reg = SkillRegistry()
    names = register(reg)
    assert set(names) == EXPECTED == set(NETHER_SKILL_NAMES)
    assert reg.names() == sorted(EXPECTED)
    with pytest.raises(ValueError):
        register(reg)  # duplicate names refused by the registry
    assert get_skill("nether.booth_barter").spec.name == "nether.booth_barter"
    with pytest.raises(KeyError):
        get_skill("nether.nope")


def test_specs_follow_the_conventions():
    phases = {p.value for p in PhaseId}
    for s in NETHER_SKILLS:
        spec = s.spec
        assert spec.name.startswith("nether.")
        assert spec.realtime_safe_idle
        assert set(spec.gate_tags) <= GATE_TAG_VOCABULARY, spec.name
        assert "sword" not in spec.gate_tags and "attack_piglin" not in spec.gate_tags
        assert set(spec.phases) <= phases
        assert spec.default_tick_budget <= spec.max_tick_budget
        if spec.params_model is not None:
            spec.validate_params({})  # forced calls send no params
            with pytest.raises(ValidationError):
                spec.validate_params({"no_such_param": 1})


def test_milestones_exist_in_phases_yaml():
    table = load_phase_table()
    known = {m for p in table.phases for m in p.milestones}
    for s in NETHER_SKILLS:
        assert set(s.spec.milestones) <= known, s.spec.name


def test_fallback_and_gate_exception_names():
    table = load_phase_table()
    fb = {f.id: f for f in table.fallbacks}
    step = fb["nether.step_out_432"]
    assert step.target == "nether.search_step_out"
    # the forced call's params are accepted
    get_skill(step.target).spec.validate_params(dict(step.params))
    gates = {g.id: g for g in load_gate_catalog()}
    assert "nether.enderman_cell_hunt" in gates["gate.enderman.never_look_at_head"].exceptions
    assert "look_at_enderman" in get_skill("nether.enderman_cell_hunt").spec.gate_tags
    # the barter skills are removed until gold armour is verified (gate.piglin.gold_before_view)
    assert "barter" in get_skill("nether.booth_barter").spec.gate_tags
    # gold disturbance is declared wherever gold is broken
    for name in ("nether.bridge_chalice", "nether.reachable_gold"):
        assert "break_gold_block" in get_skill(name).spec.gate_tags
    assert "mine_nether_gold" in get_skill("nether.gold_boots").spec.gate_tags
    # nothing here cuts the plain 1x2 tunnel or crosses lava unwalled
    for s in NETHER_SKILLS:
        assert "tunnel_1x2_plain" not in s.spec.gate_tags and "cross_open_lava_unwalled" not in s.spec.gate_tags
    # no nether skill matches the treasure-room removal pattern
    assert not any(s.spec.matches("nether.*treasure_room*") for s in NETHER_SKILLS)


def test_reason_codes_registered():
    for name in NETHER_REASONS:
        assert reason_registered(f"nether.{name}")
    assert nether_reason("gold_exhausted") == "nether.gold_exhausted"
    with pytest.raises(KeyError):
        nether_reason("typo")
