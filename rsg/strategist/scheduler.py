"""StrategistScheduler: the strategist's asynchronous loop (events, deadlines, a 10-30 s period).

Everything about the world arrives through callables the runner injects, so the strategist
never imports the worldmodel or the supervisor:

* ``state()`` -> :class:`StrategistState` (phase, stage epoch, next milestone; the
  supervisor's milestone clock),
* ``digest()`` -> the worldmodel digest (``WorldModel.digest``),
* ``options()`` -> the latest gated :class:`OptionSet` (or None),
* ``game_text()`` -> recent :class:`GameText` lines (quoted as data),
* ``on_directive(directive)`` -> hands a fresh, valid directive to the supervisor's
  directive gate (which validates bounds again and publishes ``DirectiveReceived``),
* ``think()`` -> an async context manager that pauses the world while the model thinks
  (pause tier; the supervisor drives ``PauseController.think``).

Triggers: ``PhaseChanged``, ``DeadlineExpired``, ``FallbackTriggered``, ``Death``,
``InvariantViolated`` and ``StallDetected`` from the bus, an explicit :meth:`request`
(operator), a startup call and the period. Event handlers only enqueue, so publishing never
blocks; triggers arriving close together (or during a call) are coalesced into one call
whose primary trigger is the most urgent.

Each call has a budget (3-5 s, ``STRATEGIST_CALL_BUDGET_S``; a larger
``pause_tier_call_budget_s`` applies only to calls that really run inside a think pause);
overrunning gives TIMEOUT. A result produced for an older stage epoch is dropped (``STALE`` +
``DirectiveDropped(stale_epoch)``); a phase change during a call cancels it outright.
Invalid answers publish ``DirectiveDropped`` with the rejection class. Every call publishes
``StrategistCalled`` and records ``Layer.STRATEGIST`` latency. When no provider is
configured, periodic calls are skipped and no pause is ever taken for a strategist that
cannot answer.

In the pause tier the think pause is entered *before* the state, digest, options and game
text are read, so the context describes the frozen world the model reasons about.

Never silent: a failure in the strategist's own machinery (an injected callable raising,
assembly, the think hook, lesson bookkeeping, the directive sink) is published as
``strategist.loop_error`` / ``strategist.delivery_failed``, recorded as an UNAVAILABLE call
with back-off, and the loop keeps running.

The rolling summary carried into later calls is built only from code-validated fields, never
from the model's rationale (self-written notes are the riskiest knowledge carrier, and a
rationale could relay quoted game text outside its quoted block).

**Decision cadence** (``models.strategist_cadence``): besides the events above and the period,
the strategist is asked at every ``AlarmRaised`` (``on_alarm``), after every skill that ended
FAILED / UNVERIFIED / UNAVAILABLE (``on_failure``; a ``PERIODIC`` call carrying a
``skill_failed`` note) and every ``every_n_decisions`` arbiter decisions since its last call (a
``PERIODIC`` call carrying a ``decisions`` note). In the pause tier the runner calls
:meth:`StrategistScheduler.process_due` before every decision cycle, so these calls happen
with the world paused *between* cycles and the next pick already follows the fresh directive.

**Call log.** Every call that reached a model publishes a
:class:`~rsg.llm.calllog.ModelCallRecord` (role ``strategist``: trigger, model, latency, tokens,
the directive summary and the model's rationale) and logs one line on ``rsg.strategist``.

**Usage limits.** With a shared :class:`~rsg.llm.limits.UsageLimitLatch`, a call that fails on
the plan's usage limit trips it; from then on no call reaches the model (no think pause is
taken) and the supervisor runs deadlines and scripted fallbacks alone for the rest of the
attempt. Nothing is retried.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import itertools
import logging
import re
import time
from collections import Counter, deque
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import Availability, HealthReport
from rsg.core.directive import Directive
from rsg.core.events import (
    AlarmRaised,
    ArbiterDecided,
    Death,
    DeadlineExpired,
    DirectiveDropped,
    Event,
    EventBus,
    FallbackTriggered,
    InvariantViolated,
    PhaseChanged,
    SkillFinished,
    StallDetected,
    StrategistCalled,
)
from rsg.core.gates import OptionSet
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.observation import GameText
from rsg.core.ruleset import TimingTier
from rsg.core.stamp import Stamp
from rsg.core.strategist import STRATEGIST_CALL_BUDGET_S, STRATEGIST_PERIOD_S, StrategistResult, StrategistStatus, StrategistTrigger
from rsg.llm.calllog import ModelCallRecord
from rsg.llm.limits import UsageLimitLatch, is_usage_limit

from .context import AssembledContext, ContextAssembler, ContextInputs, TriggerNote, note_for_event
from .events import StrategistContextAssembled, StrategistDeliveryFailed, StrategistLoopError
from .lessons import RunLessonRecorder
from .parse import ParseContext
from .strategist import ConsultOutcome

log = logging.getLogger("rsg.strategist")

FAILURE_STATUSES = frozenset({"failed", "unverified", "unavailable"})
"""SkillFinished statuses that ask the strategist to think (``on_failure``)."""

TRIGGER_PRIORITY: dict[StrategistTrigger, int] = {
    StrategistTrigger.DEATH: 100,
    StrategistTrigger.INVARIANT_VIOLATED: 90,
    StrategistTrigger.ALARM: 85,
    StrategistTrigger.DEADLINE_EXPIRED: 80,
    StrategistTrigger.FALLBACK_TRIGGERED: 70,
    StrategistTrigger.PHASE_CHANGED: 60,
    StrategistTrigger.STALL: 50,
    StrategistTrigger.OPERATOR: 40,
    StrategistTrigger.STARTUP: 20,
    StrategistTrigger.PERIODIC: 10,
}
"""Which pending trigger becomes the call's primary trigger."""

