"""Typed run events and the event bus.

Every layer publishes to one :class:`EventBus` per run; sinks persist events as JSONL
(the run's event log, cross-checked post-run by verify-run). Event payloads use plain
types only, so this module depends on nothing but the stamp.

Required logging (from the reports): every offered option set (OptionSetOffered), every
arbiter decision, every directive accepted or dropped, every pause with its reason and
duration, every deadline expiry / fallback / forced re-plan, every invariant violation,
every death with phase and cause, every NotConfigured encountered.
"""

import asyncio
import inspect
import itertools
import json
import logging
from pathlib import Path
from typing import Any, Callable, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict

from .stamp import Stamp

log = logging.getLogger(__name__)

EVENT_TYPES: dict[str, type["Event"]] = {}


class Event(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ClassVar[str] = "event"
    stamp: Stamp | None = None
    seq: int | None = None
    run_id: str | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        k = cls.__dict__.get("kind")
        if isinstance(k, str) and k != "event":
            if k in EVENT_TYPES and EVENT_TYPES[k] is not cls:
                raise TypeError(f"duplicate event kind {k!r}")
            EVENT_TYPES[k] = cls

    def to_record(self) -> dict[str, Any]:
        d = self.model_dump(mode="json")
        d["kind"] = self.kind
        return d


def event_from_record(record: dict[str, Any]) -> Event:
    rec = dict(record)
    kind = rec.pop("kind")
    return EVENT_TYPES[kind].model_validate(rec)


# --- run lifecycle ------------------------------------------------------------------------------------


class RunStarted(Event):
    kind: ClassVar[str] = "run_started"
    ruleset_hash: str
    mode: str
    body_kind: str


class RunEnded(Event):
    kind: ClassVar[str] = "run_ended"
    outcome: str
    terminal_phase: str | None = None
    detail: str = ""


class NotConfiguredEncountered(Event):
    kind: ClassVar[str] = "not_configured"
    component: str
    what_to_set: str


class RulesetViolationAttempt(Event):
    kind: ClassVar[str] = "ruleset_violation_attempt"
    detail: str


class OperatorKill(Event):
    kind: ClassVar[str] = "operator_kill"
    reason: str


# --- phases, milestones, deadlines ---------------------------------------------------------------------


class PhaseChanged(Event):
    kind: ClassVar[str] = "phase_changed"
    old: str | None
    new: str
    stage_epoch: int
    reason: str = ""


class MilestoneReached(Event):
    kind: ClassVar[str] = "milestone_reached"
    milestone_id: str
    phase: str
    evidence_count: int


class DeadlineExpired(Event):
    kind: ClassVar[str] = "deadline_expired"
    deadline_id: str
    phase: str
    threshold: float | None
    fallback_id: str


class FallbackTriggered(Event):
    kind: ClassVar[str] = "fallback_triggered"
    fallback_id: str
    deadline_id: str | None = None
    reason: str = ""


class ReplanForced(Event):
    kind: ClassVar[str] = "replan_forced"
    reason: str
    count: int


class StallDetected(Event):
    kind: ClassVar[str] = "stall_detected"
    phase: str
    seconds_without_progress: float
    level: int  # 1 = re-plan, 2 = scripted fallback, 3 = abort / route change


class LoopDetected(Event):
    kind: ClassVar[str] = "loop_detected"
    skill: str
    failures: int
    detail: str = ""


class InvariantViolated(Event):
    kind: ClassVar[str] = "invariant_violated"
    invariant_id: str
    detail: str
    severity: str = "error"


# --- alarms and pauses --------------------------------------------------------------------------------------


class AlarmRaised(Event):
    kind: ClassVar[str] = "alarm_raised"
    alarm_id: str
    action: str  # "pause" | reflex skill name
    detail: str = ""


class PauseStarted(Event):
    kind: ClassVar[str] = "pause_started"
    reason: str
    variant: str


class PauseEnded(Event):
    kind: ClassVar[str] = "pause_ended"
    reason: str
    duration_s: float


class GaitReport(Event):
    """One finished walk (``rsg.motor`` ``walk_to``): the per-walk gait trace (sneak toggles, jumps and
    confirmed steps, stops, glances, probe tracking, ticks, blocks, blocks per IGT second), so the
    micro-bench can score how the player moved without reading the motor's logs."""

    kind: ClassVar[str] = "gait_report"
    primitive: str = "walk_to"
    ok: bool
    reason: str = "core.ok"
    target: tuple[float, float] | None = None
    start: tuple[float, float, float] | None = None
    end: tuple[float, float, float] | None = None
    metrics: dict[str, Any] = {}


class LatencyAlarm(Event):
    kind: ClassVar[str] = "latency_alarm"
    layer: str
    ms: float
    budget_ms: float


# --- decisions ------------------------------------------------------------------------------------------------


class OptionSetOffered(Event):
    kind: ClassVar[str] = "option_set_offered"
    view_seq: int
    stage_epoch: int
    offered: list[str]
    removed: list[tuple[str, str]]  # (skill, gate_id)
    directive_id: str | None = None


class ArbiterDecided(Event):
    kind: ClassVar[str] = "arbiter_decided"
    arbiter: str
    chosen: str | None
    call_id: str | None
    latency_ms: float
    status: str


class DirectiveReceived(Event):
    kind: ClassVar[str] = "directive_received"
    directive_id: str
    accepted: bool
    reason: str = ""
    model_id: str | None = None


class DirectiveDropped(Event):
    kind: ClassVar[str] = "directive_dropped"
    directive_id: str
    reason: str  # "stale_epoch" | "invalid" | "out_of_bounds" | "unknown_skill"


class StrategistCalled(Event):
    kind: ClassVar[str] = "strategist_called"
    trigger: str
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_s: float | None = None
    status: str = ""


class GateBlocked(Event):
    kind: ClassVar[str] = "gate_blocked"
    gate_id: str
    removed: list[str]
    used_conservative_fact: bool = False


# --- skills and body ---------------------------------------------------------------------------------------------


class SkillStarted(Event):
    kind: ClassVar[str] = "skill_started"
    call_id: str
    skill: str
    params: dict[str, Any]
    issued_by: str
    tick_budget: int


class SkillFinished(Event):
    kind: ClassVar[str] = "skill_finished"
    call_id: str
    skill: str
    status: str
    reason: str
    ticks_used: int | None = None
    evidence_count: int = 0


class BodyLockChanged(Event):
    kind: ClassVar[str] = "body_lock_changed"
    owner: str | None
    priority: int | None
    preempted: str | None = None


# --- world ---------------------------------------------------------------------------------------------------------


class LedgerCommitted(Event):
    kind: ClassVar[str] = "ledger_committed"
    ledger: str  # inventory | coords | milestones
    detail: str


class Death(Event):
    kind: ClassVar[str] = "death"
    cause: str
    dimension: str | None
    position: tuple[float, float, float] | None
    phase: str | None
    recoverable: bool


class Respawned(Event):
    kind: ClassVar[str] = "respawned"
    dimension: str | None
    position: tuple[float, float, float] | None


class RespawnPointSet(Event):
    kind: ClassVar[str] = "respawn_point_set"
    position: tuple[float, float, float] | None
    confirmed_by_message: bool


class LessonCandidateWritten(Event):
    kind: ClassVar[str] = "lesson_candidate_written"
    lesson_id: str


# --- bus -----------------------------------------------------------------------------------------------------------


class EventSink(Protocol):
    def write(self, event: Event) -> None: ...

    def close(self) -> None: ...


class JsonlSink:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a", encoding="utf-8")

    def write(self, event: Event) -> None:
        self._fh.write(json.dumps(event.to_record(), separators=(",", ":")) + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


class MemorySink:
    def __init__(self) -> None:
        self.events: list[Event] = []

    def write(self, event: Event) -> None:
        self.events.append(event)

    def close(self) -> None:
        pass

    def of(self, cls: type[Event]) -> list[Event]:
        return [e for e in self.events if isinstance(e, cls)]


Handler = Callable[[Event], Any]


class EventBus:
    def __init__(self, run_id: str = "unassigned") -> None:
        self.run_id = run_id
        self._subs: list[tuple[type[Event] | None, Handler]] = []
        self._sinks: list[EventSink] = []
        self._seq = itertools.count(1)
        self._tasks: set[asyncio.Task[Any]] = set()

    def add_sink(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    def subscribe(self, handler: Handler, event_type: type[Event] | None = None) -> None:
        self._subs.append((event_type, handler))

    def publish(self, event: Event) -> Event:
        ev = event.model_copy(update={"seq": next(self._seq), "run_id": self.run_id})
        for sink in self._sinks:
            try:
                sink.write(ev)
            except Exception:  # a broken sink must not break the run
                log.exception("event sink failed")
        for etype, handler in list(self._subs):
            if etype is not None and not isinstance(ev, etype):
                continue
            try:
                res = handler(ev)
            except Exception:
                log.exception("event handler failed for %s", ev.kind)
                continue
            if inspect.isawaitable(res):
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    if inspect.iscoroutine(res):
                        res.close()
                    log.warning("async handler for %s dropped: no running loop", ev.kind)
                    continue
                task = loop.create_task(res)  # type: ignore[arg-type]
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        return ev

    async def drain(self) -> None:
        """Await outstanding async handlers (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def close(self) -> None:
        for s in self._sinks:
            s.close()
