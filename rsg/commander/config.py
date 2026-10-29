"""CommanderConfig: every knob of docs/COMMANDER.md in one frozen model.

Loaded from ``config/commander.yaml`` (optional) plus ``RSG__COMMANDER__*`` environment
variables plus explicit overrides (CLI flags), in that order. Core has no
``models.commander`` section yet (core change request 1), so this module owns it.

The Anthropic API provider is OFF unless ``RSG__COMMANDER__API_ENABLED`` is truthy AND the
key variable is set: no code path spends API money by default (docs/COMMANDER.md section 8).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal, Mapping, get_origin

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.config import PROJECT_ROOT
from rsg.worldmodel.spatial import SpatialConfig

CONFIG_FILE = PROJECT_ROOT / "config" / "commander.yaml"
ENV_PREFIX = "RSG__COMMANDER__"

Provider = Literal["claude_code", "anthropic", "scripted"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
WireForm = Literal["compact", "typed"]
Authority = Literal["advisory", "full", "off"]
Granularity = Literal["program", "step", "direct2"]  # program: the Commander loop; step: the hybrid per-step policy (rsg/commander/direct.py); direct2: one persistent conversation per attempt (rsg/commander/direct2.py)

SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"  # the top-level model again since 2026-10-07 22:35 (user request; DECISIONS 22:35 [models])
FABLE = "claude-fable-5-1"  # the top-level model 14:40-22:35 on 2026-10-07 (DECISIONS 14:40 [models]); selectable per run
HAIKU = "claude-haiku-4-5"


class RoleModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    effort: Effort | None = None  # None: provider default (Haiku takes none)
    timeout_s: float = Field(30.0, gt=0, le=600)


class CheckinConfig(BaseModel):
    """Glances ([R6]): salience / slow progress / step boundary in v1; a periodic cadence is an A/B arm."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    authority: Authority = "advisory"  # advisory: only abort with hazard lava/drop/water takes effect
    cadence_s: float | None = Field(None, ge=2.0, le=10.0)  # None: no periodic glances (v1); 4.0 is the A/B arm
    max_silence_s: float = Field(30.0, ge=5.0, le=120.0)  # IGT seconds of a watch op without a glance -> one is forced
    progress_check_s: float = Field(4.0, ge=1.0, le=30.0)  # IGT seconds between progress checkpoints
    expected_speed_bps: float = Field(1.5, gt=0.0)  # blocks / IGT second for movement ops (measured 1.3-1.5 live)
    max_per_step: int = Field(4, ge=0, le=50)
    image_width: int = Field(512, ge=128, le=1024)
    step_boundary: bool = True


class CriticConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    max_vetoes_before_escalation: int = Field(2, ge=1, le=5)


class BudgetConfig(BaseModel):
    """Per attempt; ``scale_by_igt`` scales by segment IGT budget / 3600 s ([R11] call budgets)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    usd_per_hour: float = Field(5.0, ge=0.0)  # shadow $ (API prices) per 60 IGT minutes
    calls_per_hour: dict[str, int] = Field(default_factory=lambda: {"commander": 40, "escalation": 12, "glance": 120, "critic": 20})
    min_calls: int = Field(4, ge=1)
    scale_by_igt: bool = True


class PauseHealthConfig(BaseModel):
    """[R3] after every think pause the world must be running again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    igt_check_s: float | None = None  # wall seconds after a resume within which IGT must advance (live: 2.0)
    max_leaks: int = Field(2, ge=1, le=10)  # the second leak ends the attempt infra:pause_leak


