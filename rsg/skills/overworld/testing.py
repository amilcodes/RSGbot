"""Test stand-ins for the Overworld and portal skills (never used at run time).

* :func:`with_validated` returns a copy of a fact base with one fact validated to a measured
  value (as a VALIDATION-role overlay would), e.g. the golem pillar height V13 settled at 3;
* :func:`record_structure` proposes and accepts a structure record the way the WorldModel would
  after a survey (hand-built test worlds have no survey behind them).
"""

from __future__ import annotations

from typing import Any

from rsg.core.knowledge import FactBase, ValidationResult
from rsg.core.ledger import CoordinateBook, CoordKind, WriterKey
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.core.version import TICKS_PER_SECOND


def with_validated(facts: FactBase, fact_id: str, value: Any, validation_id: str = "V00") -> FactBase:
    """``facts`` with ``fact_id`` validated at ``value`` (other overlays are not carried over)."""
    overlay = ValidationResult(fact_id=fact_id, validation_id=validation_id, status="validated", measured_value=value, evidence_refs=("test",), date="2026-10-04", scenario="test")
    return FactBase([facts.get(i) for i in facts.ids()], [overlay])


def record_structure(coords: CoordinateBook, writer: WriterKey, kind: CoordKind, pos: tuple[float, float, float], *, now_tick: int = 0, attrs: dict[str, Any] | None = None) -> str:
    """Propose and accept a structure record (SIM provenance) as the WorldModel would."""
    eid = coords.propose(kind, Dimension.OVERWORLD, Vec3(*pos), confidence=0.9, provenance=Provenance.SIM, stamp=Stamp(tick=now_tick, wall=now_tick / TICKS_PER_SECOND), proposer="test", attrs=attrs or {})
    coords.accept(eid, key=writer)
    return eid


__all__ = ["record_structure", "with_validated"]
