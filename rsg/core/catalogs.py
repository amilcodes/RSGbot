"""Loaders for the frozen core data catalogs in rsg/core/data/.

    facts_core.yaml          safety-relevant 1.16.1 facts incl. version deltas  -> FactBase
    phases.yaml              nine phases: exit gates, budgets, deadlines, fallbacks -> PhaseTable
    validation_facts.yaml    the 21 facts needing a 1.16.1 test world             -> ValidationFactSpec
    rejected_claims.yaml     guide errors, corrupted values, superseded design items
    gates.yaml               hard-safety gate catalog                              -> GateSpec
    invariants.yaml          supervisor invariants INV-A..INV-G                    -> InvariantSpec
    alarms.yaml              watchdog alarms with per-tier actions                 -> AlarmTable
    benchmarks.yaml          death prior, Elo-band splits, pass bars, campaigns    -> dict

Changes to these files are core changes (one owner; see docs/MODULES.md).
"""

from pathlib import Path
from typing import Any

import yaml

from .gates import GateSpec
from .knowledge import CORE_DATA_DIR, load_phase_table, load_rejected_claims, load_validation_facts
from .supervision import AlarmTable, InvariantSpec
from .version import GAME_VERSION

__all__ = [
    "CORE_DATA_DIR",
    "load_alarms",
    "load_benchmarks",
    "load_gate_catalog",
    "load_invariants",
    "load_phase_table",
    "load_rejected_claims",
    "load_validation_facts",
]


def _load(name: str) -> Any:
    with (CORE_DATA_DIR / name).open(encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    if doc.get("version") != GAME_VERSION:
        raise ValueError(f"{name} must be pinned to {GAME_VERSION}")
    return doc


def load_gate_catalog(path: Path | str | None = None) -> list[GateSpec]:
    doc = _load("gates.yaml") if path is None else yaml.safe_load(Path(path).read_text())
    gates = [GateSpec.model_validate(g) for g in doc["gates"]]
    ids = [g.id for g in gates]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate gate ids")
    return gates


def load_invariants() -> list[InvariantSpec]:
    return [InvariantSpec.model_validate(i) for i in _load("invariants.yaml")["invariants"]]


def load_alarms() -> AlarmTable:
    return AlarmTable.model_validate(_load("alarms.yaml"))


def load_benchmarks() -> dict[str, Any]:
    return _load("benchmarks.yaml")