class DirectConfig(BaseModel):
    """The hybrid per-step policy (``granularity: step``, docs/DIRECT.md). Used only when chosen
    (``--arbiter direct`` or ``granularity: step``); the Commander's program loop is the default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_actions: int = Field(3, ge=1, le=3)  # actions per model answer
    image_width: int = Field(1280, ge=512, le=1568)  # the frame sent every step (long side, px)
    history: int = Field(8, ge=2, le=20)  # last actions with observed effects shown in the DIRECT block
    notes_chars: int = Field(800, ge=100, le=2000)  # the model's own scratchpad, kept across calls
    opus_every_steps: int = Field(15, ge=2, le=200)  # an Opus reflection call at least this often
    stuck_steps: int = Field(8, ge=2, le=100)  # no objective progress for this many decisions -> Opus
    loop_decisions: int = Field(3, ge=2, le=20)  # this many decisions in a row that changed nothing -> Opus; twice as many -> coded takeover
    opus_on_damage: bool = True
    opus_on_new_dimension: bool = True
    opus_signs_risky: bool = True  # a Sonnet answer with a risky skill action is re-asked to Opus before it runs
    hazard_gate: bool = True  # primitives: no move into visible lava or off a known drop deeper than drop_limit_blocks
    drop_limit_blocks: int = Field(3, ge=1, le=10)
    chunk_ticks: int = Field(5, ge=1, le=20)  # move / attack / wait run in chunks of at most this many ticks, checked between
    calls_per_attempt: dict[str, int] = Field(default_factory=lambda: {"commander": 800, "escalation": 120, "critic": 20, "glance": 0})
    usd_per_attempt: float = Field(60.0, ge=0.0)  # shadow $ (API prices); the user asked not to ration (2026-10-07)


class Direct2Config(BaseModel):
    """Direct v2 (``granularity: direct2``, ``--arbiter direct2``, docs/DIRECT_V2.md): one persistent Fable
    conversation per attempt, rotated in chapters. Used only when chosen; OFF by default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = OPUS  # decides every step (no Sonnet step model, no escalation role); Fable 14:40-22:35 (DECISIONS 22:35 [models])
    effort: Effort = "medium"  # fixed per session (the SDK has no per-turn effort)
    chapter_steps: int = Field(30, ge=2, le=500)  # a session (chapter) ends after this many steps ...
    chapter_tokens: int = Field(150_000, ge=20_000, le=900_000)  # ... or this much context, whichever first
    # ... or this many images / base64 MB sent in the session (every turn re-sends the whole conversation: the
    # Messages API caps images and bytes per request; a 400 there would cost a restart). 2026-10-07 [direct2] review
    chapter_images: int = Field(80, ge=10, le=500)
    chapter_mb: float = Field(20.0, ge=2.0, le=30.0)
    restart_window_steps: int = Field(20, ge=1, le=500)  # max_restarts counts restarts within this many decisions
    keep_steps: int = Field(6, ge=0, le=20)  # steps replayed (text + thumbnail) into a new session's SEED turn
    story_chapters: int = Field(3, ge=0, le=10)  # earlier chapter summaries kept verbatim in the story so far
    summary_chars: int = Field(1500, ge=200, le=12000)
    notes_chars: int = Field(600, ge=0, le=8000)  # pinned facts (optional; the conversation is the memory)
    step_timeout_s: float = Field(90.0, gt=5.0, le=600.0)
    max_restarts: int = Field(3, ge=0, le=20)  # more session restarts than this within restart_window_steps: v1 Direct for the rest (infra:session)
    api_retry_delay_s: float = Field(2.0, ge=0.0, le=30.0)
    no_answer_wait_s: float = Field(5.0, ge=0.0, le=60.0)  # after an ask without an answer, wait this before the next; doubles per miss
    no_answer_wait_max_s: float = Field(120.0, ge=0.0, le=600.0)
    context: Literal["next", "tree"] = "next"  # progression context in the packet: NEXT (default) or the objective TREE
    max_actions: int = Field(4, ge=1, le=4)
    image_width: int = Field(1280, ge=512, le=1568)  # image 0, the current frame
    thumb_px: int = Field(320, ge=128, le=640)  # the previous frame / SEED step thumbnails
    scan_thumb_px: int = Field(384, ge=128, le=768)  # scan views
    max_images: int = Field(9, ge=1, le=20)  # per turn (SEED turns: keep_steps thumbnails + image 0)
    move_thumb_blocks: float = Field(1.0, ge=0.0)  # the previous frame goes as a thumbnail when the last batch moved this far ...
    turn_thumb_deg: float = Field(30.0, ge=0.0)  # ... or turned this much
    gather_budget_s: float = Field(20.0, gt=0.0, le=300.0)  # gather's default IGT budget in v2 (v1: 60)
    auto_pie_scan: bool = True  # a precise pie_scan (structure presence, bearing) runs on every arrival in the Nether (the user 2026-10-22)
    auto_pie_scan_at_start: bool = True  # ... and at an attempt's start there; False for a CONTINUE start (a restart or restore
    # already in the Nether): only real arrivals scan (live 2026-10-28/29 EC2 i1: twice the start scan stood a restarted
    # player still in the open, a ghast hit it 20 -> 14, then it met an enderman's eyes and the enderman killed it)
    pie_render_distance: int = Field(16, ge=0, le=32)  # pie_scan raises the render distance to this for the scan (F3+F), then back
    calls_per_attempt: int = Field(500, ge=10, le=5000)  # model turns per attempt (summary and repair turns included)
    sound: bool = True  # the SOUND block (commander.sound_block)
    clean_inventory: bool = True  # INVENTORY as clean counts + hotbar map (commander.clean_inventory)
    # lean pure control (the user 2026-10-11): the action menu is the basic actions only (LEAN_ACTIONS: look, move, mine, use,
    # hotbar, inventory clicks, scan, ...), no skill routines, no phase card or skill lists in the packet, and no coded pick
    # in the model's place when a call fails (it waits). The know-how comes from the route guide.
    lean: bool = False
    # who holds the session: "claude_code" (the Claude Max login) or "codex" (the OpenAI Codex CLI on the user's ChatGPT
    # login, rsg/llm/codex_session.py; model e.g. gpt-6-sol, effort low..max). The user 2026-10-11: run it on ChatGPT Sol.
    session_provider: Literal["claude_code", "codex"] = "claude_code"
    # a scan's views as 2 x 2 grids (one picture per 4 views) with each view's compass point, yaw and pitch drawn in and
    # the current facing marked (the user 2026-10-12: compact images keep more history in a conversation)
    scan_stitch: bool = False


