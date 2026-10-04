"""Unknown readings fail closed; conservative-fact reporting; validation overlays; broken gates."""

import pytest

from rsg.core.catalogs import load_gate_catalog
from rsg.core.directive import RiskPolicy
from rsg.core.events import EventBus, GateBlocked, MemorySink
from rsg.core.gates import GateDecision, GateSpec
from rsg.core.knowledge import FactBase, FactStatus, ValidationResult
from rsg.core.observation import Reading, ReadingStatus
from rsg.core.predicates import PredicateSpec, default_registry
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension
from rsg.core.worldview import WorldView
from rsg.gates import GateRegistry, register_gate_predicates
from rsg.gates import signals as S
from rsg.gates.policy import GatePolicy
from rsg.gates.predicates import GATE_PREDICATES, ArgContext, build_args
from rsg.gates.testing import gate_view, make_spec

CATALOG = load_gate_catalog()
CORE = FactBase.load_core()
EXCEPTIONS = {g.exception_predicate for g in CATALOG if g.exception_predicate}
# Predicates whose value is fully determined by code-owned run memory (milestone ledger, phase,
# coordinate book), which is never "unknown": an empty ledger is a definite answer.
DETERMINATE = {"gates.end_arrival_complete", "gates.first_perch_pending", "gates.container_not_sealed_near_respawn"}
# The one gate that is inactive on an empty ledger by catalog design: before the End arrival
# milestone the arrival procedure itself must path from the platform (outside the ring).
INACTIVE_BEFORE_MILESTONE = {"gates.end_arrival_complete"}


@pytest.mark.parametrize("p", GATE_PREDICATES, ids=lambda p: p.name)
@pytest.mark.parametrize("mode", [RunMode.OFFLINE_SIM, RunMode.RULESET_PAUSE])
def test_every_predicate_fails_closed_on_an_unavailable_view(p, mode):
    reg = register_gate_predicates(default_registry())
    args = build_args(p.name, ArgContext(CORE, RiskPolicy(), GatePolicy()))
    view = WorldView.unavailable(mode)
    res = reg.evaluate(PredicateSpec(name=p.name, args=args), view)
    if p.name in EXCEPTIONS or p.name in INACTIVE_BEFORE_MILESTONE:
        assert res.effective is False
    else:
        assert res.effective is True, p.name
    if p.name in DETERMINATE:
        assert res.value is not None
    if p.name not in DETERMINATE and p.name not in EXCEPTIONS:
        assert res.value is None or res.value is True


@pytest.mark.parametrize(
    "p", [p for p in GATE_PREDICATES if not p.exception and p.name not in INACTIVE_BEFORE_MILESTONE], ids=lambda p: p.name
)
def test_gate_predicates_used_as_bare_abort_conditions_fail_closed(p):
    """Without the fact args (e.g. a skill abort condition) a predicate is unknown -> TRUE."""
    reg = register_gate_predicates(default_registry())
    assert reg.evaluate(PredicateSpec(name=p.name), WorldView.unavailable(RunMode.OFFLINE_SIM)).effective is True


def test_every_dimension_restricted_gate_applies_when_the_dimension_is_unknown():
    reg = GateRegistry(CORE)
    view = gate_view()
    for d in reg.evaluate(view, None, [], publish=False).decisions:
        assert not d.reason.startswith("not applicable"), d.gate_id


def test_low_confidence_dimension_does_not_make_a_gate_inapplicable():
    reg = GateRegistry(CORE)
    low = Reading(value=Dimension.OVERWORLD, status=ReadingStatus.LOW_CONFIDENCE, confidence=0.3, provenance=Provenance.SIM, stamp=Stamp(), source="t")
    pearl = make_spec("endgame.pearl", tags=["pearl_throw"])
    assert "gate.end.never_pearl_over_void" in reg.evaluate(gate_view(dimension=low), None, [pearl], publish=False).blocked_by(pearl.name)


def test_with_no_facts_every_fact_dependent_gate_fails_closed():
    reg = GateRegistry(FactBase([]))
    view = gate_view(dimension=Dimension.NETHER, detections=[], hazards=[])
    piglin_chest = make_spec("nether.loot_chest", tags=["open_chest"])
    ev = reg.evaluate(view, None, [piglin_chest], publish=False)
    d = ev.decision("gate.piglin.no_container_or_gold_near")
    assert d.active and d.removed == (piglin_chest.name,)
    assert d.fact_statuses["piglin.gold_anger_radius"] == "missing" and "args unavailable" in d.reason


def test_an_unregistered_predicate_fails_closed():
    spec = GateSpec(
        id="gate.test.unknown_predicate",
        title="t",
        rule="t",
        removes_tags=("sprint",),
        predicate="gates.does_not_exist",
        source_urls=("https://example.org",),
        status="recommendation",
    )
    reg = GateRegistry(CORE, catalog=[spec])
    assert reg.missing_predicates() == ["gates.does_not_exist"]
    sprint = make_spec("motor.sprint", tags=["sprint"])
    d = reg.evaluate(gate_view(), None, [sprint], publish=False).decision(spec.id)
    assert d.active and d.removed == ("motor.sprint",) and "not registered" in d.reason


