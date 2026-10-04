"""Skill calls and their observed outcomes.

Every skill returns an :class:`Outcome` with a status, a registered reason code and the
evidence perception saw afterwards. Validation:

* SUCCEEDED and PARTIAL require at least one non-derived evidence item; the supervisor
  additionally checks ``outcome.credited_in(mode)`` before crediting progress, so
  StateBody/SimBody evidence never counts in a ruleset run.
* UNVERIFIED means "the action ran but perception could not confirm the result"; the
  supervisor treats it as a failure.
* UNAVAILABLE is the one shared path for unbuilt / unconfigured dependencies; its
  reason must be ``core.not_configured`` or ``core.unavailable``.

Reason codes are namespaced (``core.timeout``, ``portal.cobble_result``) and must be
registered with :func:`register_reason_codes` by the module that emits them.
"""

import re
import uuid
from enum import StrEnum
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import NotConfigured
from .evidence import Evidence
from .ledger import LedgerDelta
from .predicates import PredicateSpec
from .ruleset import RunMode
from .stamp import Stamp


class OutcomeStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNVERIFIED = "unverified"
    UNAVAILABLE = "unavailable"

    @property
    def is_success(self) -> bool:
        return self is OutcomeStatus.SUCCEEDED


REASON_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
_REASONS: dict[str, str] = {}


def register_reason_codes(namespace: str, codes: Mapping[str, str]) -> None:
    """Register ``{name: description}`` as ``namespace.name`` reason codes (idempotent)."""
    for name, desc in codes.items():
        code = f"{namespace}.{name}"
        if not REASON_CODE_RE.match(code):
            raise ValueError(f"bad reason code {code!r}")
        if code in _REASONS and _REASONS[code] != desc:
            raise ValueError(f"reason code {code!r} already registered with a different description")
        _REASONS[code] = desc


def reason_registered(code: str) -> bool:
    return code in _REASONS


def reason_codes() -> dict[str, str]:
    return dict(_REASONS)


register_reason_codes(
    "core",
    {
        "ok": "completed as intended, confirmed by evidence",
        "timeout": "tick budget exceeded",
        "aborted": "an abort condition of the call became true",
        "preempted": "body lease revoked by a higher-priority owner",
        "cancelled": "cancelled by the supervisor or operator",
        "not_configured": "a required external dependency is not enabled",
        "unavailable": "a dependency is configured but unavailable right now",
        "world_paused": "a world-time primitive was called while paused",
        "exception": "unexpected exception inside the skill",
        "evidence_missing": "perception could not confirm the result",
        "precondition_failed": "a precondition did not hold at start",
        "gate_blocked": "a hard-safety gate removed the option",
        "input_denied": "an input was on the ruleset denylist",
        "verification_failed": "post-hoc perception contradicted the expected result",
        "death": "the player died during the skill",
        "stale_directive": "the directive behind the call was for an earlier stage",
        "no_progress": "no measurable progress within the skill's own window",
        "partial_progress": "some but not all of the target was achieved",
    },
)


class Issuer(StrEnum):
    ARBITER = "arbiter"
    SUPERVISOR = "supervisor"
    STRATEGIST = "strategist"
    REFLEX = "reflex"
    OPERATOR = "operator"
    SCENARIO = "scenario"
    TEST = "test"


class SkillCall(BaseModel):
    """One skill invocation: name, params, tick budget, abort conditions, provenance of the decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    skill: str
    params: dict[str, Any] = Field(default_factory=dict)
    tick_budget: int = Field(gt=0)
    abort_conditions: tuple[PredicateSpec, ...] = ()
    issued_by: Issuer
    directive_id: str | None = None
    stage_epoch: int = Field(ge=0)
    created: Stamp | None = None


class Outcome(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    call_id: str
    skill: str
    status: OutcomeStatus
    reason: str
    evidence: tuple[Evidence, ...] = ()
    ticks_used: int | None = None
    wall_ms: float | None = None
    ledger_deltas: tuple[LedgerDelta, ...] = ()  # proposals; the WorldModel commits on evidence
    detail: str = ""
    retryable: bool = False

    @field_validator("reason")
    @classmethod
    def _registered(cls, v: str) -> str:
        if not reason_registered(v):
            raise ValueError(f"reason code {v!r} is not registered")
        return v

    @model_validator(mode="after")
    def _evidence_rules(self) -> "Outcome":
        if self.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
            if not any(not e.is_derived for e in self.evidence):
                raise ValueError(f"{self.status.value} requires observational (non-derived) evidence")
        if self.status is OutcomeStatus.UNAVAILABLE and self.reason not in ("core.not_configured", "core.unavailable"):
            raise ValueError("UNAVAILABLE outcomes use reason core.not_configured or core.unavailable")
        return self

    def credited_in(self, mode: RunMode) -> bool:
        """True only for SUCCEEDED with at least one evidence item the mode accepts."""
        return self.status.is_success and any(e.accepted_in(mode) for e in self.evidence)

    # -- constructors -------------------------------------------------------------------------------
    @classmethod
    def succeeded(cls, call: SkillCall, evidence: list[Evidence] | tuple[Evidence, ...], **kw: Any) -> "Outcome":
        return cls(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.SUCCEEDED, reason="core.ok", evidence=tuple(evidence), **kw)

    @classmethod
    def failed(cls, call: SkillCall, reason: str, detail: str = "", **kw: Any) -> "Outcome":
        return cls(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.FAILED, reason=reason, detail=detail, **kw)

    @classmethod
    def cancelled(cls, call: SkillCall, reason: str = "core.cancelled", detail: str = "", **kw: Any) -> "Outcome":
        return cls(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.CANCELLED, reason=reason, detail=detail, **kw)

    @classmethod
    def unverified(cls, call: SkillCall, detail: str = "", **kw: Any) -> "Outcome":
        return cls(
            call_id=call.call_id, skill=call.skill, status=OutcomeStatus.UNVERIFIED, reason="core.evidence_missing", detail=detail, **kw
        )

    @classmethod
    def unavailable(cls, call: SkillCall, exc: NotConfigured | Exception | None = None, **kw: Any) -> "Outcome":
        reason = "core.not_configured" if isinstance(exc, NotConfigured) else "core.unavailable"
        return cls(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.UNAVAILABLE, reason=reason, detail=str(exc or ""), **kw)
