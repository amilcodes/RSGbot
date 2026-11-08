"""The segment director: one live attempt, end to end.

    director = SegmentDirector(spec, settings, ruleset, arena=PracticeArena.from_ruleset(ruleset), options=DirectorOptions(out_root=...))
    attempt = await director.run()          # the results.json row (also written there)

Order of one attempt:

1. The agent is built offline first (:func:`rsg.live.agent.build_live_agent`: KnowledgeBase,
   PixelBody, PauseController, BodyLock, the full upper stack in the segment's phase).
2. The game window is activated (input goes only to it), the body starts (kill switch armed;
   the attempt is refused without it) and a paused world is resumed.
3. The arena sets the scenario up through the oracle and the client settles.
4. The declared start kit is committed to the inventory ledger (static kit data, see
   :mod:`rsg.live.spec`) and the segment goal is submitted as the directive.
5. The stack runs (``UpperStack.run``: push-mode perception at 20 Hz through the pixel-only
   audit, supervisor, gates, the arbiter, skills on the body). Meanwhile the director samples
   ground truth once per second (oracle; scoring only) and ends the attempt on: the exit gate
   passing, a death (when the gate fails on death), the IGT budget (oracle IGT ticks, which do
   not advance while the world is paused), the wall budget, the stack ending by itself, an
   audit violation, or the game becoming unavailable.
6. The executive is halted (body preempted at OPERATOR priority, keys released), a final
   sample is scored, the scenario is stopped, the game is left paused at the Game Menu, the
   body is stopped and the evidence and the results.json row are written.

Claude is the default top level here too (``--arbiter llm``, the claude_code strategist with
``phase_cards``, the vision spotter): ``--arbiter coded`` / ``--knowledge none`` are the
comparison arms. Every model call of the attempt is logged with role, model, latency, tokens,
decision and rationale in ``model_calls.jsonl``, and the readable ``decisions.md``
(:mod:`rsg.live.reasoning`) interleaves them with the skills run, directives, phase changes,
alarms and a usage limit, if one was hit.

Outcomes: ``passed``, ``failed`` (death, or the stack ended without the gate), ``timeout``
(IGT budget), ``wall_timeout``, ``invalid`` (the audit saw non-pixel data reach the agent),
``refused`` (the attempt could not start safely), ``game_unavailable``, ``crashed``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from rsg.core.clock import GameClock, PauseVariant, SampledTickSource
from rsg.core.config import Settings
from rsg.core.directive import Directive, ObjectiveSpec
from rsg.core.events import (
    AlarmRaised,
    ArbiterDecided,
    Death,
    DeadlineExpired,
    DirectiveDropped,
    DirectiveReceived,
    Event,
    EventBus,
    FallbackTriggered,
    InvariantViolated,
    JsonlSink,
    LoopDetected,
    MilestoneReached,
    OptionSetOffered,
    PhaseChanged,
    ReplanForced,
    Respawned,
    SkillFinished,
    SkillStarted,
    StallDetected,
)
from rsg.core.ruleset import Ruleset

from .agent import POLICY_ARBITERS, BodyFactory, LiveAgent, build_live_agent
from .arena import GateVerdict, OracleSample, score_gate
from .audit import PixelOnlyAudit
from .evidence import AttemptEvidence, jsonable, operator_log, record_attempt
from .flags import feature_flags
from .incident import IncidentCapture
from .reasoning import ReasoningLog
from .spec import SegmentSpec, declared_inventory

log = logging.getLogger(__name__)

TICKS_PER_SECOND = 20
GOAL_MODEL_ID = "segment.goal"
START_HOLD_OWNER = "start_hold"  # a leftover freeze kept from the attempt's start into lockstep (in-place restarts)
DECISION_EVENTS: tuple[type[Event], ...] = (
    OptionSetOffered,
    ArbiterDecided,
    SkillStarted,
    SkillFinished,
    DirectiveReceived,
    DirectiveDropped,
    PhaseChanged,
    MilestoneReached,
    DeadlineExpired,
    FallbackTriggered,
    ReplanForced,
    StallDetected,
    LoopDetected,
    InvariantViolated,
    AlarmRaised,
    Death,
    Respawned,
)


class AttemptRefused(RuntimeError):
    """The attempt cannot start safely (no kill switch, no game window, oracle not ready)."""


@dataclass
class DirectorOptions:
    out_root: Path
    arbiter: str = "llm"  # library default (the legacy skill picker); the CLIs pass --arbiter (default "commander", DECISIONS 2026-10-08 00:50 [cleanup])
    knowledge_mode: str | None = None  # None: models.knowledge_mode (phase_cards: the Claude strategist runs)
    operator_log: Path | None = None
    results_path: Path | None = None  # None: <out_root>/results.json
    sample_period_s: float = 1.0
    frame_period_s: float = 10.0
    igt_budget_s: float | None = None  # override the spec's
    wall_budget_s: float | None = None  # override the spec's wall budget (None: the spec's / its IGT-derived default)
    variant: int | None = None  # override the spec's scenario variant
    anchor_set: str | None = None  # override the spec's spawn-anchor set ("none": the raw scenario variants; rsg.live.anchors)
    fix_note: str = ""
    require_kill_switch: bool = True
    leave_paused: bool = True
    halt_grace_s: float = 20.0
    slow_window_s: float = 300.0  # IGT advancing at under slow_ratio of wall time over this window: the attempt ends 'stuck'
    # IGT seconds per wall second NOT owned by the agent's PauseController. 0.2 until 2026-10-17: rods run 5 was ended
    # 'stuck' at 0.2 (14 s IGT in 71 s) while its look-ahead probes froze and resumed the world ~20 times a move (the
    # resume round trips count as running) and the other instance generated a new world. The pause/resume loop this
    # catches crept at ~0.1 (live S1 attempt 5): 0.15, judged over 300 s so a passing load spike averages out
    slow_ratio: float = 0.15
    slow_min_running_s: float = 45.0  # the rate is judged only once the window holds this much unowned wall time
    frozen_limit_s: float = 90.0  # oracle IGT not advancing this long (wall) while the agent's pause controller is not paused: the attempt ends 'stuck'
    frame_scale: float = 0.5
    full_frames: int = 6  # periodic frames saved at full resolution (offline perception replays)
    attempt_id: str | None = None
    calibrate: bool = True  # measure a missing aim gain / layout record for the active client profile before the attempt
    skill_policy: Any = None  # a learned policy whose task skills join the registry (rsg.live.bench --executor rocket)
    input_path: str = "os"  # "mod": background input through the practice mod (rsg.live.background); recorded, never OS-input evidence
    check_screen_lock: bool = False  # refuse / end the attempt while the Mac screen is locked (the live CLIs turn it on)
    verify_fov: bool = False  # measure the client's FOV from pixels once per process and refuse a mismatch (the live CLIs turn it on)
    fov_tolerance_deg: float = 5.0
    think_pause: str = "menu"  # "tick_freeze": think pauses freeze ticks through the oracle (TRAINING only; rsg.live.operator.TickFreezePauser)
    commander: dict[str, Any] | None = None  # arbiter "commander": rsg.commander.config overrides (models, glance, critic, budget ...)
    commander_clients: dict[str, Any] | None = None  # offline tests: role -> LlmClient (scripted Commander, glance, critic)
    video: bool | None = None  # live.video: <attempt>/video.mp4 (rsg.live.video); None: RSG_LIVE_VIDEO (default ON; evidence, not agent behaviour)
    video_retention_days: float | None = 3.0  # after each attempt: raw frames/ of attempts under out_root older than this are pruned (video kept); None: off
    instance: int | None = None  # the practice instance driven (rsg.practice.instances; --instance / --game-dir); None: legacy single-instance run
    profile: str | None = None  # the client settings profile the instance runs (practice / practice_lean), recorded


_FOV_MEASURED: dict[str, float] = {}
"""Client FOV measured by the pixel probe, per calibration key (once per process: a bench batch probes once)."""


# swapfiles share the system disk: a run adds ~6 GB of swap on a loaded Mac (2026-10-20: the disk fell to 527 MB free
# mid-run, 23 GB of swap in use). Below this much free disk the attempt ends with its record, before the Mac does
DISK_FLOOR_GB = float(os.environ.get("RSG_DISK_FLOOR_GB", "2.0"))


def disk_free_gb(path: Path | str | None = None) -> float | None:
    with_path = Path(path) if path is not None else Path.home()
    try:
        return shutil.disk_usage(with_path).free / 1e9
    except OSError:
        return None


@dataclass
class _Watch:
    igt0: int | None = None
    igt_last: int | None = None
    deaths: int = 0
    last_alive: bool | None = None
    pass_since: float | None = None
    verdict: GateVerdict | None = None
    samples: int = 0
    sample_errors: int = 0
    consecutive_errors: int = 0
    frame_due: bool = False
    skill_counts: dict[str, int] = field(default_factory=dict)
    skill_status: dict[str, int] = field(default_factory=dict)
    lock_checked: float = 0.0
    disk_checked: float = 0.0
    decisions: int = 0
    directives_submitted: int = 0
    directive_verdicts: list[str] = field(default_factory=list)
    violation: str | None = None
    full_frames: int = 0
    frozen_since: float | None = None
    igt_prev: int | None = None
    igt_trail: list[tuple[float, int, bool, float | None]] = field(default_factory=list)  # wall, oracle IGT, controller paused, owned paused s
    op_igt_excluded: int = 0  # IGT ticks the world ran during operator pauses (not charged to the budget)
    op_wall_excluded: float = 0.0  # wall seconds of operator pauses (not charged to the wall budget)
    step: str = ""  # the skill the stack last started (the video caption)


def _owned_paused_s(pause: Any) -> float | None:
    """Cumulative wall seconds the agent's PauseController has held the world paused (its
    accountant, exact), or None when the controller has no accountant (tests, fakes)."""
    acc = getattr(pause, "accountant", None)
    fn = getattr(acc, "paused_seconds", None)
    if not callable(fn):
        return None
    try:
        return float(fn())
    except Exception:  # noqa: BLE001
        return None


def _running_wall_s(trail: list[tuple[float, int, bool, float | None]]) -> float:
    """Wall seconds in the trail the agent's PauseController did not own. With the accountant's
    exact paused seconds: span minus owned pause time. Without it (1 Hz flag samples): an
    interval counts as owned only when both of its samples saw the controller paused."""
    if len(trail) < 2:
        return 0.0
    first, last = trail[0], trail[-1]
    span = last[0] - first[0]
    if first[3] is not None and last[3] is not None:
        return max(0.0, span - max(0.0, last[3] - first[3]))
    owned = sum(b[0] - a[0] for a, b in zip(trail, trail[1:]) if a[2] and b[2])
    return max(0.0, span - owned)


class SegmentDirector:
    # F1's capture hook, disabled (commander.incident_capture OFF). __init__ replaces it with the configured one; the
    # class default keeps every flags-off path free of capture work for a director built without __init__ (the watch /
    # keep-goal tests build one with __new__). A disabled hook never changes state, so sharing it is safe.
    incident: Any = IncidentCapture(False)

    def __init__(
        self,
        spec: SegmentSpec,
        settings: Settings,
        ruleset: Ruleset,
        *,
        arena: Any,
        options: DirectorOptions,
        body_factory: BodyFactory | None = None,
        activate: Callable[[], Any] | None = None,
        strategist: Any = None,
        operator_gate: Any = None,
    ) -> None:
        if options.anchor_set is not None:
            aset = None if options.anchor_set.lower() == "none" else options.anchor_set
            spec = spec.model_copy(update={"setup": spec.setup.model_copy(update={"anchor_set": aset})})
        if options.variant is not None:
            spec = spec.model_copy(update={"setup": spec.setup.model_copy(update={"variant": options.variant})})
        if options.igt_budget_s is not None:
            spec = spec.model_copy(update={"igt_budget_s": options.igt_budget_s})
        if options.wall_budget_s is not None:
            spec = spec.model_copy(update={"wall_budget_s": options.wall_budget_s})
        self.spec = spec
        self.settings = settings
        self.ruleset = ruleset
        self.arena = arena
        self.screen_lock_probe: Callable[[], bool | None] | None = None
        if options.check_screen_lock:
            from .macos import screen_locked

            self.screen_lock_probe = screen_locked
        self.options = options
        self.body_factory = body_factory
        self.activate = activate if activate is not None else _activate_practice_window
        self.strategist = strategist
        self.attempt_id = options.attempt_id or f"{time.strftime('%Y%m%d-%H%M%S')}-{options.arbiter}" + (f"-i{options.instance}" if options.instance is not None else "")
        self.ev = AttemptEvidence(options.out_root, spec.id, self.attempt_id)
        self.agent: LiveAgent | None = None
        self.w = _Watch()
        self.operator_gate = operator_gate  # None: the body's own (the real input gets ~/.rsg/operator_pause.json)
        self._op: Any = None  # rsg.live.operator.DirectorOperatorPause while an attempt runs
        self._freezer: Any = None  # rsg.live.operator.OracleTickFreezer (shared: operator pause + think pauses)
        self._think: Any = None  # rsg.live.operator.TickFreezePauser when think pauses freeze ticks
        self._lockstep: Any = None  # rsg.live.lockstep.LockstepSession while an attempt runs in lockstep
        self._video: Any = None  # rsg.live.video.VideoRecorder while an attempt records
        from .incident import incident_capture_on

        # F1 (docs/STUDY_EARLY_GAME.md section 9; commander.incident_capture, OFF): one judge-only block read at the
        # first failure-class event. Off: note() returns at once and no block read is made.
        self.incident = IncidentCapture(incident_capture_on(options.commander))

    def tick_freezer(self) -> Any:
        """The attempt's one owner-counted oracle tick freezer (operator pause and think pauses share it)."""
        if self._freezer is None:
            from .operator import OracleTickFreezer

            self._freezer = OracleTickFreezer(self.arena)
        return self._freezer

    async def _setup_think_pause(self, agent: LiveAgent) -> None:
        """``think_pause="tick_freeze"``: the PauseController freezes ticks instead of opening the
        pause menu (TRAINING only); a stale freeze left by an earlier process is undone first."""
        fz = self.tick_freezer()
        ok, why = fz.available()
        if ok:
            frozen = await fz.frozen()
            if frozen and self._hold_leftover_freeze():
                # an in-place restart (scenario continue) onto lockstep: the world stays frozen into lockstep's own
                # freeze. Live 2026-11-08 END-59: unfrozen here, the world ran ~90 ticks unsteered before lockstep froze
                # it again; a fireball's cloud landed on the player in that window, 15 -> 4 -> dead
                fz.owners.clear()
                fz.owners.add(START_HOLD_OWNER)
                self._oplog("tick freeze left over from an earlier process", "kept: the world stays frozen into lockstep (an in-place restart)")
            elif frozen:
                await fz.force_unfreeze()
                self._oplog("tick freeze left over from an earlier process", "unfrozen before the attempt")
        if self.options.think_pause != "tick_freeze":
            return
        if not ok:
            self._oplog("think pauses use the in-game pause menu", why)
            return
        from .operator import TickFreezePauser

        self._think = TickFreezePauser(agent.body, fz)
        agent.pause.actuator = self._think
        self._oplog("think pauses freeze ticks through the oracle", f"{self.ruleset.mode.value} / {self.ruleset.role.value}: no pause menu, the frame stays the game view")

    def _hold_leftover_freeze(self) -> bool:
        """Whether a leftover freeze is kept into lockstep: the attempt continues a world in place (scenario continue: no
        setup commands to run in it) with lockstep and tick-freeze think pauses."""
        spec = getattr(self, "spec", None)
        scenario = getattr(getattr(spec, "setup", None), "scenario", None)
        return (scenario == "continue" and self.options.think_pause == "tick_freeze"
                and bool((self.options.commander or {}).get("lockstep")))

    async def _release_start_hold(self) -> None:
        """Let go of a leftover freeze kept at the start (after lockstep has taken its own, or when it did not start)."""
        fz = self._freezer
        if fz is not None and START_HOLD_OWNER in fz.owners:
            await fz.unfreeze(START_HOLD_OWNER)

    async def _start_lockstep(self, agent: LiveAgent) -> None:
        """``commander.lockstep`` with the tick freeze: the world stays frozen from here on and runs only for the
        ticks the body asks for (rsg.live.lockstep). Without the tick freeze it is refused (recorded, not run)."""
        if not (self.options.commander or {}).get("lockstep"):
            return
        if self._think is None:
            self._oplog("lockstep refused", "think pauses do not freeze ticks (TRAINING + tick_freeze needed); the attempt runs unlocked")
            return
        from .lockstep import LockstepSession

        sess = LockstepSession(self.arena, self.tick_freezer(), self.ruleset)
        await sess.start(agent)
        self._lockstep = sess
        await self._release_start_hold()  # lockstep holds the freeze now: no tick ran in between
        self._oplog("lockstep on", "the world stays frozen; game time passes only as exact tick steps the body asks for")

    async def _freeze_at_end(self) -> None:
        """``RSG_LIVE_FREEZE_ON_END=1`` (unattended runs): the world stays frozen when the attempt ends (its own freezer
        owner, taken before lockstep lets go of its own, so no tick runs in between). Live 2026-10-22, twice: an attempt
        ended "no frame" with the player alive in the Nether, and the world ran on with nobody at the controls until the
        operator froze it. The next attempt's start undoes a leftover freeze; next_run.sh unfreezes before it quits."""
        if os.environ.get("RSG_LIVE_FREEZE_ON_END") != "1":
            return
        try:
            fz = self.tick_freezer()
            ok, why = fz.available()
            if not ok:
                self._oplog("world not frozen at the attempt's end", why)
                return
            await fz.freeze("attempt_end")
            self._oplog("world left frozen at the attempt's end", "RSG_LIVE_FREEZE_ON_END=1")
        except Exception as exc:  # noqa: BLE001 - the attempt's record must still be written
            self._oplog("freezing at the attempt's end failed", f"{type(exc).__name__}: {exc}"[:200])

    async def _stop_lockstep(self) -> None:
        if self._lockstep is not None:
            await self._lockstep.stop()

    # -- logging ---------------------------------------------------------------------------------------------
    def _oplog(self, action: str, result: str = "") -> None:
        operator_log(self.options.operator_log, f"segment {self.spec.id}", action, result)

    def _on_event(self, ev: Event) -> None:
        if not isinstance(ev, DECISION_EVENTS):
            return
        self.incident.note(ev)
        row: dict[str, Any] = {"t": round(time.monotonic(), 3), "kind": ev.kind}
        if isinstance(ev, OptionSetOffered):
            row.update(offered=ev.offered, removed=ev.removed[:12], directive=ev.directive_id, epoch=ev.stage_epoch)
        elif isinstance(ev, ArbiterDecided):
            self.w.decisions += 1
            row.update(arbiter=ev.arbiter, chosen=ev.chosen, status=ev.status, latency_ms=round(ev.latency_ms, 1))
        elif isinstance(ev, SkillStarted):
            self.w.step = str(ev.skill)
            self.w.skill_counts[ev.skill] = self.w.skill_counts.get(ev.skill, 0) + 1
            row.update(skill=ev.skill, params=ev.params, by=ev.issued_by, budget=ev.tick_budget)
        elif isinstance(ev, SkillFinished):
            key = f"{ev.skill}:{ev.status}:{ev.reason}"
            self.w.skill_status[key] = self.w.skill_status.get(key, 0) + 1
            row.update(skill=ev.skill, status=ev.status, reason=ev.reason, ticks=ev.ticks_used, evidence=ev.evidence_count)
            self.w.frame_due = True
        else:
            row.update({k: v for k, v in ev.model_dump(mode="json").items() if k not in ("stamp", "seq", "run_id")})
        try:
            self.ev.append_jsonl("decisions.jsonl", row)
        except OSError:
            pass

    # -- the goal ----------------------------------------------------------------------------------------------
    def after_setup(self, spec: SegmentSpec, setup: Mapping[str, Any]) -> SegmentSpec:
        """The spec for the rest of the attempt once the arena is set up (default: unchanged).
        Subclasses whose goal depends on what the setup sampled (a target position) return a copy."""
        return spec

    def submit_goal(self) -> str | None:
        """Submit the segment goal as a directive for the current stage epoch (the supervisor's
        DirectiveGate validates it like any strategist directive)."""
        agent = self.agent
        g = self.spec.goal
        if agent is None or not (g.objectives or g.preferred_skills or g.option_bias):
            return None
        if getattr(getattr(self, "options", None), "arbiter", None) in POLICY_ARBITERS:
            return None  # the segment goal is the root of the Commander's objective stack, not a directive
        sup = agent.supervisor
        if sup.phase is not self.spec.start_phase:
            return None
        d = Directive(
            model_id=GOAL_MODEL_ID,
            based_on_stage_epoch=sup.stage_epoch,
            stage=sup.phase.value,
            objectives=tuple(ObjectiveSpec(**o) for o in g.objectives),
            preferred_skills=g.preferred_skills,
            option_bias=dict(g.option_bias),
            rationale=g.rationale[:800],
        )
        verdict = sup.directives.submit(d)
        self.w.directives_submitted += 1
        text = (f"accepted {getattr(verdict, 'reason', '')}" if getattr(verdict, "accepted", False) else f"dropped {getattr(verdict, 'reason', '')} {getattr(verdict, 'dropped_parts', '')}")[:200]
        self.w.directive_verdicts.append(text)
        return text

    def _strategist_live(self) -> bool:
        """A strategist that can answer is running (then it owns the directive; the segment goal was only the opening plan)."""
        agent = self.agent
        if self.strategist is not None:
            return True
        stack = getattr(agent, "stack", None) if agent is not None else None
        if stack is None or getattr(stack, "scheduler", None) is None or getattr(stack, "strategist", None) is None:
            return False
        latch = getattr(stack, "limit_latch", None)
        if latch is not None and latch.tripped:
            return False
        try:
            from rsg.core.availability import Availability

            return stack.strategist.availability().availability is not Availability.NOT_CONFIGURED
        except Exception:  # noqa: BLE001
            return False

    def _keep_goal(self) -> None:
        agent = self.agent
        if agent is None or getattr(getattr(self, "options", None), "arbiter", None) in POLICY_ARBITERS:
            return
        cur = agent.supervisor.directive()
        if cur is not None and self._strategist_live():
            return  # the strategist's directive (or the goal it has not replaced yet) is in force
        # no strategist, or a live one with no directive in force (still thinking, timing out, or
        # its directive expired): the segment goal keeps the picker and coded scheduler on task
        if cur is None or cur.model_id != GOAL_MODEL_ID:
            if agent.supervisor.phase is self.spec.start_phase and self.w.directives_submitted < 50:
                self.submit_goal()

    # -- the attempt -------------------------------------------------------------------------------------------
    async def run(self) -> dict[str, Any]:
        spec, opts = self.spec, self.options
        self.ev.start_logging()
        self.ev.write_json("spec.json", spec)
        t_wall0 = time.monotonic()
        started = time.strftime("%Y-%m-%dT%H:%M:%S")
        bus = EventBus(run_id=self.attempt_id)
        sink = JsonlSink(self.ev.path("events.jsonl"))
        bus.add_sink(sink)
        bus.subscribe(self._on_event)
        self.reasoning = ReasoningLog(self.ev.dir)
        bus.subscribe(self.reasoning)
        clock = GameClock()
        self._clock = clock
        self._ticks: SampledTickSource | None = None
        audit = PixelOnlyAudit(on_violation=self._violation)
        outcome, cause = "crashed", ""
        setup: dict[str, Any] | None = None
        final: OracleSample | None = None
        final_verdict: GateVerdict | None = None
        timing: dict[str, Any] = {}
        stack_result: Any = None
        vis = getattr(self.settings, "vision", None)
        self._oplog(
            f"attempt {self.attempt_id} start",
            f"arbiter={opts.arbiter} knowledge={self.knowledge_mode()} strategist={self.settings.models.strategist_provider} "
            f"vision={'on' if vis is not None and vis.enabled else 'off'} variant={spec.setup.variant} igt_budget={spec.igt_budget_s}s",
        )
        try:
            hello = await self.arena.connect()
            self.ev.write_json("hello.json", hello)
            self.agent = agent = build_live_agent(
                self.settings,
                self.ruleset,
                clock,
                bus,
                spec,
                arbiter=opts.arbiter,
                knowledge_mode=self.knowledge_mode(),
                body_factory=self.body_factory,
                audit=audit,
                strategist=self.strategist,
                skill_policy=opts.skill_policy,
                commander=opts.commander,
                commander_clients=opts.commander_clients,
            )
            handle = getattr(agent.stack.arbiter, "handle", None)
            if handle is not None:
                handle.set_out_dir(self.ev.dir)  # commander.jsonl + commander/calls/NNN (the decision replay set)
            self.reasoning.header(f"{spec.id} attempt {self.attempt_id}", self._model_lines(agent))
            from .operator import DirectorOperatorPause

            self._op = DirectorOperatorPause.attach(self, agent, self.operator_gate)
            if self._op is not None:
                await self._op.wait_before_start()  # an attempt never STARTS while the operator pause is on
            if self.screen_lock_probe is not None and self._lock_matters(agent) and self.screen_lock_probe() is True:
                raise AttemptRefused("the Mac screen is locked: unlock it to let the agent see and drive the game")
            act = self.activate()
            while self._op is not None and isinstance(act, dict) and act.get("operator_paused"):
                await self._op.wait_before_start()  # paused between the wait and the activation: wait again
                act = self.activate()
            if isinstance(act, dict) and not act.get("ok", True):
                raise AttemptRefused(f"could not bring the game window to the front: {act.get('reason')}")
            await agent.body.start()
            if hasattr(agent.body, "auto_resume_unexpected"):
                agent.body.auto_resume_unexpected = True  # an unowned pause screen is resumed (S1 attempt 1)
            if hasattr(agent.body, "keep_f3_open") and getattr(self.settings.client, "f3_open", True):
                agent.body.keep_f3_open = True  # an overlay a chord left closed is re-opened (bench T1 2026-10-06)
            if self._op is not None:
                self._op.start()  # operator pause: freeze / release / re-activate for the rest of the attempt
            if not clock.started:
                clock.start()
            day = os.environ.get("RSG_DAY_TIME", "").strip()
            if day.lstrip("-").isdigit() and hasattr(clock, "set_day_time"):
                # a continued run: the world's day time at the start, read by the operator's launcher from the frozen
                # world (overnight/next_run.sh); without it the clock assumes sunrise (fresh worlds only)
                clock.set_day_time(int(day))
            if opts.require_kill_switch and getattr(agent.body, "kill_switch", None) is None:
                raise AttemptRefused("the operator kill switch is not armed; refusing to drive input")
            await self._ensure_running(agent)
            size_problem = self._frame_size_problem(getattr(getattr(agent, "body", None), "last_frame", None))
            if size_problem is not None:
                raise AttemptRefused(size_problem)
            await self._setup_think_pause(agent)
            await self._ensure_calibration(agent)
            await self._verify_fov(agent)
            setup = await self.arena.setup(spec.setup)
            self.ev.write_json("setup.json", setup)
            new_spec = self.after_setup(spec, setup)
            if new_spec is not spec:
                spec = self.spec = new_spec  # e.g. the bench's walk task: goal and gate name the sampled target
                self.ev.write_json("spec_final.json", spec)
            anc = setup.get("anchor") or {}
            where = f" at anchor {anc.get('set')}[{spec.setup.variant}] {anc.get('id')} {anc.get('pos')} (restore {anc.get('restore')}, golden {anc.get('golden')}, audit problems {(anc.get('audit') or {}).get('problems')})" if anc else ""
            self._oplog("setup", f"scenario {spec.setup.scenario} v{spec.setup.variant} run {setup['record'].get('run_id')}{where}")
            await asyncio.sleep(spec.setup.settle_s)
            inv = declared_inventory(spec)
            if inv is not None:
                agent.world_model.seed_declared_inventory(inv, source=f"segment.declared_kit:{spec.declared_kit}", summary=f"{len(inv)} slots declared by segment {spec.id}")
                audit.note_declared(f"inventory: {len(inv)} slots ({spec.declared_kit})")
            self.submit_goal()
            s0 = await self.arena.sample(gate=spec.exit_gate)
            self._note_sample(s0)
            self.w.igt0 = s0.igt_ticks
            self.ev.save_frame(agent.body.last_frame, "start_full", scale=1.0)
            self._start_video(agent)
            await self._start_lockstep(agent)
            await self._release_start_hold()  # lockstep refused or off: the world runs as before
            stack_task = asyncio.create_task(agent.stack.run(max_steps=spec.max_steps), name="segment.stack")
            outcome, cause = await self._watch(agent, stack_task)
            stack_result = await self._stop_stack(agent, stack_task, cause or outcome)
        except AttemptRefused as exc:
            outcome, cause = "refused", str(exc)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit) as exc:
            outcome, cause = "aborted", f"interrupted ({type(exc).__name__})"
        except Exception as exc:  # noqa: BLE001 - recorded, never hidden
            log.exception("segment attempt crashed")
            outcome, cause = "crashed", f"{type(exc).__name__}: {exc}"
            self.ev.write_json("crash.json", {"error": cause, "trace": traceback.format_exc()})
        finally:
            await self._freeze_at_end()
            await self._release_start_hold()  # an attempt that ended before lockstep took over (the end freeze, if any, holds)
            await self._stop_lockstep()
            final, final_verdict, timing = await self._finish(clock, t_wall0)
            video_rec = await self._stop_video()
            try:
                sink.close()
            except Exception:  # noqa: BLE001
                pass
        if outcome in ("timeout", "wall_timeout", "failed") and final_verdict is not None and final_verdict.passed and self.w.violation is None:
            cause = f"{cause}; the exit gate held at the final sample"
            outcome = "passed"
        attempt = self._record(started, outcome, cause, setup, final, final_verdict, timing, stack_result, audit)
        handle = getattr(getattr(getattr(self.agent, "stack", None), "arbiter", None), "handle", None)
        if handle is not None:
            try:
                cmd = handle.summary()
                attempt["commander"] = cmd
                if cmd.get("infra") and attempt.get("outcome") != "passed":
                    attempt["outcome"] = f"infra:{cmd['infra']}"  # [R11]/[R3]: listed, excluded from success rates
            except Exception:  # noqa: BLE001 - the record is written whatever the summary does
                log.exception("commander summary failed")
            aclose = getattr(handle, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()  # Direct v2: end the Claude session process with the attempt
                except Exception:  # noqa: BLE001
                    log.exception("commander close failed")
        if video_rec is not None:
            attempt["video"] = video_rec
        self.ev.write_json("summary.json", attempt)
        self.ev.write_json("audit.json", audit.report())
        results = opts.results_path or (opts.out_root / "results.json")
        seg = record_attempt(results, spec.id, attempt, title=spec.title)
        self._oplog(
            f"attempt {self.attempt_id} end",
            f"{outcome} ({cause[:200]}) igt={attempt['igt_s']}s rta={attempt['rta_s']}s pauses={attempt['pauses']['count']} deaths={attempt['deaths']} evidence={self.ev.dir} summary={seg.get('summary')}",
        )
        self.ev.stop_logging()
        if opts.video_retention_days is not None:
            from .video import prune_in_background

            prune_in_background([opts.out_root], days=opts.video_retention_days)
        return attempt

    # -- video (evidence) --------------------------------------------------------------------------------------
    def _video_caption(self) -> str:
        used = self.igt_used_s()
        igt = f"IGT {used:.1f}s" if used is not None else "IGT ?"
        return f"{self.spec.id}  |  {igt}  |  decision {self.w.decisions}  |  {self.w.step or '-'}"

    def _start_video(self, agent: LiveAgent) -> None:
        """live.video: record the body's frames for the operator (never blocks or breaks the attempt)."""
        from .video import VideoConfig, VideoRecorder, video_enabled

        if not video_enabled(self.options.video):
            return
        try:
            body = agent.body
            rec = VideoRecorder(self.ev.dir, lambda: getattr(body, "last_frame", None), self._video_caption, VideoConfig(expected_s=float(self.spec.wall_budget())))
            if rec.start():
                self._video = rec
            else:
                self._oplog("attempt video not recorded", str(rec.skipped))
                rec.stop()
        except Exception:  # noqa: BLE001
            log.exception("attempt video failed to start")

    async def _stop_video(self) -> dict[str, Any] | None:
        rec, self._video = self._video, None
        if rec is None:
            return None
        try:
            out = await asyncio.to_thread(rec.stop)
        except Exception as exc:  # noqa: BLE001
            log.exception("attempt video failed to finish")
            return {"ok": False, "detail": repr(exc)[:200]}
        self._oplog("attempt video", f"{out.get('path') or 'none'} ({out.get('bytes', 0) / 1e6:.1f} MB, {out.get('frames')} frames) {out.get('detail') or ''}".strip())
        return out

    # -- models ------------------------------------------------------------------------------------------------
    def knowledge_mode(self) -> str:
        """``--knowledge`` when given, else ``models.knowledge_mode`` (phase_cards: the Claude strategist runs)."""
        return self.options.knowledge_mode or getattr(self.settings.models, "knowledge_mode", None) or self.spec.knowledge_mode

    def _models(self, agent: LiveAgent | None) -> dict[str, Any]:
        """Which model held each role in this attempt (and whether it could answer)."""
        m = self.settings.models
        out: dict[str, Any] = {}
        stack = getattr(agent, "stack", None) if agent is not None else None
        strat = getattr(stack, "strategist", None) if stack is not None else None
        if strat is None:
            out["strategist"] = {"provider": "none", "available": False, "knowledge_mode": self.knowledge_mode()}
        else:
            try:
                rep = strat.availability()
                avail, detail = rep.availability.value, rep.detail
            except Exception as exc:  # noqa: BLE001
                avail, detail = "unknown", repr(exc)
            out["strategist"] = {"provider": m.strategist_provider, "model": getattr(strat, "model_id", None), "availability": avail, "detail": str(detail)[:200]}
        arb = getattr(stack, "arbiter", None) if stack is not None else None
        out["arbiter"] = {
            "requested": self.options.arbiter,
            "built": getattr(arb, "label", None) or getattr(getattr(arb, "kind", None), "value", None),
            "model": getattr(getattr(arb, "client", None), "model", None),
            "provider": getattr(getattr(arb, "client", None), "provider", None),
        }
        v = getattr(self.settings, "vision", None)
        out["vision"] = None if v is None else {"enabled": v.enabled, "model": v.model, "frame_width": v.frame_width, "max_calls_per_decision": v.max_calls_per_decision}
        return out

    def _model_lines(self, agent: LiveAgent) -> list[str]:
        md = self._models(agent)
        s, a, v = md.get("strategist") or {}, md.get("arbiter") or {}, md.get("vision") or {}
        lines = [
            f"strategist: {s.get('provider')} {s.get('model') or ''} ({s.get('availability', 'off')}); knowledge {self.knowledge_mode()}".replace("  ", " "),
            f"skill picker: requested {a.get('requested')}, built {a.get('built')} {a.get('provider') or ''} {a.get('model') or ''}".rstrip(),
            f"vision: {'on' if v.get('enabled') else 'off'} {v.get('model', '')} frame {v.get('frame_width', '')}px".rstrip(),
            f"segment: {self.spec.title}; IGT budget {self.spec.igt_budget_s:.0f}s; variant {self.spec.setup.variant}",
        ]
        if a.get("requested") == "llm" and a.get("built") != "llm":
            lines.append("NOTE: the LLM picker could not be built (see events: not_configured); the coded scheduler decides")
        return lines

    def _usage_limit(self, agent: LiveAgent | None) -> dict[str, Any] | None:
        latch = getattr(getattr(agent, "stack", None), "limit_latch", None) if agent is not None else None
        rec = latch.record() if latch is not None else None
        if rec is None and getattr(self, "reasoning", None) is not None:
            rec = self.reasoning.usage_limit
        return rec

    def _violation(self, msg: str) -> None:
        self.w.violation = msg
        agent = self.agent
        if agent is not None:
            halt = getattr(agent.executive, "halt", None)
            if callable(halt):
                halt(f"pixel-only audit: {msg}")

    async def _ensure_running(self, agent: LiveAgent) -> None:
        """A world paused by the previous session (Game Menu / F3+Esc) is resumed before setup:
        the scenario's deferred setup runs on server ticks."""
        from rsg.core.observation import ScreenType

        obs = await agent.body.observe()
        scr = obs.screen.value_or_none()
        if scr is None:
            # say why (live 2026-10-25 EC2 i1: five starts refused with no clue in any log)
            rd = getattr(obs, "screen", None)
            why = f"{getattr(getattr(rd, 'status', None), 'value', getattr(rd, 'status', None))}: {getattr(rd, 'detail', '') or ''}".strip(": ")
            raise AttemptRefused(f"the screen is unreadable at the start (is the game window visible?){': ' + why if why else ''}"[:400])
        leftover = (ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE, ScreenType.FURNACE, ScreenType.CHEST_SMALL, ScreenType.CHEST_LARGE, ScreenType.CHAT, ScreenType.ADVANCEMENTS,
                    ScreenType.CREDITS, ScreenType.UNKNOWN)
        if scr.screen in leftover:
            # a container screen the previous attempt left open (live W1 2026-10-06: a heartbeat lapse
            # during craft_kit's inventory read left the inventory up; every later trial was refused). Credits / unknown:
            # Esc (body.close_screen); live 2026-10-24 EC2 i1: an inventory under an item tooltip read as the credits
            # and the restarted attempt was refused 'not in a world (screen credits)'.
            r = await agent.body.close_screen()
            self._oplog("closed a leftover screen before setup", f"{scr.screen.value}: {'ok' if r.ok else f'{r.reason} {r.detail}'}")
            obs = await agent.body.observe()
            scr = obs.screen.value_or_none()
            if scr is None:
                raise AttemptRefused("the screen is unreadable after closing a leftover screen")
        if scr.screen is ScreenType.DEATH:
            # the previous attempt died at its very end (route tour 2026-10-07: S5c portal room, silverfish
            # + lava); every later setup was refused on the death screen. Respawn, then the scenario
            # setup teleports and re-kits the player anyway.
            r = await agent.body.click_widget("death.respawn")
            scr = None
            for _ in range(20):
                await asyncio.sleep(0.25)
                obs = await agent.body.observe()
                scr = obs.screen.value_or_none()
                if scr is not None and scr.screen is not ScreenType.DEATH:
                    break
            self._oplog("respawned from a leftover death screen before setup", f"click {'ok' if r.ok else f'{r.reason} {r.detail}'}; screen now {getattr(getattr(scr, 'screen', None), 'value', None)}")
            if scr is None or scr.screen is ScreenType.DEATH:
                raise AttemptRefused("the death screen stayed up after clicking Respawn")
        if scr.screen in (ScreenType.PAUSE_MENU, ScreenType.PAUSE_F3ESC):
            r = await agent.body.actuator.resume()
            if not r.ok:
                raise AttemptRefused(f"could not resume the paused world: {r.reason} {r.detail}")
        elif scr.screen is not ScreenType.IN_GAME:
            raise AttemptRefused(f"the game is not in a world (screen {scr.screen.value}); load the practice world first")
        await self._ensure_f3(agent)
        await self._declare_hitboxes(agent)

    def _frame_size_problem(self, frame: Any) -> str | None:
        """The game image must be the size the client profile declares (``client.window_width`` x
        ``window_height``): GUI slot geometry, the camera model and the calibration records are all
        keyed by it. Live A/B 2026-10-07: the operator enlarged the window from 854x480 to 1496x900 pt
        during attempt 20261007-154250-commander and before 20261007-155613-direct, the mod's frames
        became 2992x1800 under a 1708x960 profile, and both ran on wrong GUI geometry (a craft failed
        ``motor.screen_unreadable``) and off-frame spotter points. GUI-reduced motor frames
        (``shell.gui_reduced``) are not full images and are skipped."""
        if frame is None or getattr(frame, "pixels", None) is None:
            return None
        if (getattr(frame, "meta", None) or {}).get("shell.gui_reduced"):
            return None
        h, w = frame.pixels.shape[:2]
        want = (int(self.settings.client.window_width), int(self.settings.client.window_height))
        if (w, h) == want:
            return None
        return (
            f"frame size changed: the game image is {w}x{h} px but the client profile declares {want[0]}x{want[1]} "
            f"(was the game window resized?); restore the window size or declare RSG__CLIENT__WINDOW_WIDTH={w} RSG__CLIENT__WINDOW_HEIGHT={h}"
        )

    def _lock_matters(self, agent: Any) -> bool:
        return _lock_matters_for(self.options.input_path, capture_path_of(getattr(agent, "body", None)) if agent is not None else None)

    async def _ensure_calibration(self, agent: LiveAgent) -> None:
        """The active client profile's calibration (aim gain from F3 deltas, F3 layout checked
        against the oracle) is measured when missing, before the first attempt on that profile
        (``rsg.runner.calibration_gate``); a failure refuses the attempt."""
        if not self.options.calibrate or not hasattr(getattr(agent.body, "actuator", None), "turn_counts"):
            return
        from rsg.runner.calibration_gate import CalibrationGateError, calibration_status, ensure_profile_calibration

        if calibration_status(self.settings).complete and getattr(agent.body.actuator, "gain", None) is not None:
            return

        async def oracle() -> Any:
            s = await self.arena.sample(with_scenario=False)
            return s.player

        try:
            rep = await ensure_profile_calibration(agent.body, self.settings, oracle=oracle)
        except CalibrationGateError as exc:
            raise AttemptRefused(f"calibration for client profile {self.settings.client.calibration_key()} failed: {exc}") from exc
        self.ev.write_json("calibration.json", rep)
        if rep.get("derived"):
            self._oplog("calibration copied from a render sibling", ", ".join(f"{d['record']} {d['from_key']}->{d['to_key']}" for d in rep["derived"]))
        if rep["actions"]:
            self._oplog("calibrated the active client profile", ", ".join(a["action"] for a in rep["actions"]))

    async def _verify_fov(self, agent: LiveAgent) -> None:
        """The FOV the run declares (client profile ``fov_normal``; every pixel-to-angle step uses
        it) must be the FOV the client renders: measured from two frames 6 degrees of pitch apart
        (:mod:`rsg.perception.calibration.fov_probe`), once per process and client profile. A
        mismatch refuses the attempt. Live micro-bench T1 2026-10-06: the profile declared 110,
        the practice client still rendered the default 70, and every vision-spotter aim landed
        about twice as far off-centre as the target (leaves, grass, snow instead of the trunk)."""
        body = agent.body
        view = getattr(body, "view", None)
        if not self.options.verify_fov or view is None or not hasattr(body, "observe") or not hasattr(body, "look"):
            return
        declared = float(getattr(view, "fov_deg", 0.0) or 0.0)
        key = self.settings.client.calibration_key()
        measured = _FOV_MEASURED.get(key)
        if measured is None:
            measured, detail = await self._measure_fov(agent)
            if measured is None:
                self._oplog("FOV probe inconclusive", detail)
                return
            _FOV_MEASURED[key] = measured
            self._oplog("FOV probe", f"the client renders a vertical FOV of {measured:.1f} (declared {declared:g}; {detail})")
        if abs(measured - declared) > self.options.fov_tolerance_deg:
            # one view can misread (live 2026-10-24 RSGZ-9: 122.2 with a thin margin 0.06 on a river bank, where every
            # earlier probe of the same client read 110 +- 0.2): measure from other directions and refuse only when a
            # second reading also disagrees
            again, detail2 = await self._measure_fov(agent, turns=(90.0, 180.0, 270.0))
            self._oplog("FOV probe again", f"{again if again is None else round(again, 1)} ({detail2})")
            if again is None or abs(again - declared) <= self.options.fov_tolerance_deg:
                _FOV_MEASURED[key] = declared if again is None else again
                return
            measured = again
        if abs(measured - declared) > self.options.fov_tolerance_deg:
            raise AttemptRefused(
                f"the client renders a vertical FOV of about {measured:.0f} but the run declares {declared:g} "
                f"(client.fov_normal): apply the settings profile to the client, or declare RSG__CLIENT__FOV_NORMAL={round(measured)}"
            )

    async def _measure_fov(self, agent: LiveAgent, turns: tuple[float, ...] = (0.0, 90.0, 180.0)) -> tuple[float | None, str]:
        from rsg.core.body import LookMode
        from rsg.core.observation import ObsChannel
        from rsg.perception.calibration.fov_probe import estimate_vfov

        body = agent.body
        tries: list[str] = []
        for turn in turns:
            obs = await body.observe()
            f3 = obs.get(ObsChannel.F3).value_or_none()
            fac = getattr(f3, "facing", None)
            if fac is None:
                tries.append("facing unread")
                continue
            await body.look(turn, 12.0 - fac.pitch, LookMode.REL)
            await asyncio.sleep(0.25)
            a = await body.observe()
            fa, frame_a = getattr(a.get(ObsChannel.F3).value_or_none(), "facing", None), getattr(body, "last_frame", None)
            await body.look(0.0, 6.0, LookMode.REL)
            await asyncio.sleep(0.25)
            b = await body.observe()
            fb, frame_b = getattr(b.get(ObsChannel.F3).value_or_none(), "facing", None), getattr(body, "last_frame", None)
            if fa is None or fb is None or frame_a is None or frame_b is None:
                tries.append("frame or facing missing")
                continue
            est = estimate_vfov(frame_a.pixels, frame_b.pixels, fb.pitch - fa.pitch)
            if est.ok:
                return est.vfov_deg, f"pitch {fa.pitch:.1f} -> {fb.pitch:.1f}, match {est.score:.2f}, margin {est.margin:.2f}"
            tries.append(est.detail)
        return None, "; ".join(tries)

    async def _declare_hitboxes(self, agent: LiveAgent) -> None:
        """Tell the body the F3+B hitboxes are off when its detection source saw no hitbox line
        pattern on a fresh capture: a launched client starts without them (not saved in
        options.txt) and the harness never presses F3+B. With the state unknown the classical
        hitbox extractor runs on every frame (~120 ms of the ~250 ms per capture, live S1
        2026-10-06); declared off, it is skipped (and the actuator keeps tracking F3+B presses)."""
        from rsg.core.observation import ObsChannel

        view = getattr(agent.body, "view", None)
        src_of = getattr(agent.body, "source", None)
        if view is None or not callable(src_of) or getattr(view, "hitboxes_on", None) is not None:
            return
        src = src_of(ObsChannel.DETECTIONS)
        if src is None:
            return
        await agent.body.capture()
        if getattr(src, "hitboxes_on", None) is False:
            view.hitboxes_on = False
            self._oplog("F3+B hitboxes declared off", "no hitbox line pattern on the first capture")

    async def _ensure_f3(self, agent: LiveAgent) -> None:
        """The client profile has the F3 overlay open (``client.f3_open``; a ruleset run verifies
        it in the self-test). The overlay is not saved in options.txt, so a relaunched client
        starts without it: open it with the F3 key when the reader says it is not visible
        (live finding 2026-10-06: every overworld skill was filtered on an unknown dimension)."""
        from rsg.core.input_policy import Chord
        from rsg.core.observation import ObsChannel

        for _ in range(2):
            obs = await agent.body.observe()
            r = obs.get(ObsChannel.F3)
            f3 = r.value_or_none()
            if f3 is not None and (getattr(f3, "xyz", None) is not None or getattr(f3, "dimension", None) is not None):
                return
            if (r.detail or "") != "F3 overlay not visible":
                await asyncio.sleep(0.5)  # unreadable for another reason (a toast): look again, never toggle blindly
                continue
            res = await agent.body.actuator.press_chord(Chord.F3)
            self._oplog("F3 overlay was closed; pressed F3", f"{res.ok} {res.reason}")
            # F3 toggles: never press again before a frame drawn after this press could show it. Mod frames
            # lag ~0.4 s at 30 fps, and a press reported as pixel.focus_lost can still land (live 2026-10-08:
            # two presses 0.3 s apart opened and closed the overlay on both instances).
            for _ in range(8):
                await asyncio.sleep(0.25)
                f3 = (await agent.body.observe()).get(ObsChannel.F3).value_or_none()
                if f3 is not None and (getattr(f3, "xyz", None) is not None or getattr(f3, "dimension", None) is not None):
                    return
        obs = await agent.body.observe()
        f3 = obs.get(ObsChannel.F3).value_or_none()
        if f3 is None:
            raise AttemptRefused(f"the F3 overlay is not readable ({obs.get(ObsChannel.F3).detail})")

    def _feed_clock(self, tick: int) -> None:
        """The agent's clock counts the server's ticks from the oracle samples (SampledTickSource) once it has started."""
        clock = getattr(self, "_clock", None)
        if clock is None or not clock.started:
            return
        if getattr(self, "_ticks", None) is None:
            src = SampledTickSource(running=lambda: not clock.paused)
            src.update(tick)
            if clock.attach_tick_source(src):
                self._ticks = src
            return
        self._ticks.update(tick)

    def _note_sample(self, s: OracleSample) -> None:
        self.w.samples += 1
        if s.error is not None:
            self.w.sample_errors += 1
            self.w.consecutive_errors += 1
        else:
            self.w.consecutive_errors = 0
            if s.igt_ticks is not None:
                self.w.igt_last = s.igt_ticks
                self._feed_clock(s.igt_ticks)
            alive = s.alive
            if self.w.last_alive is True and alive is False:
                self.w.deaths += 1
                self.incident.note_death()
            if alive is not None:
                self.w.last_alive = alive
            sd = ((s.scenario or {}).get("stats") or {}).get("deaths")
            if isinstance(sd, int) and sd > self.w.deaths:
                self.w.deaths = sd
        row = s.brief()
        if self.w.igt0 is not None and s.igt_ticks is not None:
            row["igt_used_s"] = round((s.igt_ticks - self.w.igt0) / TICKS_PER_SECOND, 2)
        try:
            self.ev.append_jsonl("oracle.jsonl", row)
        except OSError:
            pass

    def _note_view(self, agent: LiveAgent) -> None:
        """What the agent believes (its own WorldView), logged beside the oracle sample: the
        main diagnostic for perception / world-model faults. Written by the director only."""
        try:
            v = agent.world_model.latest()
        except Exception:  # noqa: BLE001
            return
        row: dict[str, Any] = {"t": round(time.monotonic(), 3), "seq": v.seq, "phase": v.phase, "epoch": v.stage_epoch, "igt_est": v.clock.igt_ticks}
        for name in ("dimension", "position", "facing", "hud", "screen", "detections", "hazards", "death"):
            r = getattr(v, name, None)
            if r is None:
                continue
            val = r.value
            if name == "hud" and val is not None:
                val = {"health": getattr(val, "health", None), "hunger": getattr(val, "hunger", None), "selected": getattr(val, "selected_slot", None),
                       "hotbar": [None if sl is None else f"{getattr(sl, 'state', '')}:{getattr(getattr(sl, 'stack', None), 'item', '')}" for sl in (getattr(val, "hotbar", None) or ())]}
            elif name == "screen" and val is not None:
                val = getattr(getattr(val, "screen", None), "value", None)
            elif name in ("detections", "hazards") and val is not None:
                val = [getattr(d, "cls", getattr(d, "kind", str(d))) for d in list(val)[:8]]
            row[name] = {"v": jsonable(val), "s": getattr(r.status, "value", str(r.status)), "c": round(float(r.confidence or 0.0), 3), "d": (r.detail or "")[:160]}
        inv = v.inventory
        row["inventory"] = {"known": inv.known, "counts": {f"{k[0]}{'[' + k[1] + ']' if k[1] else ''}": n for k, n in inv.counts().items()}}
        try:
            self.ev.append_jsonl("agent_view.jsonl", row)
        except OSError:
            pass

    def igt_used_s(self) -> float | None:
        if self.w.igt0 is None or self.w.igt_last is None:
            return None
        return (self.w.igt_last - self.w.igt0 - self.w.op_igt_excluded) / TICKS_PER_SECOND

    async def _watch(self, agent: LiveAgent, stack_task: "asyncio.Task[Any]") -> tuple[str, str]:
        spec, opts = self.spec, self.options
        t0 = time.monotonic()
        next_frame = t0 + opts.frame_period_s
        wall_budget = spec.wall_budget()
        while True:
            await asyncio.wait({stack_task}, timeout=opts.sample_period_s)
            op = getattr(self, "_op", None)
            if op is not None and op.paused:
                await op.hold(stack_task)  # no scoring / watchdog while paused; its time is excluded
            now = time.monotonic()
            if self.w.violation is not None:
                return "invalid", f"pixel-only audit: {self.w.violation}"
            s = await self.arena.sample(gate=spec.exit_gate)
            self._note_sample(s)
            self._note_view(agent)
            if self.incident.due and s.error is None:
                await self.incident.capture(getattr(self.arena, "client", None), s, self.ev)
            if s.error is None:
                v = score_gate(spec.exit_gate, s)
                self.w.verdict = v
                if v.passed:
                    self.w.pass_since = self.w.pass_since or now
                    if now - self.w.pass_since >= spec.exit_gate.hold_s:
                        return "passed", f"exit gate held: {spec.exit_gate.describe()}"
                else:
                    self.w.pass_since = None
                if spec.exit_gate.fail_on_death and self.w.deaths > 0:
                    return "failed", "death"
            elif self.w.consecutive_errors >= 10:
                return "game_unavailable", f"oracle unreachable for {self.w.consecutive_errors} samples: {s.error}"
            stuck = self._frozen(agent, s, now)
            if stuck is not None:
                return "stuck", stuck
            size_problem = self._frame_size_problem(getattr(getattr(agent, "body", None), "last_frame", None))
            if size_problem is not None:
                return "invalid", size_problem
            if self.screen_lock_probe is not None and now - self.w.lock_checked >= 5.0 and self._lock_matters(agent):
                self.w.lock_checked = now
                if await asyncio.to_thread(self.screen_lock_probe) is True:
                    return "game_unavailable", "the Mac screen is locked: no frame shows the game and no input reaches it"
            if now - self.w.disk_checked >= 30.0:
                self.w.disk_checked = now
                free = disk_free_gb()
                if free is not None and free < DISK_FLOOR_GB:
                    return "game_unavailable", f"the disk is nearly full ({free:.1f} GB free < {DISK_FLOOR_GB:g} GB): swap cannot grow, ended to keep the Mac stable"
            used = self.igt_used_s()
            if used is not None and used >= spec.igt_budget_s:
                return "timeout", f"IGT budget {spec.igt_budget_s:.0f}s used ({used:.1f}s)"
            if now - t0 - self.w.op_wall_excluded >= wall_budget:
                return "wall_timeout", f"wall budget {wall_budget:.0f}s used (IGT {used}s)"
            if stack_task.done():
                exc = stack_task.exception()
                if exc is not None:
                    return "crashed", f"the stack raised {type(exc).__name__}: {exc}"
                res = stack_task.result()
                return "failed", f"the stack ended: {getattr(res, 'outcome', None)} {getattr(res, 'detail', '')}".strip()
            self._keep_goal()
            if self.w.frame_due or now >= next_frame:
                tag = "periodic" if now >= next_frame else "outcome"
                full = tag == "periodic" and self.w.full_frames < opts.full_frames
                self.ev.save_frame(agent.body.last_frame, tag + ("_full" if full else ""), scale=1.0 if full else opts.frame_scale)
                self.w.full_frames += 1 if full else 0
                self.w.frame_due = False
                if now >= next_frame:
                    next_frame = now + opts.frame_period_s

    def _frozen(self, agent: LiveAgent, s: OracleSample, now: float) -> str | None:
        """The world has not ticked for ``frozen_limit_s`` (wall) while the agent's PauseController
        is not paused (thinking pauses are legitimate, however long): the IGT budget can never
        expire on a frozen world, so the attempt ends as ``stuck`` (live S1 attempt 1, 2026-10-06:
        an unowned F3+Esc pause froze the world for minutes)."""
        w = self.w
        if s.error is not None or s.igt_ticks is None:
            return None
        # a pause / resume loop (live S1 attempt 5: pauses that could not be confirmed over white
        # snow, auto-resumed, pressed again) lets IGT creep: judge the rate over a window too.
        # The rate is IGT per wall second the agent's PauseController did NOT own: think pauses are
        # legitimate however many there are (live S1 2026-10-06 12:44: six Opus thinks of 15-24 s
        # in 150 s left 30 s of running wall time with 29.6 s of IGT, and the attempt was ended
        # 'stuck' at a normal rate).
        pause = getattr(agent, "pause", None)
        ctl_now = bool(getattr(pause, "paused", False))
        owned = _owned_paused_s(pause)
        w.igt_trail.append((now, s.igt_ticks, ctl_now, owned))
        while w.igt_trail and now - w.igt_trail[0][0] > self.options.slow_window_s:
            w.igt_trail.pop(0)
        t0, i0 = w.igt_trail[0][0], w.igt_trail[0][1]
        if now - t0 >= self.options.slow_window_s * 0.98 and getattr(self, "_lockstep", None) is None:  # lockstep: frozen reads are no leak
            running = _running_wall_s(w.igt_trail)
            if running >= self.options.slow_min_running_s:
                igt = (s.igt_ticks - i0) / TICKS_PER_SECOND
                if igt / running < self.options.slow_ratio:
                    return (f"world nearly frozen: IGT advanced {igt:.1f}s in {now - t0:.0f}s wall ({running:.0f}s of it not "
                            "paused by the agent) (pause/resume loop or unconfirmed pauses)")
        ctl_paused = bool(getattr(getattr(agent, "pause", None), "paused", False))
        if w.igt_prev is None or s.igt_ticks != w.igt_prev or ctl_paused:
            w.igt_prev = s.igt_ticks
            w.frozen_since = None
            return None
        w.frozen_since = w.frozen_since or now
        if now - w.frozen_since >= self.options.frozen_limit_s:
            return f"world frozen for {now - w.frozen_since:.0f}s (oracle IGT not advancing, oracle paused={s.paused}) while the agent believed it running"
        return None

    async def _stop_stack(self, agent: LiveAgent, task: "asyncio.Task[Any]", reason: str) -> Any:
        if not task.done():
            halt = getattr(agent.executive, "halt", None)
            if callable(halt):
                halt(f"segment director: {reason}"[:300])
            else:
                agent.executive.stop()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self.options.halt_grace_s)
            except asyncio.TimeoutError:
                log.warning("the stack did not stop within %.0fs; cancelling it", self.options.halt_grace_s)
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        if task.done() and not task.cancelled() and task.exception() is None:
            return task.result()
        return None

    async def _finish(self, clock: GameClock, t_wall0: float) -> tuple[OracleSample | None, GateVerdict | None, dict[str, Any]]:
        """Always: keys released, final scoring, scenario stopped, the game left paused, body stopped."""
        agent = self.agent
        final: OracleSample | None = None
        verdict: GateVerdict | None = None
        op = getattr(self, "_op", None)
        if op is not None:
            await op.stop()
        if agent is not None:
            if hasattr(agent.body, "auto_resume_unexpected"):
                agent.body.auto_resume_unexpected = False  # the game is left paused on purpose below
            try:
                await agent.body.release_all()
            except Exception:  # noqa: BLE001
                log.exception("release_all failed")
            wait_halted = getattr(agent.executive, "wait_halted", None)
            if callable(wait_halted):
                try:
                    await asyncio.wait_for(wait_halted(), timeout=5.0)
                except Exception:  # noqa: BLE001
                    pass
        try:
            final = await self.arena.sample(gate=self.spec.exit_gate)
            self._note_sample(final)
            if final.error is None:
                verdict = score_gate(self.spec.exit_gate, final)
        except Exception:  # noqa: BLE001
            log.exception("final sample failed")
        if agent is not None:
            self.ev.save_frame(agent.body.last_frame, "final", scale=self.options.frame_scale)
        if self.spec.setup.stop_scenario_after and getattr(self.arena, "run_id", None):
            try:
                rec = await self.arena.stop_scenario(f"segment attempt {self.attempt_id} ended")
                self.ev.write_json("scenario_end.json", rec)
            except Exception:  # noqa: BLE001
                log.exception("scenario stop failed")
        timing: dict[str, Any] = {}
        if agent is not None:
            try:
                acc = agent.pause.accountant
                timing = {
                    "pause_count": acc.pause_count,
                    "paused_s": round(acc.paused_seconds(), 2),
                    "paused_by_reason": {k: round(v, 2) for k, v in acc.by_reason().items()},
                    "agent_igt_estimate_s": round(clock.igt_ticks() / TICKS_PER_SECOND, 2) if clock.started else None,
                }
            except Exception:  # noqa: BLE001
                log.exception("pause accounting failed")
            if self.options.leave_paused and op is not None and op.gate_closed():
                timing["left_paused"] = "skipped: the operator pause is on (no input while paused)"
            elif self.options.leave_paused:
                try:
                    if agent.pause.paused:
                        await agent.pause.resume()
                    r = await agent.body.actuator.pause(PauseVariant.ESC_MENU)
                    timing["left_paused"] = bool(getattr(r, "ok", False))
                except Exception as exc:  # noqa: BLE001
                    timing["left_paused"] = f"failed: {exc!r}"[:200]
            try:
                await agent.body.release_all()
            except Exception:  # noqa: BLE001
                pass
            try:
                await agent.body.stop()
            except Exception:  # noqa: BLE001
                log.exception("body stop failed")
        try:
            await self.arena.close()
        except Exception:  # noqa: BLE001
            pass
        timing["rta_s"] = round(time.monotonic() - t_wall0, 2)
        return final, verdict, timing

    def _record(
        self,
        started: str,
        outcome: str,
        cause: str,
        setup: dict[str, Any] | None,
        final: OracleSample | None,
        verdict: GateVerdict | None,
        timing: dict[str, Any],
        stack_result: Any,
        audit: PixelOnlyAudit,
    ) -> dict[str, Any]:
        agent = self.agent
        sup = agent.supervisor if agent is not None else None
        llm: list[Any] = []
        if agent is not None:
            try:
                llm = [jsonable(r) for r in agent.stack.llm_usage()]
            except Exception:  # noqa: BLE001
                pass
        used = self.igt_used_s()
        rec = (setup or {}).get("record") or {}
        return {
            "attempt_id": self.attempt_id,
            "segment": self.spec.id,
            "started": started,
            "arbiter": self.options.arbiter,
            "knowledge_mode": self.knowledge_mode(),
            "strategist": None if self.strategist is None else type(self.strategist).__name__,
            "models": self._models(agent),
            "model_calls": self.reasoning.summary() if getattr(self, "reasoning", None) is not None else None,
            "usage_limit": self._usage_limit(agent),
            "scenario": {"id": self.spec.setup.scenario, "variant": self.spec.setup.variant, "run_id": rec.get("run_id"), **({"anchor_set": self.spec.setup.anchor_set, "anchor": ((setup or {}).get("anchor") or {}).get("id")} if self.spec.setup.anchor_set else {})},
            "outcome": outcome,
            "failure_cause": "" if outcome == "passed" else cause,
            "detail": cause,
            "exit_gate": {
                "spec": self.spec.exit_gate.describe(),
                "watch": self.w.verdict.as_dict() if self.w.verdict is not None else None,
                "final": verdict.as_dict() if verdict is not None else None,
            },
            "igt_s": None if used is None else round(used, 2),
            "igt_budget_s": self.spec.igt_budget_s,
            "rta_s": timing.get("rta_s"),
            "pauses": {"count": timing.get("pause_count"), "paused_s": timing.get("paused_s"), "by_reason": timing.get("paused_by_reason")},
            "agent_igt_estimate_s": timing.get("agent_igt_estimate_s"),
            "deaths": self.w.deaths,
            "supervisor": None if sup is None else {"phase": sup.phase.value, "terminal": getattr(sup.terminal, "value", sup.terminal), "detail": sup.terminal_detail, "milestones": sorted(sup.milestones.snapshot().ids())},
            "executive_steps": getattr(stack_result, "steps", None) if stack_result is not None else (agent.executive.steps if agent is not None else None),
            "decisions": self.w.decisions,
            "skills": self.w.skill_counts,
            "skill_results": self.w.skill_status,
            "directives": {"submitted": self.w.directives_submitted, "verdicts": self.w.directive_verdicts[-5:]},
            "audit": {"ok": audit.ok, "observations": audit.observations, "violations": audit.violations[:5], "declared": audit.declared},
            "final_state": final.brief() if final is not None else None,
            "oracle_samples": self.w.samples,
            "oracle_sample_errors": self.w.sample_errors,
            "left_paused": timing.get("left_paused"),
            "llm_usage": llm,
            "fix_applied": self.options.fix_note,
            "evidence_dir": str(self.ev.dir),
            "operator_pauses": self._op.record() if getattr(self, "_op", None) is not None else None,
            "input_path": self.options.input_path,
            "capture_path": capture_path_of(getattr(agent, "body", None) if agent is not None else None),
            "mode": f"{self.ruleset.mode.value}/{self.ruleset.role.value}",
            "think_pause": self._think.record() if self._think is not None else {"mode": "menu"},
            "lockstep": self._lockstep.record() if self._lockstep is not None else {"on": False},
            "flags": feature_flags(self.options.commander),
            "instance": self.options.instance,
            "client_profile": {"name": self.options.profile, "key": self.settings.client.calibration_key()},
        }


