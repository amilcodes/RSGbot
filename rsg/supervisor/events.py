"""Supervisor events (namespaced ``supervisor.*``) and reason codes.

The supervisor also publishes the core events it owns: ``PhaseChanged``,
``MilestoneReached``, ``DeadlineExpired``, ``FallbackTriggered``, ``ReplanForced``,
``StallDetected``, ``LoopDetected``, ``InvariantViolated``, ``AlarmRaised``,
``DirectiveReceived`` and ``DirectiveDropped``. The events here add the detail the core
vocabulary has no slot for (route switches, deadline adjustments, forced actions, refused
milestones, death attribution, terminal status). Payloads are plain types so the run log
stays JSONL-serialisable.
"""

from typing import ClassVar

from rsg.core.events import Event
from rsg.core.outcome import register_reason_codes

__all__ = [
    "SUPERVISOR_REASONS",
    "CancelWithheld",
    "DeadlineAdjusted",
    "DeadlineNotForced",
    "DeadlineSatisfied",
    "DeathAttributed",
    "DirectivePartDropped",
    "DirectivePartDropped",
    "ExecutiveError",
    "ExitGateStatusChanged",
    "ForcedActionDropped",
    "ForcedActionQueued",
    "ForcedOverride",
    "MilestoneRefused",
    "OptionsRestricted",
    "ReflexUnavailable",
    "ReflexWithheld",
    "AlarmSuppressed",
    "ThreatAdvisoryQueued",
    "RespawnClicked",
    "RouteChanged",
    "RunCompleted",
    "TerminalReached",
]


SUPERVISOR_REASONS: dict[str, str] = {
    "preempted": "cancelled by the supervisor for a forced action (invariant, death, fallback)",
    "alarm": "cancelled because a watchdog alarm fired (pause tier: the planner decides with the world frozen)",
    "loop": "cancelled because the loop detector fired (same call failing, or no displacement while moving)",
    "phase_changed": "cancelled because the phase changed under the call",
    "terminal": "cancelled because the run reached a terminal status",
}
register_reason_codes("supervisor", SUPERVISOR_REASONS)


class ExitGateStatusChanged(Event):
    """The current phase's exit-gate verdict changed (logged on change only, not every tick)."""

    kind: ClassVar[str] = "supervisor.exit_gate"
    phase: str
    satisfied: bool
    items_satisfied: bool | None
    missing: list[str]
    conditions: dict[str, bool | None]
    blocked_by: list[str]


class RouteChanged(Event):
    """The active sub-route of a phase changed (fallback, directive, stall level 3)."""

    kind: ClassVar[str] = "supervisor.route_changed"
    phase: str
    old: str | None
    new: str | None
    source: str  # "default" | "fallback" | "directive" | "stall" | "phase_start"
    reason: str = ""


class DeadlineAdjusted(Event):
    kind: ClassVar[str] = "supervisor.deadline_adjusted"
    deadline_id: str
    old: float | None
    new: float
    source: str  # directive id or "operator"


class DeadlineSatisfied(Event):
    """A timed deadline's threshold passed while its condition was false: the deadline was met."""

    kind: ClassVar[str] = "supervisor.deadline_satisfied"
    deadline_id: str
    phase: str
    threshold: float | None


class DeadlineNotForced(Event):
    """A deadline (or stall) fallback that forced nothing: held in the early game (``early_game``: no
    stone-or-better pickaxe yet, the deadline stays armed) or a fallback skill whose needs do not hold
    (``infeasible``: reported, never queued). ``ClockConfig.early_game_deadlines`` / ``fallback_needs``."""

    kind: ClassVar[str] = "supervisor.deadline_not_forced"
    deadline_id: str | None
    fallback_id: str | None
    reason: str  # "early_game" | "infeasible"
    skill: str | None = None
    detail: str = ""


class CancelWithheld(Event):
    """A supervisor loop cancel was not applied: the running call made measured progress in the policy's window
    (guarded control; ``Executive.progress_probe``). The loop's replan still reaches the policy."""

    kind: ClassVar[str] = "supervisor.cancel_withheld"
    reason: str  # the cancel reason code, e.g. "supervisor.loop"
    skill: str
    detail: str = ""


