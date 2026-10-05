"""The executive decision loop: view -> forced actions -> options -> arbiter -> one skill call.

One :meth:`Executive.step`:

1. take a fresh view; run the supervisor's 1 Hz tick (when due) and the frame-rate alarms;
2. **alarms** (never on the death screen): pause tier: press Esc through the
   ``PauseController``, offer the alarm's reflex as an *advisory* option (offered, never
   forced over the arbiter's choice; timing-window reflexes such as the water-bucket clutch
   are not offered at all, ``pause_tier_reflex_denylist``), request a re-plan, and decide
   with the world frozen, then resume; realtime tier: run the reflex at once under a
   REFLEX-priority lease (it preempts any skill);
3. **death**: while the death screen is up, only the supervisor's respawn click runs (a
   pending alarm pause is resumed first);
4. **decide** (inside ``pause.think`` for slow arbiters in the pause tier): the option
   generator gets the pending forced actions (fallbacks, invariant actions, death recovery,
   alarm reflexes) and the active sub-route; an exclusive action (INV-C banking) and loop
   cool-downs narrow the set; the arbiter chooses; when it is UNAVAILABLE or INVALID the
   coded fallback scheduler (passed in by the runner) chooses; when a forced action was
   offered and the arbiter chose something else, the supervisor's call runs instead;
5. **run** the call with ``run_skill_call`` under a body lease, then credit milestones only
   when ``outcome.credited_in(mode)`` holds, feed the loop detector, the forced-action queue,
   the arbiter's history and the runner's ``on_outcome`` hook (``WorldModel.ingest_outcome``).

:meth:`Executive.run` adds a monitor task that keeps checking the supervisor and the
alarms at frame rate while a skill runs: a new death, a preempting invariant (INV-B, INV-E
at REFLEX priority) or a position loop cancels the running call; a pause-tier alarm pauses
the world; a realtime alarm starts the reflex, whose REFLEX lease preempts the skill.

Pause safety: no lease-taking action (a skill call, a reflex, the respawn click) starts while
the world is paused. The executive resumes first; when the resume cannot be confirmed the
action is skipped for this cycle (``supervisor.executive_error``) and the cycle counts as
unavailable. Calls the supervisor interrupted (cancelled, or the world paused under them)
are reported as ``interrupted`` and count neither toward loops nor toward forced attempts.

Terminal statuses: COMPLETED (credits), TIMEOUT_CAP, STALLED (level-3 expiries beyond the
limit), NOT_CONFIGURED (``not_configured_after`` consecutive cycles in which nothing could
run because a dependency is missing: no skills registered, options offered but the arbiter
and its fallback UNAVAILABLE, INVALID or raising, a resume that cannot be confirmed, or
every outcome ``core.not_configured``). Nothing is ever fabricated: no decision without an
arbiter, no milestone without accepted evidence.
"""

import asyncio
import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from pydantic import ValidationError

from rsg.core.arbiter import Arbiter, ArbiterDecision, ArbiterKind, ArbiterStatus, validate_decision
from rsg.core.bodylock import BodyLock, Lease, Priority
from rsg.core.clock import GameClock, PauseController, PauseReason
from rsg.core.errors import ContractViolation, NotConfigured, RulesetViolation, Unavailable
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.gates import OfferedOption, OptionGenerator, OptionSet
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordinateBook, InventoryLedger
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus, SkillCall
from rsg.core.predicates import PredicateRegistry, PredicateSpec
from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import TimingTier
from rsg.core.skill import CancellationToken, SkillContext, SkillRegistry, WorldViewProvider, run_skill_call
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.options import ForcedOption
from rsg.gates.policy import confident_value
from rsg.gates.signals import COMBAT_TAGS

from .actions import ActionSource, ForcedAction
from .alarms import AlarmHit
from .config import ExecutiveConfig
from .events import ExecutiveError, ForcedOverride, OptionsRestricted, ReflexUnavailable, RespawnClicked
from .stall import params_key
from .supervisor import Supervisor, SupervisorReport

__all__ = ["Executive", "ExecutiveResult", "StepReport"]

