"""Every catalog entry has an implementation and every gates.* predicate is registered."""

import pytest

from rsg.core.catalogs import load_gate_catalog, load_phase_table
from rsg.core.knowledge import FactBase
from rsg.core.predicates import OnUnknown, PredicateRegistry, default_registry
from rsg.gates import GATE_IMPLEMENTATIONS, GateRegistry, register_gate_predicates
from rsg.gates import signals as S
from rsg.gates.policy import GatePolicy
from rsg.gates.predicates import ARG_BUILDERS, GATE_PREDICATE_NAMES, GATE_PREDICATES, ArgContext, build_args
from rsg.gates.registry import missing_exception_skills, undeclared_gate_tags
from rsg.gates.testing import make_spec
from rsg.core.directive import RiskPolicy

CATALOG = load_gate_catalog()


@pytest.fixture(scope="module")
def facts() -> FactBase:
    return FactBase.load_core()


def test_every_catalog_id_has_an_explicit_implementation(facts):
    reg = GateRegistry(facts)
    assert set(GATE_IMPLEMENTATIONS) == {g.id for g in CATALOG}
    assert reg.unmapped_ids() == []
    assert reg.ids() == [g.id for g in CATALOG]
    for gate in reg.gates:
        assert gate.spec in CATALOG


def test_every_gates_predicate_in_the_catalog_is_registered(facts):
    reg = GateRegistry(facts)
    assert reg.missing_predicates() == []
    referenced = {g.predicate for g in CATALOG} | {g.exception_predicate for g in CATALOG if g.exception_predicate}
    gates_refs = {r for r in referenced if r.startswith("gates.")}
    assert gates_refs <= GATE_PREDICATE_NAMES
    assert gates_refs <= set(reg.predicates.names())
    # every non-gates predicate the catalog uses is a core predicate
    assert {r for r in referenced if not r.startswith("gates.")} <= set(default_registry().names())


def test_every_gates_predicate_has_an_arg_builder_and_builds_from_core_facts(facts):
    ctx = ArgContext(facts, RiskPolicy(), GatePolicy())
    for name in GATE_PREDICATE_NAMES:
        assert name in ARG_BUILDERS, name
        args = build_args(name, ctx)
        assert args["min_confidence"] == RiskPolicy().min_perception_confidence


def test_gate_predicates_fail_closed_and_exceptions_fail_open_by_default():
    reg = register_gate_predicates(PredicateRegistry())
    exception_names = {g.exception_predicate for g in CATALOG if g.exception_predicate}
    for p in GATE_PREDICATES:
        assert p.name in reg.names()
        expected = OnUnknown.FALSE if p.name in exception_names else OnUnknown.TRUE
        assert p.on_unknown is expected, p.name
        assert p.exception == (p.name in exception_names)


def test_registration_is_idempotent_and_refuses_foreign_implementations():
    reg = register_gate_predicates(default_registry())
    register_gate_predicates(reg)  # second time: no error
    foreign = PredicateRegistry()
    foreign.register("gates.near_edge", lambda v, a: False, "weakened")
    with pytest.raises(ValueError, match="foreign"):
        register_gate_predicates(foreign)


def test_catalog_tags_are_in_the_vocabulary():
    used = {t for g in CATALOG for t in g.removes_tags}
    assert used <= S.GATE_TAG_VOCABULARY
    assert S.COMBAT_TAGS <= S.GATE_TAG_VOCABULARY


def test_catalog_facts_exist_in_the_core_fact_base(facts):
    for g in CATALOG:
        for fid in g.fact_ids:
            assert fid in facts, (g.id, fid)


def test_milestone_ids_used_by_predicates_exist_in_the_phase_table():
    table = load_phase_table()
    all_ms = {m for p in table.phases for m in p.milestones}
    for ms in (S.MS_GOLD_BOOTS_ON, S.MS_END_INSIDE_RING, S.MS_CRYSTALS_CLEARED, S.MS_FIRST_PERCH, S.MS_DRAGON_KILLED):
        assert ms in all_ms, ms
    assert S.DRAGON_PHASE in {p.id.value for p in table.phases}


def test_extras_keys_are_namespaced_and_typed():
    keys = [v for k, v in vars(S).items() if k.startswith("EXTRA_")]
    assert len(keys) == len(set(keys)) == len(S.PAYLOAD_MODELS)
    for k in keys:
        assert "." in k and k == k.lower()
        assert k in S.PAYLOAD_MODELS


def test_bastion_types_fact_names_stables(facts):
    assert S.STABLES in facts.value("bastion.types").value


def test_integration_helpers_report_missing_tags_and_exception_skills():
    specs = [make_spec("endgame.perch_bed", tags=["uses_bed"])]
    missing = undeclared_gate_tags(specs)
    assert "uses_bed" not in missing and "sword" in missing
    all_tags = [make_spec(f"x.t{i}", tags=[t]) for i, t in enumerate(sorted(S.GATE_TAG_VOCABULARY))]
    assert undeclared_gate_tags(all_tags) == set()
    assert missing_exception_skills(["endgame.perch_bed"]) == {
        "endgame.caged_crystal",
        "nether.enderman_cell_hunt",
        "overworld.enderman_cell_hunt",
    }
