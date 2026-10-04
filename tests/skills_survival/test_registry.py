"""The survival skills as registered contracts: names, params, gate tags, budgets, safe idle, reasons."""

import re

import pytest

from rsg.core.catalogs import load_gate_catalog, load_invariants
from rsg.core.knowledge import load_phase_table
from rsg.core.outcome import reason_codes
from rsg.core.skill import SkillRegistry
from rsg.core.testing import build_test_harness, test_call
from rsg.gates.signals import GATE_TAG_VOCABULARY
from rsg.skills.survival import SURVIVAL_SKILL_NAMES, SURVIVAL_SKILLS, get_skill, register
from rsg.skills.survival.reasons import SURVIVAL_REASONS, survival_reason

REQUIRED = {
    # fallbacks named in phases.yaml (owned by the survival namespace)
    "survival.sleep_or_seal_in",
    "survival.break_line_of_sight",
    "survival.seal_and_eat",
    "survival.death_recovery",
    # invariant actions (invariants.yaml)
    "survival.bank_or_retrieve",
    "survival.bank_objectives",
    "survival.set_respawn",
    "survival.place_spare_kit",
    "survival.eat",
    "survival.reinforce_shelter",
    # skill cards in docs/MODULES.md
    "survival.seal_in",
}


def test_register_every_required_name():
    reg = SkillRegistry()
    names = register(reg)
    assert REQUIRED <= set(names) == set(SURVIVAL_SKILL_NAMES)
    assert all(n.startswith("survival.") for n in names)
    with pytest.raises(ValueError):
        register(reg)  # registering twice is a programming error


def test_every_survival_target_in_core_data_is_registered():
    table = load_phase_table()
    targets = {f.target for f in table.fallbacks if f.target.startswith("survival.")}
    for inv in load_invariants():
        targets |= set(re.findall(r"survival\.[a-z_]+", inv.on_violation))
    assert targets and targets <= set(SURVIVAL_SKILL_NAMES)


def test_forced_calls_validate_with_the_params_core_data_gives():
    """The supervisor forces fallbacks and invariant actions with the params phases.yaml gives (none here)."""
    table = load_phase_table()
    for f in table.fallbacks:
        if f.target in SURVIVAL_SKILL_NAMES:
            get_skill(f.target).spec.validate_params(dict(f.params))
    for name in SURVIVAL_SKILL_NAMES:
        get_skill(name).spec.validate_params({})


def test_params_are_strict():
    with pytest.raises(Exception):
        get_skill("survival.eat").spec.validate_params({"hunger": 20})
    with pytest.raises(Exception):
        get_skill("survival.eat").spec.validate_params({"target_hunger": 25})
    with pytest.raises(Exception):
        get_skill("survival.bank_or_retrieve").spec.validate_params({"mode": "throw_away"})


def test_gate_tags_are_vocabulary_and_never_1x1():
    for s in SURVIVAL_SKILLS:
        assert set(s.spec.gate_tags) <= GATE_TAG_VOCABULARY, s.spec.name
        assert "shelter_1x1" not in s.spec.gate_tags  # every shelter here has a 3x3 interior
        assert s.spec.realtime_safe_idle
        assert s.spec.default_tick_budget <= s.spec.max_tick_budget
    assert "uses_bed" in get_skill("survival.set_respawn").spec.gate_tags
    assert "uses_bed" in get_skill("survival.sleep_or_seal_in").spec.gate_tags
    assert {"hide", "shelter"} <= set(get_skill("survival.break_line_of_sight").spec.gate_tags)
    # every skill that can close a roofed box breaks line of sight to the dragon (first-perch gate)
    for name in ("survival.seal_in", "survival.reinforce_shelter", "survival.seal_and_eat", "survival.sleep_or_seal_in", "survival.evade_threat"):
        assert "shelter" in get_skill(name).spec.gate_tags, name
    # nothing here moves unsneaked near an edge without a fresh hazard read (see common.unsneaked_ok)
    assert all("unsneaked_move_near_edge" not in s.spec.gate_tags and "sprint" not in s.spec.gate_tags for s in SURVIVAL_SKILLS)
    for name in ("survival.place_spare_kit", "survival.bank_objectives", "survival.bank_or_retrieve"):
        assert "open_chest" in get_skill(name).spec.gate_tags


def test_gates_that_remove_survival_tags_exist():
    """The bed gate removes the bed skills outside the Overworld; the first-perch gate removes hiding."""
    removed: dict[str, set[str]] = {}
    for g in load_gate_catalog():
        for t in g.removes_tags:
            removed.setdefault(t, set()).add(g.id)
    assert "gate.bed.outside_overworld" in removed["uses_bed"]
    assert "gate.dragon.first_perch_in_open" in removed["hide"]
    assert "gate.shelter.geometry" in removed["shelter_1x1"]


def test_preconditions_use_registered_predicates():
    from rsg.core.predicates import default_registry
    from rsg.core.testing import make_view, ok
    from rsg.core.units import Dimension

    reg = default_registry()
    spec = get_skill("survival.set_respawn").spec
    assert spec.preconditions
    for p in spec.preconditions:
        assert p.name in reg.names()
    ow = make_view(dimension=ok(Dimension.OVERWORLD))
    nether = make_view(dimension=ok(Dimension.NETHER))
    assert all(reg.evaluate(p, ow).effective for p in spec.preconditions)
    assert not all(reg.evaluate(p, nether).effective for p in spec.preconditions)
    assert not all(reg.evaluate(p, make_view()).effective for p in spec.preconditions)  # unknown: not offered


def test_reason_codes_registered_and_checked():
    codes = reason_codes()
    assert all(f"survival.{k}" in codes for k in SURVIVAL_REASONS)
    assert survival_reason("corpse_deadline") == "survival.corpse_deadline"
    with pytest.raises(KeyError):
        survival_reason("no_such_reason")


async def test_safe_idle_releases_and_sneaks():
    h = build_test_harness()
    skill = get_skill("survival.seal_in")
    ctx, lease = await h.context(test_call("survival.seal_in"))
    await skill.safe_idle(ctx)
    names = h.actuator.names()
    assert "release_all" in names and "set_keys" in names
    keys = [c[1][0] for c in h.actuator.calls if c[0] == "set_keys"][-1]
    assert keys.sneak is True
    lease.release()
