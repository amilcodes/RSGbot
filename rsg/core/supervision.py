"""Supervisor-facing schemas: invariants and the alarm -> action table.

Invariants (rsg/core/data/invariants.yaml, INV-A..INV-G) are code predicates the
supervisor evaluates at 1 Hz; the models cannot change them. Alarms
(rsg/core/data/alarms.yaml) are evaluated by the watchdog at frame rate; the action
depends on the timing tier: PAUSE in the pause tier (the planner then decides with the
world frozen), a scripted reflex skill in the realtime tier.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .ruleset import TimingTier


class InvariantSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # INV-A .. INV-G
    title: str
    rule: str
    check: str  # predicate name the supervisor registers (supervisor.inv_*)
    on_violation: str  # action the supervisor takes
    cadence_hz: float = 1.0
    source_url: str
    status: Literal["cited", "recommendation"]
    supersedes: tuple[str, ...] = ()  # rejected_claims ids


class InvariantResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    invariant_id: str
    holds: bool | None  # None = undeterminable now (logged, re-checked)
    detail: str = ""
    required_action: str | None = None


class AlarmTrigger(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["health_drop", "health_below", "subtitle", "hazard", "overlay", "air_below", "falling", "detection"]
    params: dict[str, Any] = Field(default_factory=dict)


class AlarmSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    trigger: AlarmTrigger
    pause_tier_action: Literal["pause"]
    realtime_tier_action: str  # reflex skill name (rsg.motor.reflexes / rsg.skills.survival)
    source_url: str
    status: Literal["cited", "recommendation", "untested"]
    notes: str = ""

    def action_for(self, tier: TimingTier) -> str:
        return "pause" if tier is TimingTier.PAUSE else self.realtime_tier_action


class AlarmTable(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    alarms: tuple[AlarmSpec, ...]

    def get(self, alarm_id: str) -> AlarmSpec:
        return next(a for a in self.alarms if a.id == alarm_id)
