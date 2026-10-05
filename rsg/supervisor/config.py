"""Supervisor tunables.

These are engineering parameters (cadences, debounce windows, retry counts), plus two
pieces of policy geometry that the core data states only in rule text. Game numbers
(thresholds, budgets, deadlines, despawn time, hunger rules) come from ``phases.yaml``,
``alarms.yaml``, the fact base and the risk policy in force, never from here.

Stall fallbacks. ``phases.yaml`` gives each phase deadline-bound fallbacks, but no
"scripted fallback" for the second stall expiry. :data:`DEFAULT_STALL_FALLBACKS` picks,
per phase, the fallback that is a sensible answer to *no progress* (go structureless,
cast at cave lava, step out one region, switch to warped-forest endermen, re-measure,
back to the five-way). Phases whose fallbacks are tactical (fortress: break line of
sight, seal and eat; End arrival: depends on the arrival kind; dragon: respawn) have
none, so their second expiry re-plans again. The tests check that every id exists and
belongs to its phase.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import PhaseId

__all__ = [
    "DEFAULT_MOVEMENT_SKILL_GLOBS",
    "DEFAULT_STALL_FALLBACKS",
    "AlarmConfig",
    "ClockConfig",
    "DeathConfig",
    "ExecutiveConfig",
    "InvariantConfig",
    "StallConfig",
    "SupervisorConfig",
    "SupervisorPolicy",
]


DEFAULT_STALL_FALLBACKS: dict[str, str | None] = {
    PhaseId.OVERWORLD_KIT.value: "ow.go_structureless",
    PhaseId.PORTAL.value: "portal.cave_lava_y10",
    PhaseId.NETHER_SEARCH.value: "nether.step_out_432",
    PhaseId.PEARLS.value: "pearls.warped_forest",
    PhaseId.FORTRESS.value: None,
    PhaseId.EXIT_LOCATE.value: "exit.remeasure",
    PhaseId.STRONGHOLD.value: "stronghold.back_to_five_way",
    PhaseId.END_ARRIVAL.value: None,
    PhaseId.DRAGON.value: None,
}
"""Phase -> fallback id run at the second stall expiry (``None``: re-plan again)."""

DEFAULT_MOVEMENT_SKILL_GLOBS: tuple[str, ...] = (
    "motor.move*",
    "motor.walk*",
    "*.walk_to*",
    "*.travel*",
    "*.goto*",
    "*.tunnel*",
    "*.bridge*",
    "*.staircase*",
    "*.search*",
    "*.step_out*",
    "*.follow*",
    "*.return*",
    "*.approach*",
)
"""Skills whose run should displace the player (the position-variance loop check applies)."""


class _Cfg(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClockConfig(_Cfg):
    tick_interval_ticks: int = Field(20, ge=1)  # 1 Hz at 20 ticks per second of IGT
    condition_rearm_s: float = Field(5.0, ge=0.0)  # a CONDITION deadline re-arms after its condition stayed false this long
    condition_refire_min_s: float = Field(30.0, ge=0.0)  # and never fires again sooner than this after the last fire
    max_phase_advances_per_tick: int = Field(9, ge=1)  # several gates may hold at once (mid-run start)
    following_eyes: bool = False  # exit gates use min_if_following_eyes (16 pearls, 8 rods)


class StallConfig(_Cfg):
    stall_fallbacks: dict[str, str | None] = Field(default_factory=lambda: dict(DEFAULT_STALL_FALLBACKS))
    max_level3_repeats: int = Field(2, ge=1)  # level-3 expiries tolerated before the run is declared STALLED
    movement_skill_globs: tuple[str, ...] = DEFAULT_MOVEMENT_SKILL_GLOBS
    loop_cooldown_s: float = Field(60.0, ge=0.0)  # IGT seconds a looping (skill, params) is withheld from the arbiter
    loop_failure_window_s: float = Field(600.0, gt=0.0)  # failures older than this (IGT) no longer count toward K


class AlarmConfig(_Cfg):
    refire_s: float = Field(3.0, ge=0.0)  # IGT seconds before the same alarm may fire again
    subtitle_fresh_s: float = Field(1.5, ge=0.0)  # a subtitle older than this is a lingering line, not a new event
    fall_reset_samples: int = Field(2, ge=1)  # non-falling samples that end a fall episode
    fall_epsilon_blocks: float = Field(0.05, ge=0.0)


class InvariantConfig(_Cfg):
    repeat_violation_s: float = Field(10.0, ge=0.0)  # IGT seconds between repeated InvariantViolated events
    health_drop_samples: int = Field(3, ge=2)  # INV-E: health strictly dropping over this many 1 Hz samples -> REFLEX


class DeathConfig(_Cfg):
    death_confirm_views: int = Field(2, ge=1)  # consecutive death views that open an episode (no WorldModel Death event)
    auto_respawn: bool = True  # click death.respawn (supervisor lease) when the death screen is up
    respawn_after_views: int = Field(2, ge=1)  # death-screen views seen before clicking
    respawn_retry_s: float = Field(2.0, ge=0.0)  # wall seconds between respawn clicks
    alive_confirm_views: int = Field(2, ge=1)  # alive views that end a death episode
    publish_core_death: bool = False  # publish core Death for view-detected deaths (no WorldModel in the stack)
    unknown_cause_hazard_radius_blocks: float = Field(8.0, ge=0.0)  # unknown cause: a lava/void record this close rules out a corpse run


class ExecutiveConfig(_Cfg):
    pause_for_decisions: Literal["never", "slow_arbiters", "always"] = "slow_arbiters"
    view_timeout_s: float = Field(0.25, ge=0.0)
    monitor_poll_s: float = Field(0.05, gt=0.0)
    idle_sleep_s: float = Field(0.05, ge=0.0)  # wall sleep after a cycle with nothing to run
    replan_min_interval_s: float = Field(5.0, ge=0.0)  # IGT seconds between NO_OPTION re-plan requests
    forced_attempts: int = Field(3, ge=1)  # a forced action failing (or blocked) this often is dropped
    not_configured_after: int = Field(5, ge=1)  # consecutive UNAVAILABLE cycles -> terminal NOT_CONFIGURED
    respect_cap: bool = True  # IGT cap from the ruleset ends the run (TIMEOUT_CAP)
    # Pause tier: reflexes that only work inside a real-time timing window (the water-bucket
    # clutch) are never offered after an alarm pause; the safe route replaces them with nothing.
    pause_tier_reflex_denylist: tuple[str, ...] = ("reflex.water_bucket_save",)


class SupervisorPolicy(_Cfg):
    """Geometry stated in core rule text but not (yet) a fact; see the core change request.

    ``invariants.yaml`` INV-F: a seal-in shelter is two blocks thick or has a 3x3 interior
    (MC-2310 corner hits). These values may only be made stricter.
    """

    shelter_min_wall_thickness_blocks: int = Field(2, ge=2)
    shelter_min_interior_width_blocks: int = Field(3, ge=3)


class SupervisorConfig(_Cfg):
    clock: ClockConfig = ClockConfig()
    stall: StallConfig = StallConfig()
    alarms: AlarmConfig = AlarmConfig()
    invariants: InvariantConfig = InvariantConfig()
    deaths: DeathConfig = DeathConfig()
    executive: ExecutiveConfig = ExecutiveConfig()
    policy: SupervisorPolicy = SupervisorPolicy()
    strict_directives: bool = False  # True: any dropped directive part drops the whole directive
