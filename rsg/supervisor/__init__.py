"""rsg.supervisor (M16): the code supervisor that keeps the run honest and moving.

    Supervisor          one per run: MilestoneLedger writer, phase and stage epoch, directive and
                        risk policy in force; ``tick(view)`` at 1 Hz -> forced actions, re-plans,
                        terminal status
    MilestoneClock      phases.yaml: exit gates, sub-routes, the five deadline kinds -> fallbacks;
                        thresholds move only inside their bounds; never deleted
    AntiStall           no ledger progress -> re-plan, scripted fallback, route change, STALLED
    LoopDetector        same call failing K=3 times; no displacement while moving
    InvariantMonitor    INV-A..G as supervisor.inv_* checks with their on_violation actions
    AlarmWatchdog       alarms.yaml at frame rate; thresholds from the risk policy in force;
                        pause (pause tier) or reflex (realtime tier)
    DirectiveGate       stale / out-of-bounds / un-offered parts dropped; risk policy applied
    DeathHandler        attribution into DeathRecord; death recovery, re-entry or re-plan
    MilestoneCrediter   milestones only on evidence the run mode accepts
    Executive           the decision loop: view -> forced -> options -> arbiter -> run_skill_call

``register_supervisor_predicates`` registers every ``supervisor.*`` predicate named in
``phases.yaml`` and ``invariants.yaml``. The supervisor never imports the strategist, the
runner or a body; tests drive it with SimBody and the core test doubles.
"""

from .actions import ActionQueue, ActionSource, ForcedAction
from .alarms import AlarmHit, AlarmWatchdog, SubtitleMatcher, resolve_risk_params, validate_alarm
from .clock import (
    ClockReport,
    DeadlineAdjustmentRejected,
    DeadlineState,
    ExitGateStatus,
    FallbackRequest,
    MilestoneClock,
)
from .config import (
    DEFAULT_STALL_FALLBACKS,
    AlarmConfig,
    ClockConfig,
    DeathConfig,
    ExecutiveConfig,
    InvariantConfig,
    StallConfig,
    SupervisorConfig,
    SupervisorPolicy,
)
from .context import ExitGateChecker, RouteState, SupervisorContext
from .deaths import DeathDecision, DeathEpisode, DeathHandler
from .directives import DirectiveGate, DirectiveVerdict
from .events import (
    SUPERVISOR_REASONS,
    CancelWithheld,
    DeadlineAdjusted,
    DeadlineNotForced,
    DeadlineSatisfied,
    DeathAttributed,
    DirectivePartDropped,
    ExecutiveError,
    ExitGateStatusChanged,
    ForcedActionDropped,
    ForcedActionQueued,
    ForcedOverride,
    MilestoneRefused,
    OptionsRestricted,
    ReflexUnavailable,
    ReflexWithheld,
    RespawnClicked,
    RouteChanged,
    RunCompleted,
    TerminalReached,
)
from .executive import Executive, ExecutiveResult, StepReport
from .invariants import INVARIANT_ACTIONS, INVARIANT_CHECKS, InvariantAction, InvariantMonitor, InvariantVerdict
from .milestones import STATE_CHECKS, MilestoneCrediter
from .predicates import SUPERVISOR_PREDICATES, register_supervisor_predicates
from .signals import SUPERVISOR_PAYLOADS
from .stall import AntiStall, LoopDetector, LoopVerdict, StallVerdict
from .supervisor import PhaseSink, Supervisor, SupervisorReport
from .threats import ThreatFollowUps

__all__ = [
    "DEFAULT_STALL_FALLBACKS",
    "INVARIANT_ACTIONS",
    "INVARIANT_CHECKS",
    "STATE_CHECKS",
    "SUPERVISOR_PAYLOADS",
    "SUPERVISOR_PREDICATES",
    "SUPERVISOR_REASONS",
    "ActionQueue",
    "ActionSource",
    "AlarmConfig",
    "AlarmHit",
    "AlarmWatchdog",
    "SubtitleMatcher",
    "ThreatFollowUps",
    "AntiStall",
    "CancelWithheld",
    "ClockConfig",
    "ClockReport",
    "DeadlineAdjusted",
    "DeadlineAdjustmentRejected",
    "DeadlineNotForced",
    "DeadlineSatisfied",
    "DeadlineState",
    "DeathAttributed",
    "DeathConfig",
    "DeathDecision",
    "DeathEpisode",
    "DeathHandler",
    "DirectiveGate",
    "DirectivePartDropped",
    "DirectiveVerdict",
    "Executive",
    "ExecutiveConfig",
    "ExecutiveError",
    "ExecutiveResult",
    "ExitGateChecker",
    "ExitGateStatus",
    "ExitGateStatusChanged",
    "FallbackRequest",
    "ForcedAction",
    "ForcedActionDropped",
    "ForcedActionQueued",
    "ForcedOverride",
    "InvariantAction",
    "InvariantConfig",
    "InvariantMonitor",
    "InvariantVerdict",
    "LoopDetector",
    "LoopVerdict",
    "MilestoneClock",
    "MilestoneCrediter",
    "MilestoneRefused",
    "OptionsRestricted",
    "PhaseSink",
    "ReflexUnavailable",
    "ReflexWithheld",
    "RespawnClicked",
    "RouteChanged",
    "RouteState",
    "RunCompleted",
    "StallConfig",
    "StallVerdict",
    "StepReport",
    "Supervisor",
    "SupervisorConfig",
    "SupervisorContext",
    "SupervisorPolicy",
    "SupervisorReport",
    "TerminalReached",
    "register_supervisor_predicates",
    "resolve_risk_params",
    "validate_alarm",
]