def test_exceptions_without_an_exception_predicate_never_apply():
    spec = GateSpec(
        id="gate.test.no_exception_predicate",
        title="t",
        rule="t",
        removes_tags=("sprint",),
        exceptions=("motor.sprint",),
        predicate="core.always",
        source_urls=("https://example.org",),
        status="recommendation",
    )
    reg = GateRegistry(CORE, catalog=[spec])
    d = reg.evaluate(gate_view(), None, [make_spec("motor.sprint", tags=["sprint"])], publish=False).decision(spec.id)
    assert d.removed == ("motor.sprint",)


class _BrokenGate:
    def __init__(self) -> None:
        self.spec = GateSpec(
            id="gate.test.broken",
            title="t",
            rule="t",
            removes_tags=("melee",),
            predicate="core.always",
            source_urls=("https://example.org",),
            status="recommendation",
        )

    def evaluate(self, view, directive, candidates) -> GateDecision:
        raise RuntimeError("boom")


def test_a_gate_that_raises_removes_what_it_targets():
    reg = GateRegistry(CORE, catalog=[])
    reg.add(_BrokenGate())
    with pytest.raises(ValueError):
        reg.add(_BrokenGate())
    melee = make_spec("survival.fight", tags=["melee"])
    ev = reg.evaluate(gate_view(), None, [melee, make_spec("survival.eat")], publish=False)
    assert ev.blocked_by("survival.fight") == ["gate.test.broken"]
    assert [s.name for s in ev.allowed] == ["survival.eat"]


# --- conservative facts and validation overlays ---------------------------------------------------------------


def _with_overlay(fact_id: str, measured, status="validated") -> FactBase:
    return FactBase(
        [CORE.get(i) for i in CORE.ids()],
        overlays=[
            ValidationResult(
                fact_id=fact_id,
                validation_id="V13",
                status=status,
                measured_value=measured,
                evidence_refs=("runs/validation/v13.jsonl",),
                date="2026-10-01",
                scenario="test",
            )
        ],
    )


def _golem_view(height: float):
    return gate_view(
        dimension=Dimension.OVERWORLD,
        extras={S.EXTRA_PILLAR: S.PillarStand(standing_on_top=True, height_blocks=height, built_before_engagement=True)},
    )


def test_conservative_golem_height_until_validated_then_measured_value():
    hit = make_spec("overworld.golem_iron", tags=["attack_golem"])
    before = GateRegistry(CORE).evaluate(_golem_view(3.0), None, [hit], publish=False).decision("gate.golem.pillar_first")
    assert before.active and before.removed == (hit.name,) and before.used_conservative_fact
    after = GateRegistry(_with_overlay("golem.safe_pillar_height", 3)).evaluate(_golem_view(3.0), None, [hit], publish=False)
    d = after.decision("gate.golem.pillar_first")
    assert d.removed == () and not d.used_conservative_fact
    assert d.fact_statuses["golem.safe_pillar_height"] == FactStatus.VALIDATED.value


def test_boat_drops_become_possible_only_after_validation():
    drop = make_spec("overworld.boat_descent", tags=["boat_drop"])
    fb = _with_overlay("boat.fall_immunity_exceptions", [12, 13, 49, 51])
    reg = GateRegistry(fb)
    ok = reg.evaluate(gate_view(dimension=Dimension.OVERWORLD, extras={S.EXTRA_BOAT_DROP_PLAN: 20.0}), None, [drop], publish=False)
    assert ok.blocked_by(drop.name) == []
    bad = reg.evaluate(gate_view(dimension=Dimension.OVERWORLD, extras={S.EXTRA_BOAT_DROP_PLAN: 12.4}), None, [drop], publish=False)
    assert bad.blocked_by(drop.name) == ["gate.boat.untested_drop"]
    unplanned = reg.evaluate(gate_view(dimension=Dimension.OVERWORLD), None, [drop], publish=False)
    assert unplanned.blocked_by(drop.name) == ["gate.boat.untested_drop"]


def test_conflicting_overlay_keeps_the_conservative_value():
    fb = _with_overlay("golem.safe_pillar_height", 3, status="conflicting")
    d = GateRegistry(fb).evaluate(_golem_view(3.0), None, [make_spec("overworld.golem_iron", tags=["attack_golem"])], publish=False)
    assert d.decision("gate.golem.pillar_first").used_conservative_fact


def test_conservative_reporting_matches_catalog_fact_statuses():
    reg = GateRegistry(CORE)
    ev = reg.evaluate(gate_view(), None, [], publish=False)
    for g in CATALOG:
        expected = any(CORE.value(f).used_conservative for f in g.fact_ids)
        assert ev.decision(g.id).used_conservative_fact == expected, g.id
        for f in g.fact_ids:
            assert ev.decision(g.id).fact_statuses[f] == CORE.effective_status(f).value


def test_gate_blocked_events_carry_the_conservative_flag():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    reg = GateRegistry(CORE, bus=bus)
    seal = make_spec("survival.seal_1x1", tags=["shelter_1x1"])
    sprint = make_spec("motor.sprint", tags=["sprint"])
    reg.evaluate(gate_view(dimension=Dimension.OVERWORLD), None, [seal, sprint])
    events = {e.gate_id: e for e in sink.of(GateBlocked)}
    assert events["gate.shelter.geometry"].used_conservative_fact is True
    assert events["gate.shelter.geometry"].removed == ["survival.seal_1x1"]
    assert events["gate.edge.sneak_near_edge"].used_conservative_fact is False
    # nothing removed -> nothing published for that gate
    assert "gate.weapon.no_sword" not in events
    # publish=False suppresses events
    n = len(sink.events)
    reg.evaluate(gate_view(), None, [seal], publish=False)
    assert len(sink.events) == n