def _lock_matters_for(input_path: str, capture_path: str | None) -> bool:
    """A locked Mac screen stops OS input and window / screen captures, but not background play: with
    mod input AND mod frames the game keeps rendering and taking input while the session is locked
    (live 2026-10-07 00:59: an S1 Commander attempt was ended 'game_unavailable' at 259 s IGT although
    the mod reported 55 fps)."""
    return not (input_path == "mod" and capture_path == "mod")


def capture_path_of(body: Any) -> str | None:
    """Where the body's frames come from: ``"mod"`` (the practice mod's framebuffer copy, background
    play), ``"window"`` (the window's own image) or ``"screen"`` (a screen-region grab); None unknown."""
    grabber = getattr(getattr(body, "capture_source", None), "grabber", None)
    if grabber is None:
        return None
    path = getattr(grabber, "capture_path", None)
    if isinstance(path, str):
        return path
    name = type(grabber).__name__
    if name == "WindowImageGrabber":
        return "window"
    if name == "MssGrabber":
        return "screen"
    return name


def _activate_practice_window() -> dict[str, Any]:
    from .macos import activate_game, find_game_window

    win = find_game_window()
    res = activate_game(win)
    res["window"] = {"id": win.window_id, "pid": win.pid, "title": win.title}
    return res


__all__ = ["AttemptRefused", "DirectorOptions", "GOAL_MODEL_ID", "SegmentDirector", "capture_path_of"]