RESPAWN_WIDGET = "death.respawn"
EAT_SKILL = "survival.eat"
FAST_ARBITERS = frozenset({ArbiterKind.CODED, ArbiterKind.RANDOM})


@dataclass
class StepReport:
    view_seq: int = 0
    supervisor: SupervisorReport | None = None
    alarms: list[AlarmHit] = field(default_factory=list)
    option_set: OptionSet | None = None
    decision: ArbiterDecision | None = None
    call: SkillCall | None = None
    outcome: Outcome | None = None
    forced: ForcedAction | None = None
    overridden: bool = False
    idle_reason: str | None = None
    respawn_clicked: bool = False
    terminal: AttemptOutcome | None = None


@dataclass(frozen=True)
class ExecutiveResult:
    outcome: AttemptOutcome | None
    steps: int
    detail: str = ""


@dataclass
class _Running:
    call: SkillCall
    token: CancellationToken
    lease: Lease
    action: ForcedAction | None


class Executive:
    """Runs the supervisor's forced actions and the arbiter's choices, one skill call at a time."""

    def __init__(
        self,
        supervisor: Supervisor,
        *,
        clock: GameClock,
        pause: PauseController,
        lock: BodyLock,
        views: WorldViewProvider,
        skills: SkillRegistry,
        options: OptionGenerator,
        arbiter: Arbiter,
        inventory: InventoryLedger,
        coords: CoordinateBook,
        fallback_arbiter: Arbiter | None = None,
        facts: FactBase | None = None,
        predicates: PredicateRegistry | None = None,
        bus: EventBus | None = None,
        config: ExecutiveConfig | None = None,
        on_outcome: Callable[[Outcome], Any] | None = None,
        context_extras: Mapping[str, Any] | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.ruleset = supervisor.ruleset
        self.tier = self.ruleset.timing_tier
        self.clock = clock
        self.pause = pause
        self.lock = lock
        self.views = views
        self.skills = skills
        self.options = options
        self.arbiter = arbiter
        self.fallback_arbiter = fallback_arbiter
        self.inventory = inventory
        self.coords = coords
        self.facts = facts or supervisor.facts
        self.predicates = predicates or supervisor.predicates
        self.bus = bus or supervisor.bus
        self.config = config or supervisor.config.executive
        self.on_outcome = on_outcome
        self.context_extras = dict(context_extras or {})
        self.last_option_set: OptionSet | None = None
        self._last_seq = -1
        self._running: _Running | None = None
        self._reflex_task: asyncio.Task[Outcome | None] | None = None
        self._alarm_paused = False
        self._unavailable_streak = 0
        self._last_respawn_click = -1e18
        self._last_idle_replan_tick: int | None = None
        self._unregistered_reported: set[str] = set()
        self._stopped = False
        self._interrupts = 0  # bumped whenever the supervisor pauses the world or cancels a call
        self._takes_forced = self._accepts_forced(options)
        self._forced_unsupported_reported = False
        self.steps = 0
        supervisor.directives.set_offered_source(lambda: self.last_option_set)
        supervisor.set_skill_names(self.skills.names)

    @staticmethod
    def _accepts_forced(options: OptionGenerator) -> bool:
        """Whether the generator's ``options`` takes the ``forced=``/``routes=`` keywords (decided once)."""
        fn = getattr(options, "options", None)
        if fn is None:
            return False
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return True
        return "forced" in params and "routes" in params

    # -- views ----------------------------------------------------------------------------------------------------
    async def _next_view(self) -> WorldView:
        try:
            view = await self.views.next_view(self._last_seq, timeout_s=self.config.view_timeout_s)
        except Exception as exc:  # noqa: BLE001 - perception trouble must not kill the loop
            self.bus.publish(ExecutiveError(step="next_view", error=repr(exc)))
            view = self.views.latest()
        self._last_seq = view.seq
        return view

    # -- supervisor + alarms -----------------------------------------------------------------------------------------
    def _cancel_running(self, reason: str) -> None:
        run = self._running
        if run is None or run.token.cancelled:
            return
        self._interrupts += 1
        run.token.cancel(reason)

    def _can_serve(self, action: ForcedAction) -> bool:
        """A forced action the executive could actually run next (registered, not gate-blocked last time)."""
        if action.skill not in self.skills:
            return False
        los = self.last_option_set
        if los is None or action.skill in los.offered_names():
            return True
        return not any(s == action.skill for s, _g in los.removed)

    def _apply_report(self, sr: SupervisorReport) -> None:
        if sr.cancel_running is None or self._running is None:
            return
        if sr.cancel_running == "supervisor.preempted":
            head = next((a for a in self.supervisor.actions.preempting() if not a.advisory), None)
            run = self._running
            if head is None or not self._can_serve(head):
                return  # never cancel a call for an action that cannot run next
            if run.action is not None and run.action.key == head.key:
                return
            if run.action is not None and int(run.action.priority) >= int(head.priority):
                return
        self._cancel_running(sr.cancel_running)

    async def _ensure_running(self, step: str) -> bool:
        """Resume the world before a lease-taking action; ``False`` when it stays paused."""
        if not self.clock.paused:
            return True
        try:
            await self.pause.resume()
        except (Unavailable, RulesetViolation) as exc:
            self.bus.publish(ExecutiveError(step=f"{step}.resume", error=repr(exc)))
            return False
        if self.clock.paused:
            self.bus.publish(ExecutiveError(step=f"{step}.resume", error="the world is still paused"))
            return False
        self._alarm_paused = False
        return True

    async def _alarm(self, hit: AlarmHit, view: WorldView, *, inline: bool) -> None:
        if hit.is_pause:
            if self.tier is TimingTier.PAUSE and not self.clock.paused:
                try:
                    await self.pause.pause(PauseReason.ALARM)
                    self._alarm_paused = True
                    self._interrupts += 1
                except (Unavailable, RulesetViolation) as exc:
                    self.bus.publish(ExecutiveError(step="alarm_pause", error=repr(exc)))
            elif self.clock.paused:
                self._alarm_paused = True
            self._cancel_running("supervisor.alarm")
            reflex = hit.alarm.realtime_tier_action
            if reflex and reflex not in self.config.pause_tier_reflex_denylist:
                # offered to the planner, never forced: the decision is made with the world frozen
                self.supervisor.actions.push(
                    ForcedAction(
                        source=ActionSource.ALARM,
                        source_id=hit.alarm_id,
                        skill=reflex,
                        priority=Priority.REFLEX,
                        advisory=True,
                        phase=self.supervisor.phase.value,
                        phase_bound=False,
                        created_tick=hit.tick,
                        reason=hit.detail,
                    )
                )
            self.supervisor.request_replan_now(f"alarm {hit.alarm_id}: {hit.detail}", "alarm")
            return
        if inline:
            await self._run_reflex(hit, view)
        elif self._reflex_task is None or self._reflex_task.done():
            self._reflex_task = asyncio.create_task(self._run_reflex(hit, view), name=f"reflex:{hit.action}")

    async def _run_reflex(self, hit: AlarmHit, view: WorldView) -> Outcome | None:
        """Realtime tier: the reflex under a REFLEX lease (preempts the running skill)."""
        name = hit.action
        if not await self._ensure_running("reflex"):
            return None
        if name not in self.skills:
            self.bus.publish(ReflexUnavailable(alarm_id=hit.alarm_id, reflex=name))
            lease = await self.lock.acquire(f"reflex:{name}", Priority.REFLEX)
            try:
                await lease.body.release_all()
            finally:
                lease.release()
            return None
        try:
            call = self.skills.make_call(name, {}, issued_by=Issuer.REFLEX, stage_epoch=self.supervisor.stage_epoch)
        except (ValueError, ValidationError) as exc:
            self.bus.publish(ExecutiveError(step="reflex_call", error=repr(exc)))
            return None
        outcome, _ = await self._execute(call, Priority.REFLEX, view, None, track=False)
        return outcome

    async def monitor_once(self, view: WorldView) -> SupervisorReport:
        """Frame-rate checks while a call runs: supervisor tick (when due), alarms, preemption."""
        sr = self.supervisor.tick(view)
        self._apply_report(sr)
        if sr.terminal is not None:
            self._cancel_running("supervisor.terminal")
        if not self._dead(view):
            for hit in self.supervisor.watchdog.check(view):
                await self._alarm(hit, view, inline=False)
        return sr

    def _dead(self, view: WorldView) -> bool:
        """Dead, or the death screen is up: alarms are meaningless and nothing but the respawn runs."""
        return self.supervisor.deaths.dead or bool(self.supervisor.deaths.death_visible(view))

    async def _monitor_loop(self) -> None:
        seq = -1
        while not self._stopped:
            try:
                if self._running is None and (self._reflex_task is None or self._reflex_task.done()):
                    await asyncio.sleep(self.config.monitor_poll_s)
                    continue
                view = await self.views.next_view(seq, timeout_s=self.config.monitor_poll_s)
                if view.seq == seq:
                    await asyncio.sleep(self.config.monitor_poll_s)
                    continue
                seq = view.seq
                await self.monitor_once(view)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(ExecutiveError(step="monitor", error=repr(exc)))
                await asyncio.sleep(self.config.monitor_poll_s)

    # -- deciding ---------------------------------------------------------------------------------------------------
    def _usable_actions(self) -> list[ForcedAction]:
        out = []
        for a in self.supervisor.actions.pending():
            if a.skill in self.skills:
                out.append(a)
                continue
            if a.skill not in self._unregistered_reported:
                self._unregistered_reported.add(a.skill)
                self.bus.publish(NotConfiguredEncountered(component=f"skill:{a.skill}", what_to_set=f"register skill {a.skill} (owning module not enabled)"))
            self.supervisor.actions.drop(a, "skill_not_registered", f"{a.source.value} {a.source_id}")
        return out

    def _generate(self, view: WorldView, forced: Sequence[ForcedAction]) -> OptionSet:
        directive = self.supervisor.directive()
        fo = [ForcedOption(skill=a.skill, params=dict(a.params), reason=f"{a.source.value}:{a.source_id}") for a in forced]
        routes = self.supervisor.clock.active_routes()
        if self._takes_forced:
            return self.options.options(view, directive, self.skills, forced=fo, routes=routes)  # type: ignore[call-arg]
        if fo and not self._forced_unsupported_reported:
            self._forced_unsupported_reported = True
            self.bus.publish(ExecutiveError(step="options", error="the option generator takes no forced=/routes=: forced actions cannot be offered"))
        return self.options.options(view, directive, self.skills)

    def _restrict(self, os_: OptionSet, forced: Sequence[ForcedAction], tick: int) -> OptionSet:
        exclusive = any(a.exclusive for a in forced)
        forced_names = {a.skill for a in forced}
        cooling = self.supervisor.loops.cooling(tick)
        kept: list[OfferedOption] = []
        removed: list[tuple[str, str]] = []
        for o in os_.offered:
            if exclusive and o.skill not in forced_names:
                removed.append((o.skill, "supervisor.exclusive"))
            elif o.skill not in forced_names and (o.skill, params_key(o.params)) in cooling:
                removed.append((o.skill, "supervisor.loop_cooldown"))
            else:
                kept.append(o)
        if not removed:
            return os_
        new = os_.model_copy(update={"offered": tuple(kept), "removed": (*os_.removed, *removed)})
        self.bus.publish(OptionsRestricted(option_set_id=os_.option_set_id, kept=[o.skill for o in kept], removed=removed))
        return new

    async def _choose(self, view: WorldView, os_: OptionSet) -> ArbiterDecision | None:
        directive = self.supervisor.directive()
        decision: ArbiterDecision | None = None
        for arb in (self.arbiter, self.fallback_arbiter):
            if arb is None:
                continue
            try:
                decision = validate_decision(await arb.choose(view, directive, os_), os_)
            except (NotConfigured, ContractViolation, Unavailable) as exc:
                self.bus.publish(ExecutiveError(step=f"arbiter.{getattr(arb, 'kind', '?')}", error=repr(exc)))
                decision = None
                continue
            except Exception as exc:  # noqa: BLE001 - a broken arbiter falls back, never crashes the run
                self.bus.publish(ExecutiveError(step=f"arbiter.{getattr(arb, 'kind', '?')}", error=repr(exc)))
                decision = None
                continue
            if decision.status in (ArbiterStatus.OK, ArbiterStatus.NO_OPTION):
                return decision
        return decision

    def _supervisor_call(self, action: ForcedAction, view: WorldView) -> SkillCall | None:
        try:
            return self.skills.make_call(
                action.skill,
                dict(action.params),
                issued_by=Issuer.SUPERVISOR,
                stage_epoch=self.supervisor.stage_epoch,
                abort_conditions=(PredicateSpec(name="core.dead"),),
            )
        except (ValueError, ValidationError, KeyError) as exc:
            self.supervisor.actions.drop(action, "invalid_params", repr(exc))
            return None

    def _should_think(self, alarm: bool) -> bool:
        if self.tier is not TimingTier.PAUSE or alarm:
            return False
        mode = self.config.pause_for_decisions
        return mode == "always" or (mode == "slow_arbiters" and getattr(self.arbiter, "kind", None) not in FAST_ARBITERS)

    async def _decide(self, view: WorldView, rep: StepReport) -> tuple[SkillCall | None, Priority, ForcedAction | None]:
        forced = self._usable_actions()
        os_ = self._generate(view, forced)
        self.last_option_set = os_
        os_ = self._restrict(os_, forced, view.clock.igt_ticks)
        rep.option_set = os_
        decision = await self._choose(view, os_) if os_.offered else None
        rep.decision = decision
        offered = set(os_.offered_names())
        head: ForcedAction | None = None
        for a in forced:
            if a.advisory:
                continue  # offered to the arbiter, never forced over its choice
            if a.skill in offered:
                head = a
                break
            blockers = [g for s, g in os_.removed if s == a.skill]
            self.supervisor.actions.note_attempt(a, "gate_blocked", ",".join(blockers) or "not offered")
        chosen = decision.call if decision is not None and decision.status is ArbiterStatus.OK else None
        result = self._resolve_choice(view, rep, head, chosen, forced, offered)
        used = result[2]
        for a in forced:
            if a.advisory and (used is None or used.key != a.key):
                self.supervisor.actions.drop(a, "advisory_declined" if a.skill in offered else "advisory_not_offered")
        return result

    def _resolve_choice(
        self,
        view: WorldView,
        rep: StepReport,
        head: ForcedAction | None,
        chosen: SkillCall | None,
        forced: Sequence[ForcedAction],
        offered: set[str],
    ) -> tuple[SkillCall | None, Priority, ForcedAction | None]:
        if head is not None:
            if chosen is not None and chosen.skill == head.skill:
                return chosen, head.priority, head
            call = self._supervisor_call(head, view)
            if call is not None:
                rep.overridden = chosen is not None
                if chosen is not None:
                    self.bus.publish(ForcedOverride(forced_skill=head.skill, arbiter_choice=chosen.skill, action_id=head.action_id))
                return call, head.priority, head
        if chosen is not None:
            advisory = next((a for a in forced if a.advisory and a.skill == chosen.skill), None)
            if advisory is not None:
                return chosen, advisory.priority, advisory
            top_up = self._pre_fight_top_up(view, chosen, offered)
            if top_up is not None:
                return top_up
            return chosen, Priority.SKILL, None
        return None, Priority.SKILL, None

    def _pre_fight_top_up(self, view: WorldView, chosen: SkillCall, offered: set[str]) -> tuple[SkillCall, Priority, ForcedAction] | None:
        """INV-E, second clause: top up to the pre-fight hunger before any fight-tagged skill."""
        if EAT_SKILL not in offered or chosen.skill == EAT_SKILL or chosen.skill not in self.skills:
            return None
        if not set(self.skills.get(chosen.skill).spec.gate_tags) & COMBAT_TAGS:
            return None
        if self.supervisor.actions.held((ActionSource.INVARIANT.value, "INV-E", EAT_SKILL), view.clock.igt_ticks):
            return None
        policy = self.supervisor.policy_in_force
        hud = confident_value(view.hud, policy.min_perception_confidence)
        if hud is None or hud.hunger is None or hud.hunger >= policy.pre_fight_min_hunger:
            return None
        action = self.supervisor.actions.push(
            ForcedAction(
                source=ActionSource.INVARIANT,
                source_id="INV-E",
                skill=EAT_SKILL,
                phase=self.supervisor.phase.value,
                phase_bound=False,
                created_tick=view.clock.igt_ticks,
                reason=f"top up before {chosen.skill}: hunger {hud.hunger} < {policy.pre_fight_min_hunger}",
            )
        )
        call = self._supervisor_call(action, view)
        return None if call is None else (call, action.priority, action)

    # -- running ------------------------------------------------------------------------------------------------------
    def _context(self, call: SkillCall, lease: Lease, token: CancellationToken) -> SkillContext:
        route = self.supervisor.clock.active_route()
        extras = {
            **self.context_extras,
            "supervisor.risk_policy": self.supervisor.policy_in_force,
            "supervisor.route": None if route is None else {"route_id": route.route_id, "params": dict(route.params)},
            "supervisor.phase": self.supervisor.phase.value,
        }
        return SkillContext(
            call=call,
            body=lease.body,
            clock=self.clock,
            pause=self.pause,
            views=self.views,
            inventory=self.inventory,
            coords=self.coords,
            bus=self.bus,
            facts=self.facts,
            predicates=self.predicates,
            ruleset=self.ruleset,
            cancel=token,
            extras=extras,
        )

    async def _execute(self, call: SkillCall, priority: Priority, view: WorldView, action: ForcedAction | None, *, track: bool = True) -> tuple[Outcome, bool]:
        skill = self.skills.get(call.skill)
        lease = await self.lock.acquire(f"{call.issued_by.value}:{call.skill}", priority)
        token = CancellationToken()
        ctx = self._context(call, lease, token)
        interrupts = self._interrupts
        if track:
            self._running = _Running(call=call, token=token, lease=lease, action=action)
            self.supervisor.on_call_started(call, view)
        try:
            outcome = await run_skill_call(skill, ctx)
        finally:
            if track:
                self._running = None
            if lease.active:
                lease.release()
        interrupted = token.cancelled or self._interrupts != interrupts
        after = self.views.latest()
        credited = self.supervisor.on_outcome(call, outcome, after, spec=skill.spec, action=action, tracked=track, interrupted=interrupted)
        record = getattr(self.arbiter, "record_outcome", None)
        if callable(record) and call.issued_by is Issuer.ARBITER:
            try:
                record(outcome, after)
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(ExecutiveError(step="arbiter.record_outcome", error=repr(exc)))
        if self.on_outcome is not None:
            try:
                self.on_outcome(outcome)
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(ExecutiveError(step="on_outcome", error=repr(exc)))
        return outcome, bool(credited)

    async def _respawn(self, rep: StepReport) -> None:
        now = time.monotonic()
        if now - self._last_respawn_click < self.supervisor.config.deaths.respawn_retry_s:
            return
        if not await self._ensure_running("respawn"):
            self._note_unavailable(False)
            return
        self._last_respawn_click = now
        lease = await self.lock.acquire("supervisor:respawn", Priority.SUPERVISOR)
        try:
            res = await lease.body.click_widget(RESPAWN_WIDGET)
            ok, detail = res.ok, res.reason or ""
        except Exception as exc:  # noqa: BLE001 - an input refusal is reported, never retried blindly
            ok, detail = False, repr(exc)
        finally:
            if lease.active:
                lease.release()
        rep.respawn_clicked = True
        self.bus.publish(RespawnClicked(ok=ok, detail=detail))

    def _note_unavailable(self, available: bool) -> None:
        if available:
            self._unavailable_streak = 0
            return
        self._unavailable_streak += 1
        if self._unavailable_streak >= self.config.not_configured_after:
            self.supervisor.set_terminal(
                AttemptOutcome.NOT_CONFIGURED,
                f"{self._unavailable_streak} consecutive cycles with nothing runnable (missing skills, arbiter or dependency)",
            )

    async def _idle(self, view: WorldView, reason: str, rep: StepReport) -> None:
        rep.idle_reason = reason
        tick = view.clock.igt_ticks
        gap = int(self.config.replan_min_interval_s * TICKS_PER_SECOND)
        if self._last_idle_replan_tick is None or tick - self._last_idle_replan_tick >= gap or tick < self._last_idle_replan_tick:
            self._last_idle_replan_tick = tick
            self.supervisor.request_replan_now(f"no option to run: {reason}", "no_option")
        if self.config.idle_sleep_s > 0:
            await asyncio.sleep(self.config.idle_sleep_s)

    # -- the step ------------------------------------------------------------------------------------------------------
    async def step(self) -> StepReport:
        """One decision cycle (see the module docstring)."""
        self.steps += 1
        view = await self._next_view()
        rep = StepReport(view_seq=view.seq)
        self.supervisor.start(view)
        try:
            rep.supervisor = self.supervisor.tick(view)
        except Exception as exc:  # noqa: BLE001
            self.bus.publish(ExecutiveError(step="supervisor.tick", error=repr(exc)))
        if self.supervisor.terminal is not None:
            rep.terminal = self.supervisor.terminal
            return rep
        if not self._dead(view):
            rep.alarms = self.supervisor.watchdog.check(view)
            for hit in rep.alarms:
                await self._alarm(hit, view, inline=True)
        if self._dead(view):
            if self._alarm_paused:
                await self._ensure_running("dead")  # an alarm pause raised just before the death
            if self.supervisor.deaths.respawn_due(view):
                await self._respawn(rep)
            elif self.config.idle_sleep_s > 0:
                await asyncio.sleep(self.config.idle_sleep_s)
            rep.idle_reason = "dead"
            return rep
        if not self.skills.names():
            self._note_unavailable(False)
            await self._idle(view, "no skills registered", rep)
            rep.terminal = self.supervisor.terminal
            return rep
        alarm = self._alarm_paused
        try:
            if self._should_think(alarm):
                async with self.pause.think(PauseReason.THINK_ARBITER):
                    call, priority, action = await self._decide(view, rep)
            else:
                call, priority, action = await self._decide(view, rep)
        finally:
            if self._alarm_paused:
                self._alarm_paused = False
                try:
                    await self.pause.resume()
                except (Unavailable, RulesetViolation) as exc:
                    self.bus.publish(ExecutiveError(step="alarm_resume", error=repr(exc)))
        if call is None:
            offered = rep.option_set is not None and bool(rep.option_set.offered)
            arbiter_down = offered and (rep.decision is None or rep.decision.status in (ArbiterStatus.UNAVAILABLE, ArbiterStatus.INVALID))
            self._note_unavailable(not arbiter_down)
            await self._idle(view, "arbiter unavailable" if arbiter_down else "no option offered", rep)
            rep.terminal = self.supervisor.terminal
            return rep
        if not await self._ensure_running("execute"):
            self._note_unavailable(False)
            rep.idle_reason = "world paused (resume not confirmed)"
            rep.terminal = self.supervisor.terminal
            return rep
        rep.call = call
        rep.forced = action
        outcome, _ = await self._execute(call, priority, view, action)
        rep.outcome = outcome
        self._note_unavailable(not (outcome.status is OutcomeStatus.UNAVAILABLE))
        rep.terminal = self.supervisor.terminal
        return rep

    async def run(self, *, max_steps: int | None = None, monitor: bool = True) -> ExecutiveResult:
        """Loop until a terminal status (or ``max_steps``); the monitor watches running calls."""
        self._stopped = False
        mon = asyncio.create_task(self._monitor_loop(), name="supervisor.monitor") if monitor else None
        n = 0
        try:
            while not self._stopped and self.supervisor.terminal is None and (max_steps is None or n < max_steps):
                try:
                    await self.step()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad cycle is logged; the loop goes on
                    self.bus.publish(ExecutiveError(step="step", error=repr(exc)))
                    if self.config.idle_sleep_s > 0:
                        await asyncio.sleep(self.config.idle_sleep_s)
                n += 1
        finally:
            self._stopped = True
            for t in (mon, self._reflex_task):
                if t is not None and not t.done():
                    t.cancel()
                    try:
                        await t
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001
                        pass
        return ExecutiveResult(outcome=self.supervisor.terminal, steps=n, detail=self.supervisor.terminal_detail)

    def stop(self) -> None:
        self._stopped = True