class AdvisoryConfig(BaseModel):
    """Advisory control (``control: advisory``, docs/ADVISORY_CONTROL.md, rsg/commander/advisory.py): the safety and
    progress mechanisms report to the commanding model instead of overriding it. Used only with ``control: advisory``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # an advisory this severe makes the running action yield (hand back). "never" (default since 2026-10-09, the user via
    # the coordinator: live 005111 cut a smelting wait after 8.5 s and a mine for advisories): advisories never stop a
    # running call, they are shown at the next decision; time slices and guards still hand back
    yield_severity: Literal["never", "warn", "high", "critical"] = "never"
    slice_s: float = Field(20.0, ge=2.0, le=600.0)  # Direct: a movement / count skill hands back after this much IGT with its progress
    # the short leash: while lava, fire, drowning or fresh damage was reported in the last danger_recent_s, EVERY skill
    # hands back after danger_slice_s of game time with a fresh frame (live S2_portal 2026-10-09: prepare_pool ran blind
    # for seconds while lava poured in, 20 -> 7 health, death). The world is frozen while the model thinks, so this
    # costs real time, not game time.
    danger_slice_s: float = Field(1.0, ge=0.25, le=600.0)
    danger_recent_s: float = Field(10.0, ge=0.0)
    danger_leash: bool = True  # False: no short leash (the user 2026-10-10: remove all safeties; it cut every portal step at the pool to 1 s)
    # the advisory-pure arm's MotorConfig.safety: "minimal" (soft refusals warn, HARD_STOPS stop) or "none" (nothing stops:
    # every refusal, hard stops included, is a warning in the result and the model decides; the user 2026-10-10)
    motor_safety: Literal["minimal", "none"] = "minimal"
    max_lines: int = Field(6, ge=1, le=20)  # ADVISORIES block: advisories shown ...
    max_chars: int = Field(1500, ge=200, le=4000)  # ... within about 350 tokens (900 fit only 2 advisories: lines run ~260 chars)
    expiry_s: float = Field(90.0, gt=0.0)  # IGT an advisory stays live after its last refresh
    check_turns: bool = True  # feasibility findings (missing tool, precondition, avoid, dead end) ask once (CHECK), then run if repeated
    interlocks: bool = True  # class C last-resort reflexes (the "advisory+interlocks" arm); False: the "advisory-pure" arm
    interlock_set: tuple[str, ...] = ("drowning", "lava", "fall")  # which ones (rsg/commander/advisory.py INTERLOCKS)
    interlock_air: int = Field(1, ge=0, le=9)  # drowning interlock: air bubbles at or below this


class ProgressConfig(BaseModel):
    """R3 progress-based stopping (flag ``progress_stop``; docs/STUDY_EARLY_GAME.md section 5): a gathering loop stops on
    progress, not on a clock. Settings, not flags; read by rsg/skills/progress.py and the Commander guards."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fruitless_max: int = Field(5, ge=1, le=50)  # fruitless routes in a row -> FRUITLESS_ROUTES
    break_slack: int = Field(4, ge=0, le=64)  # break budget = count + this many breaks of the wanted block -> BREAK_BUDGET
    hang_net_s: float = Field(60.0, ge=10.0, le=600.0)  # gather / mine_down keep no_progress(<this>s,1b) as a hang net only
    igt_cap_s: float = Field(600.0, ge=30.0, le=3600.0)  # absolute IGT per request: an infrastructure limit, never the stop rule


