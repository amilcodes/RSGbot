"""What a primitive returns: an observed result with evidence, never an assumed one.

:class:`MotorResult` is the primitives' return type. It converts to a core
:class:`~rsg.core.outcome.Outcome` with :meth:`MotorResult.to_outcome`:

* ``ok`` with at least one non-derived evidence item  -> SUCCEEDED (``core.ok``);
* ``ok`` without such evidence                         -> UNVERIFIED (``core.evidence_missing``);
* not ``ok`` but ``partial`` with evidence             -> PARTIAL (the failure reason is kept);
* otherwise                                            -> FAILED with the primitive's reason.

The conversion can never upgrade a result: core's Outcome validator refuses SUCCEEDED and
PARTIAL without observational evidence, and the supervisor still checks
``outcome.credited_in(mode)`` (SIM / STATE evidence never counts in a ruleset run).
"""

from __future__ import annotations

from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.evidence import Evidence
from rsg.core.ledger import LedgerDelta
from rsg.core.outcome import Outcome, OutcomeStatus, SkillCall, reason_registered


class MotorResult(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    ok: bool
    reason: str = "core.ok"
    evidence: tuple[Evidence, ...] = ()
    detail: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    deltas: tuple[LedgerDelta, ...] = ()
    partial: bool = False
    ticks: int | None = None

    @field_validator("reason")
    @classmethod
    def _registered(cls, v: str) -> str:
        if not reason_registered(v):
            raise ValueError(f"reason code {v!r} is not registered")
        return v

    # -- constructors ------------------------------------------------------------------------------------------
    @classmethod
    def success(cls, evidence: Iterable[Evidence | None], detail: str = "", **kw: Any) -> "MotorResult":
        return cls(ok=True, reason="core.ok", evidence=tuple(e for e in evidence if e is not None), detail=detail, **kw)

    @classmethod
    def failure(cls, reason: str, detail: str = "", evidence: Iterable[Evidence | None] = (), **kw: Any) -> "MotorResult":
        return cls(ok=False, reason=reason, evidence=tuple(e for e in evidence if e is not None), detail=detail, **kw)

    # -- queries -------------------------------------------------------------------------------------------------
    @property
    def verified(self) -> bool:
        """``ok`` and backed by at least one observational (non-derived) evidence item."""
        return self.ok and any(not e.is_derived for e in self.evidence)

    def with_data(self, **data: Any) -> "MotorResult":
        return self.model_copy(update={"data": {**self.data, **data}})

    def merged_evidence(self, *others: "MotorResult") -> tuple[Evidence, ...]:
        out = list(self.evidence)
        for o in others:
            out.extend(o.evidence)
        return tuple(out)

    def to_outcome(self, call: SkillCall, **kw: Any) -> Outcome:
        observational = any(not e.is_derived for e in self.evidence)
        common = dict(call_id=call.call_id, skill=call.skill, evidence=self.evidence, ledger_deltas=self.deltas, detail=self.detail[:500])
        common.update(kw)
        if self.ok and observational:
            return Outcome(status=OutcomeStatus.SUCCEEDED, reason="core.ok", **common)
        if self.ok:
            return Outcome(status=OutcomeStatus.UNVERIFIED, reason="core.evidence_missing", **common)
        if self.partial and observational:
            return Outcome(status=OutcomeStatus.PARTIAL, reason=self.reason, **common)
        if self.reason in ("core.cancelled", "core.preempted", "core.aborted"):
            return Outcome(status=OutcomeStatus.CANCELLED, reason=self.reason, **common)
        if self.reason in ("core.not_configured", "core.unavailable"):
            return Outcome(status=OutcomeStatus.UNAVAILABLE, reason=self.reason, **common)
        return Outcome(status=OutcomeStatus.FAILED, reason=self.reason, retryable=self.data.get("retryable", False) is True, **common)
