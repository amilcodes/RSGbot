"""rsg.gates (M11): hard-safety gates, gate predicates and the option generator.

Hard safety rules are option-REMOVING gates in code, never prompt lines. This package
implements every entry of the frozen catalog ``rsg/core/data/gates.yaml``:

    registry.py    GateRegistry: binds one Gate per catalog entry, evaluates, publishes GateBlocked
    predicates.py  every ``gates.*`` predicate (fail closed), with args built from facts and policy
    options.py     GatedOptionGenerator: candidates -> filters -> gates -> scored OptionSet (logged)
    signals.py     the WorldView extras keys / payloads the predicates read (producer contract)
    policy.py      GatePolicy (catalog-rule geometry) and the danger / confident / verified levels
    testing.py     builders for gate scenarios (tests only)

Typical wiring (runner / supervisor)::

    gates = GateRegistry(facts, predicates, bus=bus, risk_policy=directive_gate.policy_in_force)
    generator = GatedOptionGenerator(gates, bus, guide=phase_guide, capabilities=body.capabilities)
    option_set = generator.options(view, directive, skills, forced=forced, routes=active_routes)
"""

from .options import (
    ForcedOption,
    GatedOptionGenerator,
    OptionScoring,
    OptionSource,
    PhaseGuide,
    StaticPhaseGuide,
)
from .policy import GatePolicy
from .predicates import GATE_PREDICATE_NAMES, GATE_PREDICATES, register_gate_predicates
from .registry import (
    GATE_IMPLEMENTATIONS,
    CatalogGate,
    GateEvaluation,
    GateRegistry,
    PiglinDisturbanceGate,
    missing_exception_skills,
    undeclared_gate_tags,
)

__all__ = [
    "CatalogGate",
    "ForcedOption",
    "GATE_IMPLEMENTATIONS",
    "GATE_PREDICATES",
    "GATE_PREDICATE_NAMES",
    "GateEvaluation",
    "GatePolicy",
    "GateRegistry",
    "GatedOptionGenerator",
    "OptionScoring",
    "OptionSource",
    "PhaseGuide",
    "PiglinDisturbanceGate",
    "StaticPhaseGuide",
    "missing_exception_skills",
    "register_gate_predicates",
    "undeclared_gate_tags",
]
