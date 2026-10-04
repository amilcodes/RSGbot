"""Lazy component factories (the runner's only route to body / arbiter / strategist implementations).

Factories are referenced by string so that importing the runner never imports a
privileged body. In a ruleset AGENT process the import guard refuses ``rsg.bodies.state``
/ ``rsg.bodies.sim`` / ``rsg.bodies.hybrid``, and :func:`check_body_allowed` refuses
them earlier with a clear message (the CLI refuses ``--body state`` with a ruleset run).

Implementation modules must provide these callables (see docs/MODULES.md):

    rsg.bodies.pixel:build_pixel_body(settings, ruleset, clock, bus) -> ComposedBody
    rsg.bodies.state:build_state_body(settings, ruleset, clock, bus, *tokens) -> ComposedBody
    rsg.bodies.sim:build_sim_body(settings, ruleset, clock, bus, scenario=None) -> ComposedBody
    rsg.bodies.hybrid:build_hybrid_body(settings, ruleset, clock, bus, pixel_channels, *tokens) -> ComposedBody
    rsg.arbiter:build_arbiter(kind, settings, ruleset, bus) -> Arbiter
    rsg.strategist:build_strategist(settings, ruleset, bus) -> Strategist
"""

import importlib
from typing import Any, Callable

from .errors import RulesetViolation
from .ruleset import Ruleset, RunMode

BODY_FACTORIES: dict[str, str] = {
    "pixel": "rsg.bodies.pixel:build_pixel_body",
    "state": "rsg.bodies.state:build_state_body",
    "sim": "rsg.bodies.sim:build_sim_body",
    "hybrid": "rsg.bodies.hybrid:build_hybrid_body",
}

ARBITER_FACTORY = "rsg.arbiter:build_arbiter"
STRATEGIST_FACTORY = "rsg.strategist:build_strategist"

ALLOWED_BODIES: dict[RunMode, frozenset[str]] = {
    RunMode.RULESET_PAUSE: frozenset({"pixel"}),
    RunMode.RULESET_REALTIME: frozenset({"pixel"}),
    RunMode.REHEARSAL: frozenset({"state", "hybrid"}),
    RunMode.TEACHER: frozenset({"state", "hybrid"}),
    RunMode.TRAINING: frozenset({"pixel", "state", "sim", "hybrid"}),
    RunMode.VALIDATION: frozenset({"pixel", "state", "hybrid"}),
    RunMode.EVAL_POSTRUN: frozenset(),
    RunMode.OFFLINE_SIM: frozenset({"sim"}),
}


def check_body_allowed(body_kind: str, ruleset: Ruleset) -> None:
    if body_kind not in BODY_FACTORIES:
        raise ValueError(f"unknown body kind {body_kind!r}")
    if body_kind not in ALLOWED_BODIES[ruleset.mode]:
        raise RulesetViolation(f"body {body_kind!r} is not allowed in mode {ruleset.mode.value!r}")


def load_factory(spec: str) -> Callable[..., Any]:
    module, _, attr = spec.partition(":")
    mod = importlib.import_module(module)
    return getattr(mod, attr)


def body_factory(body_kind: str, ruleset: Ruleset) -> Callable[..., Any]:
    check_body_allowed(body_kind, ruleset)
    return load_factory(BODY_FACTORIES[body_kind])
