"""The Supervisor: one object per run that owns the milestone ledger, the phase and stage
epoch, the directive and risk policy in force, and turns every 1 Hz view into forced
actions, re-plans and a terminal status.

Each :meth:`Supervisor.tick` runs, in order:

1. death handling, on every view (a new death cancels the running call; the answer comes
   after the respawn); the remaining steps only when the 1 Hz IGT tick is due:
2. milestone crediting from verified state (and ``end.arrived`` on every End entry);
3. invariants INV-A..G (forced actions, exit blocks, exclusive banking, re-plans), before
   the exit gate so a block reflects this tick's state. A forced skill that no registered
   skill can run is never queued (and never preempts); an action dropped because it could
   not run is held off for ``loop_cooldown_s`` before the invariant may queue it again;
4. the milestone clock: exit gates (phase changes, stage epoch) and deadlines (fallbacks). A
   fallback skill is queued only when its needs hold (``ClockConfig.fallback_needs``: the
   staircase needs a pickaxe); otherwise it is reported as ``supervisor.deadline_not_forced``;
   the early-game deadlines are held in the clock until a stone pickaxe is verified;
5. the anti-stall levels and the position loop check;
6. the IGT cap and completion.

The supervisor never runs skills itself; the :class:`~rsg.supervisor.executive.Executive`
runs what it forces. It never imports the strategist: re-plans are published as
``ReplanForced`` (plus the core trigger events the strategist scheduler subscribes to), and
an optional ``request_replan(trigger, note)`` callback reaches the scheduler directly.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from rsg.core.bodylock import Priority
from rsg.core.directive import Directive, RiskPolicy
from rsg.core.events import Death, EventBus, NotConfiguredEncountered, PhaseChanged, ReplanForced, Respawned
from rsg.core.knowledge import FactBase, FallbackKind, PhaseId, PhaseTable, load_phase_table
from rsg.core.ledger import MilestoneLedger, WriterKey
from rsg.core.outcome import Outcome, OutcomeStatus, SkillCall
from rsg.core.predicates import PredicateRegistry, default_registry
from rsg.core.records import AttemptOutcome, DeathRecord
from rsg.core.ruleset import Ruleset
from rsg.core.skill import SkillSpec
from rsg.core.strategist import TOP_LEVEL_GOAL, ContextSection, StrategistRequest, StrategistTrigger
from rsg.core.supervision import AlarmTable, InvariantSpec
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView

from .actions import ActionQueue, ActionSource, ForcedAction
from .alarms import AlarmWatchdog
from .clock import TICKS_PER_MINUTE, FallbackRequest, MilestoneClock
from .config import SupervisorConfig
from .context import ExitGateChecker, SupervisorContext
from .deaths import DeathDecision, DeathHandler
from .directives import DirectiveGate
from .events import DeadlineNotForced, ExecutiveError, TerminalReached
from .invariants import InvariantMonitor, InvariantVerdict
from .milestones import MilestoneCrediter
from .predicates import register_supervisor_predicates
from .readings import count_matching
from .stall import AntiStall, LoopDetector, LoopVerdict, StallVerdict

__all__ = ["PhaseSink", "Supervisor", "SupervisorReport"]

SUPERVISOR_OWNER = "rsg.supervisor"
DEATH_RECOVERY_SKILL = "survival.death_recovery"
REENTER_SKILL = "endgame.respawn_and_reenter"


class PhaseSink(Protocol):
    """Who receives the phase and stage epoch (the WorldModel: ``set_phase(..., key=)``)."""

    def set_phase(self, phase: str | None, stage_epoch: int, *, key: object) -> Any: ...


@dataclass
class SupervisorReport:
    ticked: bool = False
    phase_changes: list[PhaseChanged] = field(default_factory=list)
    fallbacks: list[FallbackRequest] = field(default_factory=list)
    actions: list[ForcedAction] = field(default_factory=list)
    replans: list[str] = field(default_factory=list)
    credited: list[str] = field(default_factory=list)
    stall: StallVerdict | None = None
    loop: LoopVerdict | None = None
    death: DeathDecision | None = None
    died: bool = False
    invariants: list[InvariantVerdict] = field(default_factory=list)
    cancel_running: str | None = None  # a reason code when the running call must stop
    terminal: AttemptOutcome | None = None


_TRIGGERS: dict[str, StrategistTrigger] = {
    "deadline": StrategistTrigger.DEADLINE_EXPIRED,
    "stall": StrategistTrigger.STALL,
    "death": StrategistTrigger.DEATH,
    "invariant": StrategistTrigger.INVARIANT_VIOLATED,
    "loop": StrategistTrigger.STALL,
    "operator": StrategistTrigger.OPERATOR,
    "no_option": StrategistTrigger.STALL,
    "alarm": StrategistTrigger.ALARM,
}


class Supervisor:
    """Milestone clock, anti-stall, invariants, alarms, directive gate and deaths for one run."""

    def __init__(
        self,
        ruleset: Ruleset,
        facts: FactBase,
        bus: EventBus,
        *,
        phase_table: PhaseTable | None = None,
        predicates: PredicateRegistry | None = None,
        config: SupervisorConfig | None = None,
        milestones: MilestoneLedger | None = None,
        key: WriterKey | None = None,
        phase_sink: PhaseSink | None = None,
        exit_gates: ExitGateChecker | None = None,
        phase_routes: Mapping[str, Sequence[str]] | None = None,
        skill_names: Callable[[], Iterable[str]] | None = None,
        request_replan: Callable[[StrategistTrigger, str], Any] | None = None,
        start_phase: PhaseId | str = PhaseId.OVERWORLD_KIT,
        invariants: Iterable[InvariantSpec] | None = None,
        alarms: AlarmTable | None = None,
        replace_predicates: bool = False,
        subscribe_deaths: bool = True,
        alarm_lang: Mapping[str, str] | None = None,
    ) -> None:
        if (milestones is None) != (key is None):
            raise ValueError("pass both the MilestoneLedger and its WriterKey, or neither")
        self.ruleset = ruleset
        self.mode = ruleset.mode
        self.bus = bus
        self.facts = facts
        self.config = config or SupervisorConfig()
        self._key = key or WriterKey(SUPERVISOR_OWNER)
        self.milestones = milestones or MilestoneLedger(self._key, self.mode)
        self.phase_sink = phase_sink
        self.request_replan = request_replan
        self.table = phase_table or load_phase_table()
        self.ctx = SupervisorContext(
            mode=self.mode,
            facts=facts,
            phase_table=self.table,
            exit_gates=exit_gates or ExitGateChecker(facts, bus=bus),
            risk=lambda: self.directives.policy_in_force,
            policy=self.config.policy,
            following_eyes=self.config.clock.following_eyes,
            phase=PhaseId(start_phase),
        )
        self.predicates = register_supervisor_predicates(predicates if predicates is not None else default_registry(), self.ctx, replace=replace_predicates)
        self.clock = MilestoneClock(
            self.ctx,
            self.predicates,
            bus,
            config=self.config.clock,
            phase_routes=phase_routes,
            on_phase_change=self._on_phase_change,
            reached=self.milestones.reached,
        )
        self.directives = DirectiveGate(self.clock, bus, skill_names=skill_names, strict=self.config.strict_directives, now_tick=self._now_tick)
        self.stall = AntiStall(self.ctx, bus, self.table.anti_stall, self.config.stall)
        self.loops = LoopDetector(self.ctx, bus, self.table.anti_stall, self.config.stall)
        self.invariants = InvariantMonitor(self.ctx, bus, specs=invariants, config=self.config.invariants)
        self.deaths = DeathHandler(self.ctx, bus, config=self.config.deaths)
        self.crediter = MilestoneCrediter(self.ctx, self.milestones, self._key, bus, self.mode)
        self.actions = ActionQueue(
            bus,
            max_attempts=self.config.executive.forced_attempts,
            now_tick=self._now_tick,
            hold_ticks=int(self.config.stall.loop_cooldown_s * TICKS_PER_SECOND),
        )
        self._skill_names = skill_names
        self._unrunnable_reported: set[str] = set()
        self._no_action_violations: set[str] = set()
        self.watchdog = AlarmWatchdog(ruleset.timing_tier, bus, risk=lambda: self.directives.policy_in_force, table=alarms, config=self.config.alarms, lang=alarm_lang)
        if subscribe_deaths:
            bus.subscribe(self.deaths.on_death_event, Death)
            bus.subscribe(self.deaths.on_respawn_event, Respawned)
        self._last_tick: int | None = None
        self._now = 0
        self.replan_count = 0
        self.terminal: AttemptOutcome | None = None
        self.terminal_detail = ""

    # -- identity -----------------------------------------------------------------------------------------------
    @property
    def phase(self) -> PhaseId:
        return self.ctx.phase

    @property
    def stage_epoch(self) -> int:
        return self.ctx.stage_epoch

    @property
    def completed(self) -> bool:
        return self.clock.completed

    @property
    def policy_in_force(self) -> RiskPolicy:
        return self.directives.policy_in_force

    def directive(self) -> Directive | None:
        return self.directives.current(self.stage_epoch)

    def phase_for_views(self) -> tuple[str | None, int]:
        """``(phase, stage_epoch)`` for a view provider that takes a phase callable (SimViews)."""
        return self.ctx.phase.value, self.ctx.stage_epoch

    def _now_tick(self) -> int:
        return self._now

    def set_skill_names(self, names: Callable[[], Iterable[str]]) -> None:
        """Who can run forced skills (the executive passes its registry's ``names``)."""
        self._skill_names = names
        self.directives.set_skill_names(names)

    def _runnable(self, skill: str) -> bool | None:
        """``True``/``False`` when the skill registry is known, ``None`` when nobody said."""
        if self._skill_names is None:
            return None
        try:
            return skill in set(self._skill_names())
        except Exception as exc:  # noqa: BLE001
            self.bus.publish(ExecutiveError(step="skill_names", error=repr(exc)))
            return None

    def bind_world_model(self, world_model: Any) -> None:
        """Hand the WorldModel the MilestoneLedger and key; it becomes the phase sink."""
        world_model.bind_supervisor(self.milestones, self._key)
        self.phase_sink = world_model

    def _on_phase_change(self, old: PhaseId | None, new: PhaseId, epoch: int) -> None:
        if old is not None:
            self.actions.drop_phase(new.value)
            self.stall.reset(self._now)
        if self.phase_sink is not None:
            try:
                self.phase_sink.set_phase(new.value, epoch, key=self._key)
            except Exception as exc:  # noqa: BLE001 - the phase is the supervisor's; a sink failure is logged
                self.bus.publish(ExecutiveError(step="phase_sink", error=repr(exc)))

    def start(self, view: WorldView) -> None:
        self._now = view.clock.igt_ticks
        if not self.clock.started:
            self.clock.start(self._now)

    # -- strategist ------------------------------------------------------------------------------------------------
    def next_milestone(self) -> str:
        return self.clock.next_milestone()

    def strategist_state(self, view: WorldView | None = None) -> dict[str, Any]:
        """Fields for ``rsg.strategist.StrategistState(**fields)`` (the runner adapts; no import here)."""
        return {
            "phase": self.ctx.phase.value,
            "stage_epoch": self.ctx.stage_epoch,
            "next_milestone": self.next_milestone(),
            "deadlines": self.clock.thresholds(),
            "deadline_remaining": {} if view is None else self.clock.remaining(view),
        }

    def check_strategist_request(self, request: StrategistRequest) -> bool:
        """INV-G: the request restates the top-level goal and the supervisor's next milestone."""
        goal = request.sections.get(ContextSection.GOAL, "")
        nm = self.next_milestone()
        problems = []
        if TOP_LEVEL_GOAL not in goal:
            problems.append("top-level goal missing")
        if nm not in goal or request.next_milestone != nm:
            problems.append(f"next milestone is {nm!r}, request says {request.next_milestone!r}")
        if request.stage_epoch != self.ctx.stage_epoch:
            problems.append(f"stage epoch {request.stage_epoch} != {self.ctx.stage_epoch}")
        self.ctx.goal_restated = not problems
        self.ctx.goal_detail = "; ".join(problems)
        return not problems

    def _replan(self, reason: str, source: str, report: SupervisorReport) -> None:
        self.replan_count += 1
        self.bus.publish(ReplanForced(reason=reason, count=self.replan_count))
        report.replans.append(reason)
        if self.request_replan is not None:
            try:
                self.request_replan(_TRIGGERS.get(source, StrategistTrigger.OPERATOR), reason)
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(ExecutiveError(step="request_replan", error=repr(exc)))

    def request_replan_now(self, reason: str, source: str = "operator") -> None:
        self._replan(reason, source, SupervisorReport())

    # -- fallbacks -> actions ------------------------------------------------------------------------------------------
    def fallback_unmet(self, skill: str, view: WorldView | None) -> str | None:
        """Why a deadline / stall fallback skill cannot run now (``ClockConfig.fallback_needs``), or None.

        Such a fallback is reported (``supervisor.deadline_not_forced``), never queued: forcing it only
        fails (``overworld.staircase_down`` with no pickaxe ended ``overworld.no_tool`` 25 times in 24 S1
        attempts) and cuts the model's own plan. An unknown inventory does not prove the need."""
        needs = self.config.clock.fallback_needs.get(skill)
        if not needs:
            return None
        n = None if view is None else count_matching(view, needs)
        if n:
            return None
        what = ", ".join(i.removeprefix("minecraft:") for i in needs)
        return f"{skill} needs one of {what}; " + ("the verified inventory has none" if n == 0 else "the inventory is not verified")

    def _carry_out(self, req: FallbackRequest, source: ActionSource, report: SupervisorReport, *, phase_bound: bool = True, view: WorldView | None = None) -> None:
        fb = req.fallback
        report.fallbacks.append(req)
        if fb.kind is FallbackKind.SKILL:
            unmet = self.fallback_unmet(fb.target, view) if source in (ActionSource.FALLBACK, ActionSource.STALL) else None
            if unmet is not None:
                self.bus.publish(DeadlineNotForced(stamp=view.stamp if view is not None else None, deadline_id=req.deadline_id, fallback_id=fb.id, reason="infeasible", skill=fb.target, detail=unmet[:300]))
                return
            a = self.actions.push(
                ForcedAction(
                    source=source,
                    source_id=fb.id,
                    skill=fb.target,
                    params=dict(fb.params),
                    priority=Priority.SUPERVISOR,
                    phase=self.ctx.phase.value,
                    phase_bound=phase_bound,
                    created_tick=req.tick,
                    reason=req.reason,
                )
            )
            report.actions.append(a)
        elif fb.kind is FallbackKind.REPLAN:
            if fb.params.get("require_route_change"):
                self.clock.abandon_route(tick=req.tick, reason=req.reason)
            self._replan(f"{fb.id}: {req.reason}", req.source, report)

    # -- tick ---------------------------------------------------------------------------------------------------
    def due(self, view: WorldView) -> bool:
        t = view.clock.igt_ticks
        return self._last_tick is None or t - self._last_tick >= self.config.clock.tick_interval_ticks or t < self._last_tick

    def tick(self, view: WorldView, *, force: bool = False) -> SupervisorReport:
        """The 1 Hz supervisor step. Cheap no-op when not due (call it from any loop)."""
        report = SupervisorReport()
        if self.terminal is not None:
            report.terminal = self.terminal
            return report
        tick = view.clock.igt_ticks
        self._now = max(self._now, tick)
        if not self.clock.started:
            self.clock.start(tick)
        # deaths run on every view: IGT stops while the death screen is up, so a 1 Hz IGT gate
        # would never see the episode confirmed or the respawn
        try:
            self._step_deaths(view, report)
        except Exception as exc:  # noqa: BLE001 - one broken step must not stop supervision
            self.bus.publish(ExecutiveError(step="deaths", error=repr(exc)))
        if not force and not self.due(view):
            return report
        report.ticked = True
        self._last_tick = tick
        try:
            self._step_milestones(view, report)
        except Exception as exc:  # noqa: BLE001
            self.bus.publish(ExecutiveError(step="milestones", error=repr(exc)))
        if report.credited:
            view = view.evolve(milestones=self.milestones.snapshot())
            self._refresh_sink()
        for step, fn in (
            ("invariants", self._step_invariants),
            ("clock", self._step_clock),
            ("stall", self._step_stall),
            ("terminal", self._step_terminal),
        ):
            try:
                view = fn(view, report) or view
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(ExecutiveError(step=step, error=repr(exc)))
        report.terminal = self.terminal
        return report

    def _refresh_sink(self) -> None:
        refresh = getattr(self.phase_sink, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(ExecutiveError(step="phase_sink_refresh", error=repr(exc)))

    def _step_deaths(self, view: WorldView, report: SupervisorReport) -> None:
        was_dead = self.deaths.dead
        decision = self.deaths.observe(view)
        if self.deaths.dead and not was_dead:
            report.died = True
            report.cancel_running = "core.death"
            self.actions.clear()  # everything queued before the death assumed the old inventory and position
        if decision is None:
            return
        report.death = decision
        tick = view.clock.igt_ticks
        if decision.fallback_id is not None:
            req = self.clock.trigger_fallback(decision.fallback_id, source="death", reason=decision.reason, tick=tick, view=view)
            self._carry_out(req, ActionSource.DEATH, report, phase_bound=False)
        elif decision.action == "replan":
            self._replan(decision.reason, "death", report)

    def _step_milestones(self, view: WorldView, report: SupervisorReport) -> None:
        credited = self.crediter.check_state(view)
        report.credited += credited
        if "end.arrived" in credited:
            self.deaths.note_end_reentered()

    def _step_clock(self, view: WorldView, report: SupervisorReport) -> WorldView:
        cr = self.clock.tick(view)
        report.phase_changes += cr.phase_changes
        if cr.phase_changes:
            view = view.evolve(phase=self.ctx.phase.value, stage_epoch=self.ctx.stage_epoch)
        for req in cr.fallbacks:
            self._carry_out(req, ActionSource.FALLBACK, report, view=view)
        return view

    def _step_stall(self, view: WorldView, report: SupervisorReport) -> None:
        if self.deaths.dead:
            return
        verdict = self.stall.update(view)
        report.stall = verdict
        tick = view.clock.igt_ticks
        if verdict is not None:
            why = f"stall level {verdict.level}: no ledger progress for {verdict.seconds_without_progress:.0f} s in {verdict.phase}"
            if verdict.level >= 2 and verdict.fallback_id is not None:
                req = self.clock.trigger_fallback(verdict.fallback_id, source="stall", reason=why, tick=tick, view=view)
                self._carry_out(req, ActionSource.STALL, report, view=view)
            else:
                self._replan(why, "stall", report)
            if verdict.terminal:
                self._set_terminal(AttemptOutcome.STALLED, f"{why}; {self.stall.level3_count} level-3 expiries")
        loop = self.loops.observe(view)
        if loop is not None:
            report.loop = loop
            report.cancel_running = report.cancel_running or "supervisor.loop"
            self._replan(f"loop: {loop.detail}", "loop", report)

    def _step_invariants(self, view: WorldView, report: SupervisorReport) -> None:
        tick = view.clock.igt_ticks
        verdicts = self.invariants.evaluate(view, tick)
        report.invariants = verdicts
        for v in verdicts:
            inv = v.spec.id
            act = v.action
            if v.result.holds is True:
                self.actions.resolve(ActionSource.INVARIANT, inv)
                self.actions.release(ActionSource.INVARIANT, inv)
                self._no_action_violations.discard(inv)
                if act.block_exit:
                    self.clock.unblock_exit(inv)
                continue
            if v.result.holds is None:
                continue
            if act.block_exit:
                self.clock.block_exit(inv, v.result.detail)
            if act.replan and v.newly_violated:
                self._replan(f"{inv}: {v.result.detail}", "invariant", report)
            skill = v.result.required_action
            if not skill:
                self.actions.resolve(ActionSource.INVARIANT, inv)
                if act.replan_without_action and inv not in self._no_action_violations:
                    self._replan(f"{inv}: {v.result.detail}", "invariant", report)
                self._no_action_violations.add(inv)
                continue
            self._no_action_violations.discard(inv)
            if self.deaths.dead or self.deaths.death_visible(view):
                continue
            if self._runnable(skill) is False:
                # nobody can run it: queueing it would only preempt (or starve) everything else
                self.actions.resolve(ActionSource.INVARIANT, inv)
                if skill not in self._unrunnable_reported:
                    self._unrunnable_reported.add(skill)
                    self.bus.publish(NotConfiguredEncountered(component=f"skill:{skill}", what_to_set=f"register skill {skill} ({inv} needs it)"))
                if v.newly_violated and not act.replan:
                    self._replan(f"{inv}: {v.result.detail} (no registered skill {skill})", "invariant", report)
                continue
            if self.actions.held((ActionSource.INVARIANT.value, inv, skill), tick):
                continue
            reflex = act.reflex_when_health_dropping and v.health_dropping
            a = self.actions.push(
                ForcedAction(
                    source=ActionSource.INVARIANT,
                    source_id=inv,
                    skill=skill,
                    priority=Priority.REFLEX if reflex else Priority.SUPERVISOR,
                    preempt=act.preempt or reflex,
                    exclusive=act.exclusive,
                    phase=self.ctx.phase.value,
                    phase_bound=False,
                    created_tick=tick,
                    reason=v.result.detail,
                )
            )
            self.actions.resolve(ActionSource.INVARIANT, inv, keep_skill=skill)
            if v.newly_violated:
                report.actions.append(a)
            if a.preempt:
                report.cancel_running = report.cancel_running or "supervisor.preempted"

    def _step_terminal(self, view: WorldView, report: SupervisorReport) -> None:
        if self.clock.completed:
            self._set_terminal(AttemptOutcome.COMPLETED, "exit portal entered (credits)")
            return
        if self.config.executive.respect_cap and view.clock.igt_ticks >= self.ruleset.igt_cap_minutes * TICKS_PER_MINUTE:
            self._set_terminal(AttemptOutcome.TIMEOUT_CAP, f"IGT cap of {self.ruleset.igt_cap_minutes:g} minutes reached")

    def _set_terminal(self, outcome: AttemptOutcome, detail: str) -> None:
        if self.terminal is not None:
            return
        self.terminal = outcome
        self.terminal_detail = detail
        self.bus.publish(TerminalReached(outcome=outcome.value, detail=detail))

    def set_terminal(self, outcome: AttemptOutcome, detail: str) -> None:
        """Executive / operator: end the run with ``outcome``."""
        self._set_terminal(outcome, detail)

    # -- outcomes ---------------------------------------------------------------------------------------------------
    def on_call_started(self, call: SkillCall, view: WorldView) -> None:
        self.loops.start_call(call, view.clock.igt_ticks)

    def on_outcome(
        self,
        call: SkillCall,
        outcome: Outcome,
        view: WorldView,
        *,
        spec: SkillSpec | None = None,
        action: ForcedAction | None = None,
        tracked: bool = True,
        interrupted: bool = False,
    ) -> list[str]:
        """After every call: milestones (credited only in-mode), loops, forced-action bookkeeping.

        ``tracked=False`` for a concurrent reflex: the main call's position-loop tracking stays on.
        ``interrupted=True`` when the supervisor cancelled the call or paused the world while it
        ran (death, preemption, an alarm pause): a failure then says nothing about the call, so
        it neither counts toward a loop nor uses up a forced action's attempts.
        """
        if tracked:
            self.loops.end_call()
        credited: list[str] = []
        try:
            credited = self.crediter.credit_outcome(spec, outcome, view)
        except Exception as exc:  # noqa: BLE001
            self.bus.publish(ExecutiveError(step="credit_outcome", error=repr(exc)))
        if credited:
            self._refresh_sink()
        failed_by_interruption = interrupted and not outcome.status.is_success
        loop = None if failed_by_interruption else self.loops.note_outcome(call, outcome, view.clock.igt_ticks)
        if loop is not None:
            self._replan(f"loop: {loop.detail}", "loop", SupervisorReport())
        if action is not None:
            if not failed_by_interruption:
                self.actions.complete(action, outcome)
            gone = self.actions.get(action.action_id) is None
            if call.skill == DEATH_RECOVERY_SKILL and gone:
                self.deaths.mark_recovered(outcome.credited_in(self.mode))
            if call.skill == REENTER_SKILL and outcome.status is OutcomeStatus.SUCCEEDED:
                self.deaths.note_end_reentered()
        return credited

    def death_records(self) -> tuple[DeathRecord, ...]:
        return self.deaths.records()