class ResumeConfig(BaseModel):
    """R2 resumable skills (flag ``resumable_skills``; section 4): when an open request is fresh enough to resume."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_move_b: float = Field(16.0, ge=1.0, le=256.0)  # moved further than this from the last checkpoint: restart
    max_age_s: float = Field(120.0, ge=5.0, le=3600.0)  # IGT since the last checkpoint above this: restart
    max_attempts: int = Field(8, ge=1, le=100)  # attempts of one request; the next one starts fresh
    reverify_move_b: float = Field(2.0, ge=0.0, le=64.0)  # moved more than this since the checkpoint: known targets are re-probed (always one F3 probe before use)
    target_max_age_s: float = Field(45.0, ge=1.0, le=3600.0)  # a saved target seen longer ago than this is dropped on resume (FIX-4)
    descent_b: float = Field(2.0, ge=1.0, le=64.0)  # seen from this much higher than the feet now, above the head and out of reach: dropped on resume (FIX-4)


class StuckConfig(BaseModel):
    """R6 layered stuck detection (flag ``layered_stuck``; section 8). Starting values, re-set from the census."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_still_ticks: int = Field(10, ge=2, le=400)  # L1: keys held this long with no change at all
    step_overrun_ticks: int = Field(100, ge=0, le=6000)  # L1: past the expected ticks by this much
    route_no_nearer: int = Field(3, ge=2, le=20)  # L2: routes in a row that ended no nearer their goal
    route_slack_b: float = Field(1.0, ge=0.0, le=16.0)  # L2: "nearer" means by more than this
    repeat_n: int = Field(2, ge=2, le=10)  # L3: the same failure / the same failed target this many times
    anchor_s: float = Field(20.0, ge=5.0, le=600.0)  # L4: IGT without a move of anchor_b, a gain or a break
    anchor_b: float = Field(1.0, ge=0.5, le=16.0)
    goal_s: float = Field(120.0, ge=10.0, le=3600.0)  # L5: IGT without a milestone (the watchdog's window)
    no_effect_decisions: int = Field(3, ge=2, le=50)  # L5: decisions in a row that changed nothing


STUDY_FLAGS: tuple[str, ...] = ("coded_results", "resumable_skills", "progress_stop", "collect_loop", "pending_drops", "layered_stuck", "incident_capture")
"""The early-game study flags (docs/STUDY_EARLY_GAME.md, branch study/early-game): all OFF until an A/B adopts them."""


class CommanderConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Provider = "claude_code"
    api_enabled: bool = False  # the anthropic provider needs this AND a key (never spends money otherwise)
    api_key_env: str = "ANTHROPIC_API_KEY"
    commander: RoleModel = RoleModel(model=SONNET, effort="low", timeout_s=60.0)
    escalation: RoleModel | None = RoleModel(model=OPUS, effort="medium", timeout_s=180.0)  # top-level model (escalation, reflection, irreversible-step critic); None: no escalation
    glance: RoleModel | None = RoleModel(model=HAIKU, effort=None, timeout_s=20.0)  # None: glances off
    critic: RoleModel = RoleModel(model=SONNET, effort="low", timeout_s=40.0)
    wire_form: WireForm = "compact"
    max_steps: int = Field(5, ge=1, le=5)
    program_max_igt_s: float = Field(300.0, gt=0)
    image_width: int = Field(768, ge=256, le=1568)
    frame_max_age_s: float = Field(30.0, gt=0)
    marks: bool = True  # [R7] set-of-marks + cell grid drawn on the frame
    checkin: CheckinConfig = CheckinConfig()
    critic_cfg: CriticConfig = CriticConfig()
    budget: BudgetConfig = BudgetConfig()
    pause_health: PauseHealthConfig = PauseHealthConfig()
    repair_rounds: int = Field(1, ge=0, le=2)
    backoff_after_failures: int = Field(3, ge=1)
    backoff_cycles: int = Field(5, ge=0)
    no_progress_programs: int = Field(3, ge=1)  # [R2] global watchdog
    no_progress_igt_s: float = Field(120.0, gt=0)
    # guarded control: a supervisor stall / loop replan never cancels a running call that made measured progress (a block
    # broken, an item gained, >= 3 b moved) in this many IGT seconds; it is applied when the call ends. 0: off (old rule)
    stall_spare_progress_s: float = Field(20.0, ge=0.0)
    coded_takeover_decisions: int = Field(3, ge=1)
    end_on_usage_limit: bool = True  # [R11] scored segment: a usage limit ends the attempt infra:usage_limit
    escalate_on_phase_start: bool = True
    escalate_on_failure: bool = True  # Opus re-plans after any failed step / veto / glance abort / no-progress (user setting 2026-10-07)
    opus_dimensions: tuple[str, ...] = ("minecraft:the_nether", "minecraft:the_end")  # every plan in these dimensions is an Opus plan
    log_calls: bool = True  # commander/calls/NNN request/response files (the decision replay set)
    segment_goal: str = ""  # the root of the objective stack (set by the segment runner)
    segment_items: tuple[tuple[str, int], ...] = ()  # the segment exit gate's inventory items (INVENTORY shows these, not the whole phase gate)
    igt_budget_s: float | None = None  # segment IGT budget (scales the call / $ budgets)
    # perception-only spatial memory (rsg/worldmodel/spatial.py via rsg/commander/spatial_hook.py): MAP block, loop
    # warnings -> Opus replan, dead-end refusals, frontier advice to explore skills, spatial.json/png evidence. OFF until reviewed.
    spatial_memory: bool = False
    spatial: SpatialConfig = SpatialConfig()
    # the coded long-horizon search (rsg/worldmodel/search_policy.py via the search.target skill, rsg/commander/search_skill.py):
    # registered, and announced in the MAP block, only when this AND spatial_memory are on. OFF until an A/B adopts it.
    search_policy: bool = False
    # the progression context (rsg/commander/progression.py over rsg/knowledge/data/progression.yaml): a NEXT packet block
    # (current milestone, time target and pace, how-to lines, next milestones, rules now, failing actions), auto-landmarks
    # for stations / resources the F3 names, and the phase card trimmed to the current milestone. Shared by the Commander
    # and Direct. OFF until an A/B adopts it (DECISIONS 2026-10-07 progression context).
    progression_context: bool = False
    # the objective tree (rsg/commander/tree_hook.py over rsg/knowledge/objective_tree.py, docs/OBJECTIVE_TREE.md): code owns a
    # tree of objectives instantiated from progression.yaml / phases.yaml / the goal graph (status from evidence only, deadlines,
    # deaths, stuck detection and code steering); a TREE block replaces NEXT in the packet; both answer schemas gain an optional
    # `tree` field of checked edit ops; a TREE OPS section is appended to the system prompt. Implies the progression hook.
    # OFF until an A/B adopts it (DECISIONS 2026-10-07 [tree]); off, packet / prefix / schemas are byte-identical.
    objective_tree: bool = False
    # the route guide (rsg/knowledge/data/route_guide.md): the whole speedrun route as written advice, appended to the system
    # prompt (cached prefix). The user 2026-10-10: "this should just be written advice for the whole progression of the game
    # and let the model go from there". OFF unless an arm turns it on.
    route_guide: bool = False
    # lockstep (TAS-style) game time (rsg/live/lockstep.py; TRAINING with the tick freeze): the world stays frozen and
    # runs only for the ticks an action asks for; reads, turns and thinking cost no game time. OFF unless an arm turns it on
    lockstep: bool = False
    # a full inventory read may leave this many player slots unread and still establish the inventory (the counts are then
    # lower bounds by those slots): the live agent passes it to WorldModelConfig.full_read_max_unread. 0: every slot must be
    # read. Live 2026-10-24: carry-restarted attempts never had a known inventory (an offhand shield, other unreadable icons)
    full_read_max_unread: int = Field(0, ge=0, le=8)
    # supervisor deadlines switch the objective tree's route (and lock the old one). False: a deadline is only a TREE line;
    # the model keeps choosing (live 2026-10-10: the surface-lava deadline locked the cave route, hours of tunnelling)
    tree_deadlines: bool = True
    # decision granularity: "program" (default, the Commander loop) or "step" (the hybrid per-step policy, rsg/commander/direct.py)
    granularity: Granularity = "program"
    direct: DirectConfig = DirectConfig()
    direct2: Direct2Config = Direct2Config()
    # the SOUND packet block (rsg/commander/sound.py: every subtitle heard since the last packet, with bearing, age and
    # hostile marks; it replaces GAME_TEXT's one-frame 'heard' lines). Shared; Direct v2 turns it on. OFF: packet unchanged.
    sound_block: bool = False
    # INVENTORY as clean counts + the hotbar map and held slot. Shared; Direct v2 turns it on. OFF: packet unchanged.
    clean_inventory: bool = False
    # control: "guarded" (default: coded screen, forced actions, coded takeovers and guards act on their own) or "advisory"
    # (docs/ADVISORY_CONTROL.md: they report to the model as ADVISORIES and actions yield instead of being overridden;
    # class C interlocks behind advisory.interlocks; class D unchanged). OFF until a live A/B adopts it.
    control: Literal["guarded", "advisory"] = "guarded"
    advisory: AdvisoryConfig = AdvisoryConfig()
    # the early-game study (docs/STUDY_EARLY_GAME.md; 2026-10-08 [study-early]). Each OFF; off, every output is unchanged
    # (tests/commander/test_study_flags_off.py). Skills see the ON ones as ctx.extras["commander.study_flags"].
    coded_results: bool = False  # R1: one coded receipt per skill exit (rsg/skills/receipt.py), shown to the model
    resumable_skills: bool = False  # R2: a skill handed back / preempted resumes its request (rsg/skills/request.py)
    progress_stop: bool = False  # R3: gathering stops on progress (rsg/skills/progress.py); gather / mine_down lose the 20 s guard
    collect_loop: bool = False  # R4: one any-stance collect loop within reach 4.5 (rsg/skills/overworld/collect.py)
    pending_drops: bool = False  # R5: pending-drop lifecycle confirmed by the inventory delta (rsg/skills/overworld/drops.py)
    layered_stuck: bool = False  # R6: layered stuck detection with named reasons (rsg/commander/stuck.py)
    incident_capture: bool = False  # F1: the director reads the blocks round a live failure once (judge-only evidence)
    progress: ProgressConfig = ProgressConfig()
    resume: ResumeConfig = ResumeConfig()
    stuck: StuckConfig = StuckConfig()

    def study_flags(self) -> frozenset[str]:
        """The study flags that are on (what skills see in ``ctx.extras["commander.study_flags"]``)."""
        return frozenset(n for n in STUDY_FLAGS if getattr(self, n, False))

    def scale(self) -> float:
        if not self.budget.scale_by_igt or not self.igt_budget_s:
            return 1.0
        return max(0.05, self.igt_budget_s / 3600.0)

    def max_calls(self, role: str) -> int:
        base = self.budget.calls_per_hour.get(role, 20)
        return max(self.budget.min_calls, int(round(base * self.scale())))

    def budget_usd(self) -> float:
        return self.budget.usd_per_hour * self.scale()