EVENT_TRIGGERS: dict[type[Event], StrategistTrigger] = {
    PhaseChanged: StrategistTrigger.PHASE_CHANGED,
    DeadlineExpired: StrategistTrigger.DEADLINE_EXPIRED,
    FallbackTriggered: StrategistTrigger.FALLBACK_TRIGGERED,
    Death: StrategistTrigger.DEATH,
    InvariantViolated: StrategistTrigger.INVARIANT_VIOLATED,
    StallDetected: StrategistTrigger.STALL,
}


PAUSE_TIER_MAX_CALL_BUDGET_S = 120.0
"""Largest call budget allowed while the world is actually paused (see the core change request
in docs/modules/strategist.md). Outside a real think pause the core 3-5 s contract holds."""

SUMMARY_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
"""Objective targets that are validated ids (milestone, route, skill) may appear in the summary."""
SUMMARY_ID_KINDS = frozenset({"milestone", "route", "skill"})


class StrategistState(BaseModel):
    """What the supervisor's milestone clock tells the strategist each call."""

    model_config = ConfigDict(frozen=True)

    phase: str | None
    stage_epoch: int = Field(ge=0)
    next_milestone: str
    view_seq: int | None = None
    dimension: str | None = None
    skill: str | None = None  # skill currently running, for lesson scope
    run_index: int | None = None
    deadlines: dict[str, float] = Field(default_factory=dict)  # thresholds in force (after accepted adjustments)
    deadline_remaining: dict[str, float] = Field(default_factory=dict)  # remaining before each fallback, in its unit