class ForcedActionQueued(Event):
    kind: ClassVar[str] = "supervisor.forced_action"
    action_id: str
    source: str
    source_id: str
    skill: str
    priority: int
    preempt: bool = False
    exclusive: bool = False
    reason: str = ""


class ForcedActionDropped(Event):
    kind: ClassVar[str] = "supervisor.forced_action_dropped"
    action_id: str
    skill: str
    source_id: str
    reason: str  # "skill_not_registered" | "gate_blocked" | "attempts_exhausted" | "expired" | "phase_changed" | "resolved" | "invalid_params"
    detail: str = ""


class ForcedOverride(Event):
    """The arbiter chose something else while a forced action was offered: the supervisor's call ran."""

    kind: ClassVar[str] = "supervisor.forced_override"
    forced_skill: str
    arbiter_choice: str | None
    action_id: str


class OptionsRestricted(Event):
    """The executive narrowed an option set (exclusive forced action, loop cool-down)."""

    kind: ClassVar[str] = "supervisor.options_restricted"
    option_set_id: str
    kept: list[str]
    removed: list[tuple[str, str]]


class MilestoneRefused(Event):
    """A milestone was not credited: the evidence was not accepted in this run mode (or absent)."""

    kind: ClassVar[str] = "supervisor.milestone_refused"
    milestone_id: str
    phase: str
    reason: str
    skill: str | None = None


class DirectivePartDropped(Event):
    """One part of a directive was stripped (lenient mode); the rest was accepted."""

    kind: ClassVar[str] = "supervisor.directive_part_dropped"
    directive_id: str
    part: str  # "deadline_adjustments" | "preferred_skills" | "option_bias" | "objectives" | "risk_policy"
    item: str
    reason: str  # "out_of_bounds" | "unknown_skill" | "invalid" | "inactive" | "abandoned_route"


class DeathAttributed(Event):
    kind: ClassVar[str] = "supervisor.death_attributed"
    phase: str | None
    cause: str
    dimension: str | None
    recoverable: bool
    action: str  # "death_recovery" | "respawn_and_reenter" | "replan" | "deadline"
    detail: str = ""


class RespawnClicked(Event):
    kind: ClassVar[str] = "supervisor.respawn_clicked"
    ok: bool
    detail: str = ""


class ReflexUnavailable(Event):
    """A realtime alarm named a reflex that is not registered: keys were released (safe idle) instead."""

    kind: ClassVar[str] = "supervisor.reflex_unavailable"
    alarm_id: str
    reflex: str


class ExecutiveError(Event):
    """An unexpected exception inside one executive or supervisor step (the loop continues)."""

    kind: ClassVar[str] = "supervisor.executive_error"
    step: str
    error: str


class RunCompleted(Event):
    kind: ClassVar[str] = "supervisor.run_completed"
    phase: str
    igt_seconds: float


class TerminalReached(Event):
    kind: ClassVar[str] = "supervisor.terminal"
    outcome: str  # rsg.core.records.AttemptOutcome value
    detail: str = ""


class ReflexWithheld(Event):
    """An alarm's reflex was not offered (pause tier) or run (realtime tier): it needs a perceived threat and there
    was none (``ExecutiveConfig.threat_only_reflexes``). The alarm still paused / re-planned as usual."""

    kind: ClassVar[str] = "supervisor.reflex_withheld"
    alarm_id: str
    reflex: str
    reason: str = ""


class ThreatAdvisoryQueued(Event):
    """A hostile or damage alarm (or the threat response's hand-off) queued a threat-skill advisory."""

    kind: ClassVar[str] = "supervisor.threat_advisory"
    skill: str
    source_id: str
    alarm_ids: list[str]
    cues: int = 0
    paused: bool = False  # the alarm paused the world (presence hits during protected skills do not)
    cancelled: bool = False  # the running call was cancelled for it
    fallback: str | None = None
    absorbed: bool = False  # the hits were absorbed by a fresh queued follow-up or a running threat skill (``skill``): nothing new queued
    explained: str | None = None  # a classless health drop with a non-mob cause (fire, a fall, poison): nothing queued


class AlarmSuppressed(Event):
    """A mob class (or alarm id) is quiet until ``until_tick`` (IGT): its presence alarms will not fire."""

    kind: ClassVar[str] = "supervisor.alarm_suppressed"
    target: str
    until_tick: int
    reason: str = ""