def motor_safety(cfg: "CommanderConfig") -> str:
    """The motor safety level a run gets (``MotorConfig.safety``): ``minimal`` for the advisory-pure arm
    (``control: advisory`` with ``advisory.interlocks: false``: the model is the only safeguard, motor refusals become
    warnings except the hard stops), ``standard`` otherwise. Set on the skills' ``motor_config`` by the wiring."""
    return cfg.advisory.motor_safety if cfg.control == "advisory" and not cfg.advisory.interlocks else "standard"


def _env_bool(v: str) -> bool:
    return v.strip().lower() in ("1", "true", "yes", "on")


def _deep_update(base: dict[str, Any], upd: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in upd.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = _deep_update(dict(out[k]), v)
        else:
            out[k] = v
    return out


ON_BY_DEFAULT = frozenset({"marks", "end_on_usage_limit", "escalate_on_phase_start", "escalate_on_failure", "log_calls", "tree_deadlines"})
"""The top-level ``bool`` knobs that are ON by default: behaviour every policy has, not opt-in features. Every
other top-level ``bool`` is a flag that is OFF until an A/B adopts it (priority 5; tests/commander/test_config_flags.py)."""
NOT_FROM_ENV = frozenset({"segment_goal"})  # set by the segment runner per attempt


def _env_kind(name: str) -> str | None:
    """How ``RSG__COMMANDER__<NAME>`` is read for a top-level field: "bool" for an OFF-by-default flag, "str" for a
    Literal / plain string setting, None for everything else (numbers, nested sections: use ``RSG__COMMANDER__JSON``)."""
    f = CommanderConfig.model_fields.get(name)
    if f is None or name in NOT_FROM_ENV:
        return None
    a = f.annotation
    if a is bool:
        return "bool" if name not in ON_BY_DEFAULT else None
    if a is str or get_origin(a) is Literal:
        return "str"
    return None


def env_overrides(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``RSG__COMMANDER__<FIELD>`` for every OFF-by-default flag (truthy: 1 / true / yes / on) and every string
    setting (``PROVIDER``, ``WIRE_FORM``, ``API_KEY_ENV``, ``GRANULARITY``, ``CONTROL``), derived from the fields, so
    a new flag needs no edit here; ``RSG__COMMANDER__JSON='{...}'`` for any nested override (``api_enabled`` excluded:
    only its own variable turns the paid provider on)."""
    e = os.environ if env is None else env
    out: dict[str, Any] = {}
    for k, v in e.items():
        if not k.startswith(ENV_PREFIX):
            continue
        key = k[len(ENV_PREFIX):].lower()
        if key == "json":
            try:
                j = json.loads(v)
            except ValueError:
                continue
            if isinstance(j, Mapping):
                out = _deep_update(out, {k2: v2 for k2, v2 in j.items() if k2 != "api_enabled"})
            continue
        kind = _env_kind(key)
        if kind == "bool":
            out[key] = _env_bool(v)
        elif kind == "str":
            out[key] = v.strip()
    return out


def load_config(path: Path | None = None, *, env: Mapping[str, str] | None = None, overrides: Mapping[str, Any] | None = None) -> CommanderConfig:
    data: dict[str, Any] = {}
    p = path if path is not None else CONFIG_FILE
    if p is not None and Path(p).is_file():
        import yaml

        loaded = yaml.safe_load(Path(p).read_text(encoding="utf-8")) or {}
        if isinstance(loaded, Mapping):
            data = _deep_update(data, loaded)
    env_ov = env_overrides(env)
    data = _deep_update(data, env_ov)
    if overrides:
        data = _deep_update(data, overrides)
    # the API provider spends money: only the environment switch turns it on (a config file, the
    # --commander-config JSON or a CLI override cannot)
    data["api_enabled"] = bool(env_ov.get("api_enabled", False))
    return CommanderConfig.model_validate(data)


__all__ = [
    "FABLE",
    "HAIKU",
    "ON_BY_DEFAULT",
    "motor_safety",
    "OPUS",
    "SONNET",
    "AdvisoryConfig",
    "BudgetConfig",
    "CheckinConfig",
    "CommanderConfig",
    "CriticConfig",
    "Direct2Config",
    "DirectConfig",
    "PauseHealthConfig",
    "ProgressConfig",
    "ResumeConfig",
    "RoleModel",
    "STUDY_FLAGS",
    "StuckConfig",
    "env_overrides",
    "load_config",
]