class SchedulerConfig(BaseModel):
    """Scheduler knobs. ``call_budget_s`` is the core contract (3-5 s, ``STRATEGIST_CALL_BUDGET_S``).
    ``pause_tier_call_budget_s`` may be larger, but is used only for calls that actually run
    inside a think pause (pause tier, a think hook, ``think_in_pause_tier``); every other call
    keeps the 3-5 s budget, so reflexes never cover a longer gap alone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    period_s: float = Field(20.0, ge=STRATEGIST_PERIOD_S[0], le=STRATEGIST_PERIOD_S[1])
    call_budget_s: float = Field(STRATEGIST_CALL_BUDGET_S[1], ge=STRATEGIST_CALL_BUDGET_S[0], le=STRATEGIST_CALL_BUDGET_S[1])
    pause_tier_call_budget_s: float | None = Field(None, ge=STRATEGIST_CALL_BUDGET_S[0], le=PAUSE_TIER_MAX_CALL_BUDGET_S)
    debounce_s: float = Field(0.25, ge=0.0, le=2.0)
    startup_call: bool = True
    think_in_pause_tier: bool = True
    cancel_stale_inflight: bool = True
    unavailable_backoff_max_s: float = Field(120.0, ge=10.0)
    max_summary_lines: int = Field(8, ge=0, le=32)
    max_pending_notes: int = Field(16, ge=1)
    time_scale: float = Field(1.0, gt=0.0, le=1.0)  # tests only: scales every wall-clock duration
    every_n_decisions: int = Field(5, ge=0)  # arbiter decisions between strategist calls (0: off)
    on_alarm: bool = True  # AlarmRaised asks for a call
    alarm_cooldown_s: float = Field(0.0, ge=0.0)  # the same alarm id within this window (wall) asks for no new call (one think per episode)
    periodic_in_pause_tier: bool = True  # the period timer in the pause tier (the realtime tier always has it)
    on_failure: bool = True  # a skill ending FAILED / UNVERIFIED / UNAVAILABLE asks for a call

    @classmethod
    def from_settings(cls, settings: Any, **overrides: Any) -> "SchedulerConfig":
        """``models.strategist_cadence`` (pause-tier budget, period, decision / alarm / failure cadence)."""
        c = settings.models.strategist_cadence
        base: dict[str, Any] = {
            "period_s": c.period_s,
            "pause_tier_call_budget_s": min(PAUSE_TIER_MAX_CALL_BUDGET_S, max(STRATEGIST_CALL_BUDGET_S[0], c.pause_budget_s)),
            "every_n_decisions": c.every_n_decisions,
            "on_alarm": c.on_alarm,
            "on_failure": c.on_failure,
            "alarm_cooldown_s": c.alarm_cooldown_s,
            "periodic_in_pause_tier": c.periodic_in_pause_tier,
        }
        base.update(overrides)
        return cls(**base)

    def budget_s(self, *, paused: bool) -> float:
        """The call budget in seconds (before ``time_scale``) for a call that is / is not inside a think pause."""
        if paused and self.pause_tier_call_budget_s is not None:
            return self.pause_tier_call_budget_s
        return self.call_budget_s


class _Consulting(Protocol):
    async def consult_detailed(self, request: Any, parse_context: ParseContext | None = None, *, digest: Any = None) -> ConsultOutcome: ...

    def availability(self) -> HealthReport: ...


@dataclass(frozen=True)
class CallRecord:
    """One scheduled call, for diagnostics and tests (``stage_epoch`` is -1 when the state could not be read)."""

    index: int
    trigger: StrategistTrigger
    also: tuple[StrategistTrigger, ...]
    stage_epoch: int
    status: StrategistStatus
    directive: Directive | None
    delivered: bool
    latency_s: float
    error: str | None
    token_estimate: int
    trimmed: tuple[str, ...]


ThinkHook = Callable[[], AbstractAsyncContextManager[Any]]
DirectiveSink = Callable[[Directive], Any]


class _StepError(Exception):
    """A failure inside one call, tagged with the step it happened in."""

    def __init__(self, step: str, exc: BaseException) -> None:
        self.step = step
        self.exc = exc
        super().__init__(f"{step}: {type(exc).__name__}: {exc}")


class StrategistScheduler:
    """Event-, deadline- and period-triggered strategist calls that never block the agent."""

    def __init__(
        self,
        strategist: _Consulting,
        assembler: ContextAssembler,
        *,
        state: Callable[[], StrategistState],
        digest: Callable[[], Mapping[str, Any] | str | None],
        on_directive: DirectiveSink,
        options: Callable[[], OptionSet | None] | None = None,
        game_text: Callable[[], Sequence[GameText]] | None = None,
        think: ThinkHook | None = None,
        tier: TimingTier = TimingTier.PAUSE,
        bus: EventBus | None = None,
        config: SchedulerConfig | None = None,
        monitor: LatencyMonitor | None = None,
        lessons: RunLessonRecorder | None = None,
        stamp: Callable[[], Stamp] | None = None,
        clock: Callable[[], float] = time.monotonic,
        run_id: str | None = None,
        limit_latch: UsageLimitLatch | None = None,
    ) -> None:
        self.strategist = strategist
        self.limit_latch = limit_latch
        self.decisions_since_call = 0
        self._alarm_seen: dict[str, float] = {}
        self.assembler = assembler
        self._state = state
        self._digest = digest
        self._options = options or (lambda: None)
        self._game_text = game_text or (lambda: ())
        self._on_directive = on_directive
        self._think = think
        self.tier = tier
        self.bus = bus
        self.config = config or SchedulerConfig()
        self.monitor = monitor
        self.lessons = lessons
        self._stamp = stamp
        self._now = clock
        self.run_id = run_id or (bus.run_id if bus is not None else "unassigned")

        self._pending: dict[StrategistTrigger, int] = {}
        self._notes: list[TriggerNote] = []
        self._ref_map: dict[str, str] = {}
        self.summary: deque[str] = deque(maxlen=max(1, self.config.max_summary_lines))
        self.history: deque[CallRecord] = deque(maxlen=64)
        self.loop_errors = 0  # failures of the strategist's own machinery (each recorded as an UNAVAILABLE call)
        self.delivery_failures = 0  # valid directives the sink raised on
        self._counter = itertools.count(1)
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._inflight: asyncio.Task[ConsultOutcome] | None = None
        self._inflight_epoch: int | None = None
        self._cancelled_stale = False
        self._unavailable_streak = 0
        self._call_lock = asyncio.Lock()
        self._deliveries: set[asyncio.Future[Any]] = set()

    # -- wiring ------------------------------------------------------------------------------------------
    def attach(self, bus: EventBus | None = None) -> None:
        """Subscribe to the trigger events on ``bus`` (default: the scheduler's bus)."""
        b = bus or self.bus
        if b is None:
            raise ValueError("no event bus to attach to")
        self.bus = self.bus or b
        b.subscribe(self.on_event)

    def on_event(self, event: Event) -> None:
        """Bus handler: enqueue a trigger (never blocks; never awaits)."""
        if isinstance(event, (ArbiterDecided, AlarmRaised, SkillFinished)):
            self._on_cadence_event(event)
            return
        trig = next((t for cls, t in EVENT_TRIGGERS.items() if isinstance(event, cls)), None)
        if trig is None:
            return
        note = note_for_event(event)
        if note is not None:
            if note.ref is not None and event.seq is not None:
                self._ref_map[note.ref] = f"event:{self.run_id}:{event.seq}"
            self._add_note(note)
        if (
            isinstance(event, PhaseChanged)
            and self.config.cancel_stale_inflight
            and self._inflight is not None
            and not self._inflight.done()
            and self._inflight_epoch is not None
            and event.stage_epoch != self._inflight_epoch
        ):
            self._cancelled_stale = True
            self._inflight.cancel(StrategistStatus.STALE.value)
        self.request(trig)

    def _on_cadence_event(self, event: Event) -> None:
        """Decision count, alarms and failed skills (``models.strategist_cadence``)."""
        cfg = self.config
        if isinstance(event, ArbiterDecided):
            if event.status != "ok" or not cfg.every_n_decisions:
                return
            self.decisions_since_call += 1
            if self.decisions_since_call >= cfg.every_n_decisions and StrategistTrigger.PERIODIC not in self._pending:
                self.request(
                    StrategistTrigger.PERIODIC,
                    TriggerNote(kind="decisions", text=f"{self.decisions_since_call} skill decisions since the last strategist call; review the plan"),
                )
        elif isinstance(event, AlarmRaised):
            if cfg.on_alarm and self._alarm_fresh(str(event.alarm_id)):
                detail = f": {event.detail}" if event.detail else ""
                self.request(StrategistTrigger.ALARM, TriggerNote(kind="alarm", text=f"alarm {event.alarm_id} raised (action {event.action}){detail}"[:300]))
        elif isinstance(event, SkillFinished):
            if cfg.on_failure and str(event.status) in FAILURE_STATUSES:
                self.request(
                    StrategistTrigger.PERIODIC,
                    TriggerNote(kind="skill_failed", text=f"skill {event.skill} ended {event.status}: {event.reason}"[:300]),
                )

    def _alarm_fresh(self, alarm_id: str) -> bool:
        """One think per alarm episode: the same alarm id raised again within ``alarm_cooldown_s``
        (live S1 2026-10-06: four alarm thinks of 15-24 s in two minutes for one low-air episode)."""
        now = self._now()
        last = self._alarm_seen.get(alarm_id)
        self._alarm_seen[alarm_id] = now
        if last is not None and now - last < self.config.alarm_cooldown_s * self.config.time_scale:
            self._alarm_seen[alarm_id] = last  # measured from the episode start: an alarm still firing asks again once per cooldown
            return False
        return True

    def _timer_on(self) -> bool:
        return self.tier is not TimingTier.PAUSE or self.config.periodic_in_pause_tier

    def due(self) -> bool:
        """A call is pending (the runner processes it between decision cycles)."""
        return bool(self._pending)

    async def process_due(self) -> CallRecord | None:
        """Pause-tier hook run before every decision cycle: make the pending call now (world paused
        by the think hook), so the next decision follows its directive. None when nothing is pending."""
        if not self._pending or self._stop.is_set():
            return None
        return await self.process_pending()

    def _limited(self) -> bool:
        return self.limit_latch is not None and self.limit_latch.tripped

    def request(self, trigger: StrategistTrigger, note: TriggerNote | None = None) -> None:
        """Ask for a call (coalesced with anything already pending)."""
        self._pending[trigger] = self._pending.get(trigger, 0) + 1
        if note is not None:
            self._add_note(note)
        self._wake.set()

    def _add_note(self, note: TriggerNote) -> None:
        self._notes.append(note)
        if len(self._notes) > self.config.max_pending_notes:
            del self._notes[: len(self._notes) - self.config.max_pending_notes]

    @property
    def pending(self) -> tuple[StrategistTrigger, ...]:
        return tuple(sorted(self._pending, key=lambda t: -TRIGGER_PRIORITY[t]))

    @property
    def in_flight(self) -> bool:
        return self._inflight is not None and not self._inflight.done()

    def _configured(self) -> bool:
        if self._limited():
            return False  # plan usage limit hit earlier in the attempt: no pause for a strategist that cannot answer
        try:
            return self.strategist.availability().availability is not Availability.NOT_CONFIGURED
        except Exception:  # an availability probe that fails is not a reason to stop the loop
            return False

    def _uses_pause(self, configured: bool) -> bool:
        return configured and self._think is not None and self.config.think_in_pause_tier and self.tier is TimingTier.PAUSE

    # -- loop --------------------------------------------------------------------------------------------
    def start(self) -> "asyncio.Task[None]":
        if self._task is None or self._task.done():
            self._stop.clear()
            if self.config.startup_call:
                # pending at once: in the pause tier the runner's before-cycle hook makes the startup
                # call before the FIRST decision (the loop task may not have run yet)
                self.request(StrategistTrigger.STARTUP)
                self._startup_requested = True
            self._task = asyncio.get_running_loop().create_task(self.run(), name="rsg.strategist.scheduler")
        return self._task

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._inflight is not None and not self._inflight.done():
            self._inflight.cancel("stopped")
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def _period(self) -> float:
        base = self.config.period_s
        if self._unavailable_streak:
            base = min(self.config.unavailable_backoff_max_s, base * (2 ** min(self._unavailable_streak, 6)))
        return base * self.config.time_scale

    async def run(self) -> None:
        """Run until :meth:`stop`: wait for a trigger or the period, then make one call.

        A failure inside one iteration is published (``strategist.loop_error``), counted as an
        UNAVAILABLE call with back-off, and the loop continues: one bad call never silences the
        strategist for the rest of the run.
        """
        if self.config.startup_call and not getattr(self, "_startup_requested", False):
            self.request(StrategistTrigger.STARTUP)
        self._startup_requested = False
        next_periodic = self._now() + self._period()
        while not self._stop.is_set():
            timeout = max(0.0, next_periodic - self._now())
            woke = self._wake.is_set()
            if not woke:
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout)
                    woke = True
                except TimeoutError:
                    woke = False
            self._wake.clear()
            if self._stop.is_set():
                break
            if not woke and not self._pending and self._timer_on() and self._configured():
                self._pending[StrategistTrigger.PERIODIC] = 1
            if self._pending and self.config.debounce_s:
                await asyncio.sleep(self.config.debounce_s * self.config.time_scale)
                if self._stop.is_set():
                    break
            try:
                rec = await self.process_pending()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # last line of defence; _call already turns step failures into records
                self._loop_error("loop", exc)
                self._unavailable_streak += 1
                rec = None
                woke = False  # reschedule the period (with back-off) instead of spinning
            if rec is not None or not woke:
                next_periodic = self._now() + self._period()

    async def process_pending(self) -> CallRecord | None:
        """Make one call for everything pending (None when nothing is pending)."""
        if not self._pending:
            return None
        ordered = sorted(self._pending, key=lambda t: -TRIGGER_PRIORITY[t])
        notes = tuple(self._notes)
        self._pending.clear()
        self._notes.clear()
        return await self._call(ordered[0], tuple(ordered[1:]), notes)

    async def call_now(self, trigger: StrategistTrigger = StrategistTrigger.OPERATOR, note: TriggerNote | None = None) -> CallRecord:
        """Enqueue ``trigger`` and make the call immediately (operator, tests)."""
        self.request(trigger, note)
        rec = await self.process_pending()
        assert rec is not None
        return rec

    # -- one call ----------------------------------------------------------------------------------------
    async def _call(self, primary: StrategistTrigger, also: tuple[StrategistTrigger, ...], notes: tuple[TriggerNote, ...]) -> CallRecord:
        """One call. In the pause tier the world is paused *before* state, digest, options and
        game text are read, so the model reasons about exactly the frozen world."""
        async with self._call_lock:
            index = next(self._counter)
            self.decisions_since_call = 0
            t0 = time.perf_counter()
            configured = self._configured()
            use_pause = self._uses_pause(configured)
            prepared: tuple[StrategistState, AssembledContext] | None = None
            outcome: ConsultOutcome | None = None
            step = "think"
            try:
                try:
                    cm: AbstractAsyncContextManager[Any] = self._think() if use_pause else nullcontext()  # type: ignore[misc]
                except Exception as exc:
                    raise _StepError("think", exc) from exc
                async with _StepGuard("think", cm):
                    step = "state"
                    st, digest, assembled, parse_ctx = self._prepare(primary, also, notes)
                    prepared = (st, assembled)
                    step = "consult"
                    outcome = await self._consult(assembled, parse_ctx, digest if isinstance(digest, Mapping) else None, st.stage_epoch, use_pause)
                    step = "think"  # leaving the pause
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = exc if isinstance(exc, _StepError) else _StepError(step, exc)
                if outcome is not None and prepared is not None:
                    # the answer arrived; only leaving the pause failed: still conclude, but report it
                    self._loop_error(err.step, err.exc, trigger=primary, index=index)
                    return self._conclude(index, primary, also, prepared[0], prepared[1], outcome, notes)
                return self._failed(index, primary, also, prepared, err, time.perf_counter() - t0)
            assert prepared is not None and outcome is not None
            return self._conclude(index, primary, also, prepared[0], prepared[1], outcome, notes)

    def _prepare(
        self, primary: StrategistTrigger, also: tuple[StrategistTrigger, ...], notes: tuple[TriggerNote, ...]
    ) -> tuple[StrategistState, Any, AssembledContext, ParseContext]:
        try:
            st = self._state()
            digest = self._digest()
            options = self._options()
            game_text = tuple(self._game_text())
        except Exception as exc:
            raise _StepError("state", exc) from exc
        try:
            view_seq = st.view_seq
            if view_seq is None and isinstance(digest, Mapping) and isinstance(digest.get("seq"), int):
                view_seq = int(digest["seq"])
            inputs = ContextInputs(
                trigger=primary,
                also_triggered=also,
                stage_epoch=st.stage_epoch,
                view_seq=max(0, view_seq or 0),
                phase=st.phase,
                next_milestone=st.next_milestone,
                digest=digest,
                options=options,
                notes=notes,
                game_text=game_text,
                summary=tuple(self.summary),
                dimension=st.dimension,
                skill=st.skill,
                run_index=st.run_index,
                deadlines=dict(st.deadlines),
                deadline_remaining=dict(st.deadline_remaining),
            )
            assembled = self.assembler.assemble(inputs)
            parse_ctx = assembled.parse_context
            if self._stamp is not None:
                parse_ctx = dataclasses.replace(parse_ctx, issued_at=self._stamp())
        except Exception as exc:
            raise _StepError("assemble", exc) from exc
        self._publish_context(assembled, primary)
        return st, digest, assembled, parse_ctx

    async def _consult(
        self, assembled: AssembledContext, parse_ctx: ParseContext, digest: Mapping[str, Any] | None, epoch: int, paused: bool
    ) -> ConsultOutcome:
        """Run the model call under the budget. Overrun cancels it with reason ``timeout`` and a
        stage change with ``stale``, so the strategist meters the billed rounds under that reason."""
        t0 = time.perf_counter()
        if self._limited():
            assert self.limit_latch is not None
            self.limit_latch.note_skip("strategist")
            return ConsultOutcome(
                result=StrategistResult(status=StrategistStatus.UNAVAILABLE, latency_s=0.0, error=f"plan usage limit reached earlier in the attempt ({self.limit_latch.role}); no model call")
            )
        budget = self.config.budget_s(paused=paused)
        self._cancelled_stale = False
        task = asyncio.get_running_loop().create_task(self.strategist.consult_detailed(assembled.request, parse_ctx, digest=digest))
        self._inflight, self._inflight_epoch = task, epoch
        try:
            done, _ = await asyncio.wait({task}, timeout=budget * self.config.time_scale)
            if task not in done:
                task.cancel(StrategistStatus.TIMEOUT.value)
                await asyncio.wait({task})  # let it unwind (and meter what it was billed); never raises its error
                if not task.cancelled():
                    task.exception()  # mark retrieved; an answer that raced the budget is discarded anyway
                return ConsultOutcome(
                    result=StrategistResult(
                        status=StrategistStatus.TIMEOUT,
                        latency_s=time.perf_counter() - t0,
                        error=f"no answer within the {budget:g} s call budget",
                    )
                )
            return task.result()
        except asyncio.CancelledError:
            if not task.done():
                task.cancel("stopped")
            if self._cancelled_stale and not self._stop.is_set():
                return ConsultOutcome(
                    result=StrategistResult(status=StrategistStatus.STALE, latency_s=time.perf_counter() - t0, error="stage changed while thinking; call cancelled")
                )
            raise
        finally:
            self._inflight, self._inflight_epoch = None, None

    def _conclude(
        self,
        index: int,
        primary: StrategistTrigger,
        also: tuple[StrategistTrigger, ...],
        st: StrategistState,
        assembled: AssembledContext,
        outcome: ConsultOutcome,
        notes: tuple[TriggerNote, ...] = (),
    ) -> CallRecord:
        result = outcome.result
        directive = result.directive
        deliverable = False
        status = result.status
        if status is StrategistStatus.OK and directive is not None:
            try:
                current = self._state().stage_epoch
            except Exception as exc:  # the state callable failed after the answer: judge staleness on the call's own state
                self._loop_error("state", exc, trigger=primary, index=index)
                current = st.stage_epoch
            if directive.is_stale(current):
                status = StrategistStatus.STALE
                result = result.model_copy(update={"status": status, "error": f"directive for epoch {directive.based_on_stage_epoch}, now {current}"})
                self._publish(DirectiveDropped(directive_id=directive.directive_id, reason="stale_epoch"))
            else:
                deliverable = True
        elif status is StrategistStatus.INVALID:
            reason = "invalid"
            if outcome.parse is not None and outcome.parse.rejection is not None:
                reason = outcome.parse.rejection.reason.dropped_reason
            self._publish(DirectiveDropped(directive_id=f"unparsed-{self.run_id}-{index}", reason=reason))

        self._unavailable_streak = self._unavailable_streak + 1 if status is StrategistStatus.UNAVAILABLE else 0
        skipped_for_limit = self._limited() and result.model_id is None and result.tokens_in is None
        if (
            self.limit_latch is not None
            and status in (StrategistStatus.UNAVAILABLE, StrategistStatus.TIMEOUT)
            and result.error
            and not skipped_for_limit
            and is_usage_limit(result.error)
        ):
            self.limit_latch.trip("strategist", result.error, provider=getattr(getattr(self.strategist, "client", None), "provider", None), model=result.model_id)
        if outcome.lesson_notes and self.lessons is not None:
            try:
                self.lessons.record_notes(outcome.lesson_notes, self._ref_map)
            except Exception as exc:  # bookkeeping never costs the directive
                self._loop_error("lessons", exc, trigger=primary, index=index)
        self._publish(
            StrategistCalled(
                trigger=primary.value,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                latency_s=result.latency_s,
                status=status.value,
            )
        )
        if self.monitor is not None and result.latency_s is not None:
            self.monitor.record(Layer.STRATEGIST, result.latency_s * 1000.0)
        error = result.error
        delivered = False
        if deliverable and directive is not None:
            delivered, delivery_error = self._deliver(index, directive)
            if delivery_error is not None:
                error = delivery_error
        self._summarise(primary, status, directive if deliverable else None, notes)
        if not skipped_for_limit:
            self._log_call(primary, also, notes, status, result, directive, delivered, error)
        rec = CallRecord(
            index=index,
            trigger=primary,
            also=also,
            stage_epoch=st.stage_epoch,
            status=status,
            directive=directive if deliverable else None,
            delivered=delivered,
            latency_s=float(result.latency_s or 0.0),
            error=error,
            token_estimate=assembled.token_estimate,
            trimmed=assembled.trimmed,
        )
        self.history.append(rec)
        return rec

    def _failed(
        self,
        index: int,
        primary: StrategistTrigger,
        also: tuple[StrategistTrigger, ...],
        prepared: tuple[StrategistState, AssembledContext] | None,
        err: _StepError,
        latency_s: float,
    ) -> CallRecord:
        """A call that failed inside the strategist's own machinery: UNAVAILABLE, published, backed off."""
        self._loop_error(err.step, err.exc, trigger=primary, index=index)
        self._unavailable_streak += 1
        self._publish(StrategistCalled(trigger=primary.value, tokens_in=None, tokens_out=None, latency_s=latency_s, status=StrategistStatus.UNAVAILABLE.value))
        if self.config.max_summary_lines:
            self.summary.append(f"call {primary.value}: unavailable (internal {err.step} failure)")
        st, assembled = prepared if prepared is not None else (None, None)
        rec = CallRecord(
            index=index,
            trigger=primary,
            also=also,
            stage_epoch=st.stage_epoch if st is not None else -1,
            status=StrategistStatus.UNAVAILABLE,
            directive=None,
            delivered=False,
            latency_s=latency_s,
            error=f"{err.step} failed: {type(err.exc).__name__}: {err.exc}"[:500],
            token_estimate=assembled.token_estimate if assembled is not None else 0,
            trimmed=assembled.trimmed if assembled is not None else (),
        )
        self.history.append(rec)
        return rec

    def _deliver(self, index: int, directive: Directive) -> tuple[bool, str | None]:
        """Hand the directive to the sink. A sync sink that raises -> (False, error). An async sink
        is scheduled; if it later raises, the call's history record is corrected and published."""
        try:
            res = self._on_directive(directive)
        except Exception as exc:
            return False, self._delivery_failed(index, directive, exc, update_history=False)
        if inspect.isawaitable(res):
            fut = asyncio.ensure_future(res)
            self._deliveries.add(fut)

            def done(f: "asyncio.Future[Any]") -> None:
                self._deliveries.discard(f)
                if f.cancelled():
                    return
                exc = f.exception()
                if exc is not None:
                    self._delivery_failed(index, directive, exc, update_history=True)

            fut.add_done_callback(done)
        return True, None

    def _delivery_failed(self, index: int, directive: Directive, exc: BaseException, *, update_history: bool) -> str:
        self.delivery_failures += 1
        error = f"directive sink failed: {type(exc).__name__}: {exc}"[:500]
        self._publish(StrategistDeliveryFailed(directive_id=directive.directive_id, call_index=index, error=error))
        if update_history:
            for i, rec in enumerate(self.history):
                if rec.index == index:
                    self.history[i] = dataclasses.replace(rec, delivered=False, error=error)
                    break
        return error

    def _summarise(self, trigger: StrategistTrigger, status: StrategistStatus, directive: Directive | None, notes: Sequence[TriggerNote]) -> None:
        """Code-written lines carried into later calls (events seen, then the call's outcome).

        Never model prose: the rationale is kept only in the call history and the event log.
        A directive is summarised from validated fields only (stage, objective kinds, targets
        that are validated ids, offered skills, risk numbers, deadline numbers), so nothing the
        model echoed from quoted game text can come back outside the quoted data block.
        """
        if not self.config.max_summary_lines:
            return
        for n in notes:
            self.summary.append(f"event {n.kind}: {n.text}"[:200])
        line = f"call {trigger.value}: {status.value}"
        if directive is not None:
            kinds = Counter(o.kind for o in directive.objectives)
            line += f"; stage {directive.stage}; {len(directive.objectives)} objectives"
            if kinds:
                line += " (" + ", ".join(f"{k} x{n}" for k, n in sorted(kinds.items())) + ")"
            ids = [o.target for o in directive.objectives[:3] if o.kind in SUMMARY_ID_KINDS and len(o.target) <= 64 and SUMMARY_ID_RE.match(o.target)]
            if ids:
                line += "; targets " + ", ".join(ids)
            if directive.preferred_skills:
                line += "; preferred " + ", ".join(directive.preferred_skills[:3])
            if directive.risk_policy is not None:
                changed = {k: v for k, v in directive.risk_policy.model_dump().items() if v is not None}
                if changed:
                    line += "; risk " + ", ".join(f"{k}={v:g}" for k, v in sorted(changed.items()))
            if directive.deadline_adjustments:
                line += "; deadlines " + ", ".join(f"{a.deadline_id}={a.threshold:g}" for a in directive.deadline_adjustments)
        self.summary.append(line[:240])

    def _log_call(
        self,
        primary: StrategistTrigger,
        also: tuple[StrategistTrigger, ...],
        notes: Sequence[TriggerNote],
        status: StrategistStatus,
        result: StrategistResult,
        directive: Directive | None,
        delivered: bool,
        error: str | None,
    ) -> None:
        """One log line and one ModelCallRecord per call that reached (or tried to reach) a model."""
        if result.model_id is None and result.tokens_in is None and status is StrategistStatus.UNAVAILABLE and not self._configured():
            return  # no provider: nothing was called
        if directive is not None:
            kinds = ", ".join(f"{o.kind} {o.target}" for o in directive.objectives[:4])
            decision = f"directive stage {directive.stage}" + (f"; objectives {kinds}" if kinds else "")
            if directive.preferred_skills:
                decision += "; prefer " + ", ".join(directive.preferred_skills[:4])
            decision += "" if delivered else " (not delivered)"
        else:
            decision = f"no directive ({status.value})"
        rationale = directive.rationale if directive is not None else None
        trig = primary.value + (f" (+{','.join(t.value for t in also)})" if also else "")
        why = "; ".join(f"{n.kind}: {n.text}" for n in list(notes)[:3])
        provider = getattr(getattr(self.strategist, "client", None), "provider", None)
        model = result.model_id
        if model is None:
            try:
                model = getattr(self.strategist, "model_id", None)
            except Exception:  # noqa: BLE001
                model = None
            model = None if model in (None, "none") else str(model)
        log.info(
            "strategist call trigger=%s status=%s model=%s latency=%.1fs in=%s out=%s cached=%s decision=%s error=%s",
            trig,
            status.value,
            model,
            float(result.latency_s or 0.0),
            result.tokens_in,
            result.tokens_out,
            result.cached_tokens,
            decision,
            error,
        )
        self._publish(
            ModelCallRecord(
                role="strategist",
                provider=provider,
                model=model,
                trigger=trig + (f" [{why}]" if why else ""),
                outcome=status.value,
                decision=decision[:400],
                rationale=(rationale or None) and rationale[:800],
                latency_ms=round(float(result.latency_s or 0.0) * 1000.0, 1),
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cache_read_tokens=result.cached_tokens,
                detail=(error or "")[:300],
            )
        )

    def _publish_context(self, assembled: AssembledContext, trigger: StrategistTrigger) -> None:
        r = assembled.retrieval
        self._publish(
            StrategistContextAssembled(
                trigger=trigger.value,
                stage_epoch=assembled.request.stage_epoch,
                view_seq=assembled.request.view_seq,
                token_estimate=assembled.token_estimate,
                section_tokens=assembled.section_tokens,
                lesson_ids=list(r.lesson_ids) if r is not None else [],
                fact_ids=list(r.fact_ids) if r is not None else [],
                trimmed=list(assembled.trimmed),
            )
        )

    def _loop_error(self, step: str, exc: BaseException, *, trigger: StrategistTrigger | None = None, index: int | None = None) -> None:
        self.loop_errors += 1
        try:
            self._publish(
                StrategistLoopError(
                    step=step,
                    error=f"{type(exc).__name__}: {exc}"[:500],
                    trigger=trigger.value if trigger is not None else None,
                    call_index=index,
                )
            )
        except Exception:  # publishing the error must not raise a second one
            pass

    def _publish(self, event: Event) -> None:
        if self.bus is not None:
            self.bus.publish(event)


class _StepGuard:
    """Async context wrapper that tags failures on entering/leaving ``cm`` with ``step``."""

    def __init__(self, step: str, cm: AbstractAsyncContextManager[Any]) -> None:
        self.step = step
        self.cm = cm

    async def __aenter__(self) -> Any:
        try:
            return await self.cm.__aenter__()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise _StepError(self.step, exc) from exc

    async def __aexit__(self, et: Any, ev: Any, tb: Any) -> bool:
        try:
            return bool(await self.cm.__aexit__(et, ev, tb))
        except asyncio.CancelledError:
            raise
        except _StepError:
            raise
        except Exception as exc:
            if ev is not None and exc is ev:
                raise
            raise _StepError(self.step, exc) from exc


__all__ = [
    "EVENT_TRIGGERS",
    "PAUSE_TIER_MAX_CALL_BUDGET_S",
    "TRIGGER_PRIORITY",
    "CallRecord",
    "DirectiveSink",
    "SchedulerConfig",
    "StrategistScheduler",
    "StrategistState",
    "ThinkHook",
]
