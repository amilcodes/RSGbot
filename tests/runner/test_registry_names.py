"""Acceptance tests 3 and 4: every name the frozen core data refers to resolves, and every
gate tag is declared by a skill, or has an explicit exemption naming where scripted code
refuses it (or that only the policy skill could produce it); known gaps are pinned."""

import functools

import pytest

from rsg.core.catalogs import load_alarms, load_gate_catalog, load_invariants
from rsg.core.knowledge import FallbackKind, load_phase_table
from rsg.core.skill import SkillRegistry
from rsg.knowledge import KnowledgeBase
from rsg.motor.policy.actions import PolicyAction
from rsg.motor.policy.scripted import ScriptedPolicy
from rsg.motor.policy.shield import SHIELDED_TAGS
from rsg.runner.registry import GATE_TAG_EXEMPTIONS, KNOWN_GATE_TAG_GAPS, SKILL_NAMESPACES, build_skill_registry, integration_problems, referenced_names


@functools.cache
def kb() -> KnowledgeBase:
    return KnowledgeBase.load()


@functools.cache
def full_registry() -> SkillRegistry:
    return build_skill_registry()


def test_every_namespace_registers_skills():
    names = full_registry().names()
    for ns in ("motor", "reflex", "survival", "overworld", "portal", "nether", "endgame"):
        assert any(n.startswith(ns + ".") for n in names), ns
    assert len(names) >= 90


def test_every_core_data_skill_reflex_and_route_resolves():
    names = set(full_registry().names())
    refs = referenced_names()
    table = load_phase_table()
    fallback_skills = {f.target for f in table.fallbacks if f.kind is FallbackKind.SKILL}
    assert refs.fallback_skills == fallback_skills
    assert fallback_skills <= names
    assert {a.realtime_tier_action for a in load_alarms().alarms} <= names
    assert {e for g in load_gate_catalog() for e in g.exceptions} <= names
    from rsg.supervisor import INVARIANT_ACTIONS

    assert {s for spec in load_invariants() for s in INVARIANT_ACTIONS[spec.id].skills} <= names
    # the route ids the phase table switches to or budgets are all on a phase card
    assert refs.route_ids <= set(kb().cards.all_routes())
    for required in ("overworld.structureless", "portal.cave_lava", "pearls.barter", "pearls.next_source", "pearls.warped_forest_endermen", "pearls.overworld_endermen"):
        assert required in refs.route_ids


def test_card_skills_and_route_skills_are_registered():
    unknown = kb().cards.unknown_skills(full_registry().names())
    assert not any(unknown.values()), unknown


def test_integration_report_is_clean_for_the_full_registry():
    rep = integration_problems(full_registry(), kb().cards, kb().phases)
    assert rep.ok, rep.problems()


def test_every_gate_tag_is_declared_or_refused_in_code():
    """With the Track B policy skill registered, every catalog tag is declared by a skill
    except those no option may ever do, which the motor layer refuses in code."""
    reg = build_skill_registry(policy=ScriptedPolicy([PolicyAction()]))
    declared = {t for s in reg.specs() for t in s.gate_tags}
    catalog = {t for g in load_gate_catalog() for t in g.removes_tags}
    assert catalog - declared <= set(SHIELDED_TAGS)
    rep = integration_problems(reg, kb().cards, kb().phases)
    assert rep.ok and not rep.undeclared_gate_tags
    # the pause-tier registry leaves only policy-only or refused tags unused
    plain = integration_problems(full_registry(), kb().cards, kb().phases)
    assert set(plain.unused_gate_tags) >= set(rep.unused_gate_tags)


def test_a_missing_skill_module_is_reported():
    reg = build_skill_registry(namespaces=tuple(n for n in SKILL_NAMESPACES if n != "endgame"))
    rep = integration_problems(reg, kb().cards, kb().phases)
    assert not rep.ok
    problems = "\n".join(rep.problems())
    assert "endgame.remeasure_stronghold" in problems  # a phases.yaml fallback
    assert "endgame.fill_frames_but_one" in problems  # an invariant action (INV-B)
    assert "endgame.perch_bed" in problems  # a gate exception


def test_unknown_namespace_is_refused():
    with pytest.raises(ValueError):
        build_skill_registry(namespaces=("motor", "telepathy"))


def _catalog_tags() -> set[str]:
    return {t for g in load_gate_catalog() for t in g.removes_tags}


def test_pause_tier_registry_tags_are_declared_exempted_or_known_gaps():
    """The registry a pause-tier run uses (no policy skill): the shield is no argument here."""
    rep = integration_problems(full_registry(), kb().cards, kb().phases)
    assert rep.ok and rep.undeclared_gate_tags == []
    unused = set(rep.unused_gate_tags)
    assert unused == set(rep.exempt_gate_tags) | set(rep.gate_tag_gaps)
    # the known gap is visible, never folded into an exemption
    assert set(rep.gate_tag_gaps) == {"sprint"} == set(KNOWN_GATE_TAG_GAPS)
    assert "sprint" not in GATE_TAG_EXEMPTIONS and "sprint" in rep.summary()
    assert any("survival.threat_response" in w for w in rep.warnings())


def test_exemption_table_is_explicit_and_current():
    catalog = _catalog_tags()
    assert set(GATE_TAG_EXEMPTIONS) <= catalog  # no stale entries for tags the catalog dropped
    for tag, ex in GATE_TAG_EXEMPTIONS.items():
        assert ex.kind in ("primitive", "skill_guard", "policy_only") and ex.where, tag
    # every policy-only behaviour is declared by the policy skill itself
    from rsg.motor.policy.shield import POLICY_ACTION_TAGS

    assert {t for t, ex in GATE_TAG_EXEMPTIONS.items() if ex.kind == "policy_only"} <= set(POLICY_ACTION_TAGS)
    # every exemption is actually used by the pause-tier registry (none is dead weight)
    rep = integration_problems(full_registry(), kb().cards, kb().phases)
    assert set(GATE_TAG_EXEMPTIONS) == set(rep.exempt_gate_tags)


def test_vocabulary_drift_is_an_integration_problem():
    """Tags no registered skill declares and no table entry explains refuse the start."""
    reg = build_skill_registry(namespaces=("motor",))
    rep = integration_problems(reg, kb().cards, kb().phases)
    assert rep.undeclared_gate_tags and not rep.ok
    assert set(rep.undeclared_gate_tags).isdisjoint(GATE_TAG_EXEMPTIONS)
    assert any(p.startswith("gate tag ") for p in rep.problems())
