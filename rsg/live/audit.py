"""The pixel-only audit of a live segment.

The segment process runs under VALIDATION / VALIDATOR, whose provenance rules accept privileged
data. The agent stack must still see pixels only, so every observation that reaches the
WorldModel goes through :class:`PixelOnlyAudit` (a PerceptionPump check). Any reading or extra
whose provenance is not a pixel / audio channel or derived from one is a violation: it is
recorded, published as ``RulesetViolationAttempt`` and the attempt is invalid (the director
halts it). The declared start kit is the one documented exception: it is committed to the
ledger by the director before the stack runs (``WorldModel.seed_declared_inventory``) and is
listed in the audit report as ``declared``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from rsg.core.observation import Observation
from rsg.core.provenance import DERIVED_PROVENANCES, PIXEL_PROVENANCES, Provenance

ALLOWED: frozenset[Provenance] = PIXEL_PROVENANCES | DERIVED_PROVENANCES


@dataclass
class PixelOnlyAudit:
    """PerceptionPump observation check: pixel provenance only."""

    on_violation: Callable[[str], Any] | None = None
    observations: int = 0
    readings: int = 0
    violations: list[str] = field(default_factory=list)
    provenances: dict[str, int] = field(default_factory=dict)
    declared: list[str] = field(default_factory=list)

    def __call__(self, obs: Observation) -> None:
        self.observations += 1
        items: list[tuple[str, Any]] = [(getattr(ch, "value", str(ch)), r) for ch, r in obs.readings.items()]
        items += [(f"extra:{k}", r) for k, r in (getattr(obs, "extras", None) or {}).items()]
        for name, r in items:
            prov = getattr(r, "provenance", None)
            if prov is None:
                continue
            self.readings += 1
            self.provenances[str(getattr(prov, "value", prov))] = self.provenances.get(str(getattr(prov, "value", prov)), 0) + 1
            if prov not in ALLOWED:
                msg = f"{name}: provenance {getattr(prov, 'value', prov)} from {getattr(r, 'source', '?')}"
                self.violations.append(msg)
                if self.on_violation is not None and len(self.violations) == 1:
                    self.on_violation(msg)

    def note_declared(self, what: str) -> None:
        self.declared.append(what)

    @property
    def ok(self) -> bool:
        return not self.violations

    def report(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "observations": self.observations,
            "readings": self.readings,
            "provenances": dict(sorted(self.provenances.items())),
            "violations": self.violations[:50],
            "declared": self.declared,
        }


__all__ = ["ALLOWED", "PixelOnlyAudit"]
