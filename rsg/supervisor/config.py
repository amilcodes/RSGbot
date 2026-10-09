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

from .sentinel.config import SentinelConfig

__all__ = [
    "DEFAULT_FALLBACK_NEEDS",
    "DEFAULT_MOVEMENT_SKILL_GLOBS",
    "DEFAULT_STALL_FALLBACKS",
    "EARLY_GAME_DEADLINES",
    "PICKAXES",
    "STONE_OR_BETTER_PICKAXES",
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

STONE_OR_BETTER_PICKAXES: tuple[str, ...] = (
    "minecraft:stone_pickaxe",
    "minecraft:iron_pickaxe",
    "minecraft:diamond_pickaxe",
    "minecraft:netherite_pickaxe",
)
PICKAXES: tuple[str, ...] = ("minecraft:wooden_pickaxe", "minecraft:golden_pickaxe", *STONE_OR_BETTER_PICKAXES)

EARLY_GAME_DEADLINES: tuple[str, ...] = ("ow.structure_box", "ow.iron_deadline", "ow.dusk")
"""Deadlines that force nothing in the early game (S1 / S1b, and the same stretch of a full run): while no
stone-or-better pickaxe is verified (inventory or the ``ow.stone_pickaxe`` milestone) they stay armed and do not
fire, so no route switch, staircase or seal-in is pushed over the model's choice (safety cuts 2026-10-09: 8 forced
``staircase_down`` with no pickaxe, 13 structure-box route switches and 2 dusk seal-ins in 24 S1 attempts)."""

DEFAULT_FALLBACK_NEEDS: dict[str, tuple[str, ...]] = {"overworld.staircase_down": PICKAXES}
"""Fallback skill -> items (any one) the verified inventory must hold before the supervisor forces it. A fallback
whose skill is missing them is reported (``supervisor.deadline_not_forced``), never queued: the staircase without a
pickaxe ended ``overworld.no_tool`` every time (25 of 25 in the S1 evidence)."""


class _Cfg(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClockConfig(_Cfg):
    tick_interval_ticks: int = Field(20, ge=1)  # 1 Hz at 20 ticks per second of IGT
    condition_rearm_s: float = Field(5.0, ge=0.0)  # a CONDITION deadline re-arms after its condition stayed false this long
    condition_refire_min_s: float = Field(30.0, ge=0.0)  # and never fires again sooner than this after the last fire
    max_phase_advances_per_tick: int = Field(9, ge=1)  # several gates may hold at once (mid-run start)
    following_eyes: bool = False  # exit gates use min_if_following_eyes (16 pearls, 8 rods)
    # early game: these deadlines stay armed (never fire) until one of `early_game_ends_with` is verified; () = off
    early_game_deadlines: tuple[str, ...] = EARLY_GAME_DEADLINES
    early_game_ends_with: tuple[str, ...] = STONE_OR_BETTER_PICKAXES
    # a deadline / stall fallback skill is forced only when its needs hold (else reported, not queued); {} = off
    fallback_needs: dict[str, tuple[str, ...]] = Field(default_factory=lambda: dict(DEFAULT_FALLBACK_NEEDS))


class StallConfig(_Cfg):
    stall_fallbacks: dict[str, str | None] = Field(default_factory=lambda: dict(DEFAULT_STALL_FALLBACKS))
    max_level3_repeats: int = Field(2, ge=1)  # level-3 expiries tolerated before the run is declared STALLED
    movement_skill_globs: tuple[str, ...] = DEFAULT_MOVEMENT_SKILL_GLOBS
    loop_cooldown_s: float = Field(60.0, ge=0.0)  # IGT seconds a looping (skill, params) is withheld from the arbiter
    loop_failure_window_s: float = Field(600.0, gt=0.0)  # failures older than this (IGT) no longer count toward K


class AlarmConfig(_Cfg):
    refire_s: float = Field(3.0, ge=0.0)  # IGT seconds before the same alarm may fire again (per-alarm refire_s overrides)
    subtitle_fresh_s: float = Field(1.5, ge=0.0)  # a subtitle older than this is a lingering line, not a new event (per-alarm max_age_s overrides)
    hostile_quiet_s: float = Field(30.0, ge=0.0)  # IGT quiet window (presence lines only) for a mob class after the threat response resolved it
    quiet_radius_blocks: float = Field(2.0, gt=0.0)  # the quiet window ends once the player moves this far from where it opened
    explained_damage_s: float = Field(1.5, ge=0.0)  # a landing (fall damage) this recent explains a classless health drop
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
    # Alarms whose advisory (pause tier) and follow-up (realtime tier, after the reflex) is a
    # skill rather than the alarm's reflex: alarm-id glob -> skill. Used only when the skill is
    # registered; otherwise the reflex is offered as before.
    alarm_advisories: dict[str, str] = Field(
        default_factory=lambda: {
            "alarm.hostile.*": "survival.threat_response",
            "alarm.health_drop": "survival.threat_response",
            "alarm.hit_taken": "survival.threat_response",
            "alarm.low_health": "survival.threat_response",
            "alarm.creeper_hiss": "survival.threat_response",
        }
    )
    # Skills that handle hostile and damage alarms themselves while they run (they watch the
    # subtitles and the health): a hit of a mob class the running call covers (its cues, its target,
    # its pillar classes) or a classless damage hit neither pauses nor cancels them. Any other class
    # at attack severity (a creeper hiss during a zombie fight, a skeleton's shot) pauses and cancels
    # them like any other skill (``threats.absorbed_by_running``).
    threat_skills: tuple[str, ...] = ("survival.threat_response", "survival.fight_threat", "survival.pillar_fight")
    # A presence-only hostile hit (an ambient groan, footsteps) while one of these runs does not
    # pause or cancel it: the advisory is queued for the next decision instead.
    presence_no_interrupt_globs: tuple[str, ...] = (
        "survival.threat_response",
        "survival.fight_threat",
        "survival.pillar_fight",
        "survival.seal*",
        "survival.reinforce_shelter",
        "survival.sleep_or_seal_in",
        "nether.*bunker*",
        "nether.*blaze*",
        "endgame.*",
    )
    realtime_follow_up: bool = True  # realtime tier: after the reflex, offer the advisory skill for the next decision
    # reflexes an alarm offers (pause tier) or runs (realtime tier) only with a perceived threat (a hostile alarm,
    # detection or fresh subtitle, or damage no fall / fire / poison explains: threats.threat_perceived); low health or a
    # fall alone never backs the player away (safety cuts 2026-10-09). () = the old rule
    threat_only_reflexes: tuple[str, ...] = ("reflex.retreat_and_eat",)
    # Realtime tier: run the threat skill itself as the reflex of hostile and damage alarms (REFLEX lease,
    # mode "realtime") instead of the alarm's scripted reflex (reflex.retreat_and_eat backs away, which in a
    # 1-wide tunnel only gives the mob free hits). False: the alarm's reflex, then the advisory.
    realtime_threat_direct: bool = True
    max_threat_cues: int = Field(4, ge=1, le=4)
    # A threat follow-up (the fight the threat response handed on) queued less than this many IGT
    # seconds ago absorbs further hostile/damage hits of its own mob class (or a classless hit or
    # health drop, never ``alarm.low_health``): they neither pause nor queue a new threat response
    # over it. A hit of another class (a creeper hiss) and low health still do. 0 disables.
    follow_up_hold_s: float = Field(3.0, ge=0.0)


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
    # the tick-rate danger sentinel (rsg/supervisor/sentinel; docs/DECISIONS.md). OFF unless RSG_SENTINEL=1
    sentinel: SentinelConfig = Field(default_factory=SentinelConfig.from_env)
