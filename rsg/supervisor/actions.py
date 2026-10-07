"""Forced actions: what alarms, invariants, fallbacks, deaths and the anti-stall make the executive do.

A :class:`ForcedAction` names one skill (with params) the executive must run before any
discretionary choice. The executive hands pending actions to the option generator as
forced candidates (they skip the phase filter but never the gates) and overrides the
arbiter if it picks something else while a forced option was offered.

Ordering: higher lease priority first (REFLEX > SUPERVISOR > SKILL), then the source rank
(alarm, death, preempting invariant, invariant, fallback, stall, loop), then age. The
queue de-duplicates by ``(source, source_id, skill)``: a violation re-raised every second
refreshes its entry instead of piling up copies.

Hold-off: an action dropped because it can never run (``attempts_exhausted``,
``skill_not_registered``, ``invalid_params``) is held off for ``hold_ticks`` of IGT;
:meth:`ActionQueue.held` tells a repeating source (an invariant re-raised every second)
not to push it again yet, so an unrunnable action cannot preempt or starve everything
else forever. :meth:`ActionQueue.release` lifts the hold once the condition clears.

Advisory actions (``advisory=True``, pause-tier alarm reflexes and the threat response's
follow-ups) are offered to the arbiter like forced options but never override its choice; the
executive drops them after one decision. ``on_blocked`` names the advisory that replaces one a
gate removed (a fight removed by ``gate.lava.no_fight_with_lava_behind`` becomes a forced seal).
"""

import itertools
from enum import StrEnum
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.bodylock import Priority
from rsg.core.events import EventBus
from rsg.core.outcome import Outcome, OutcomeStatus

from .events import ForcedActionDropped, ForcedActionQueued

__all__ = ["ActionQueue", "ActionSource", "ForcedAction"]


class ActionSource(StrEnum):
    ALARM = "alarm"
    DEATH = "death"
    INVARIANT = "invariant"
    FALLBACK = "fallback"
    STALL = "stall"
    LOOP = "loop"
    OPERATOR = "operator"


_RANK: dict[ActionSource, int] = {
    ActionSource.OPERATOR: 0,
    ActionSource.ALARM: 1,
    ActionSource.DEATH: 2,
    ActionSource.INVARIANT: 3,
    ActionSource.FALLBACK: 4,
    ActionSource.STALL: 5,
    ActionSource.LOOP: 6,
}

_ids = itertools.count(1)


class ForcedAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action_id: str = Field(default_factory=lambda: f"fa{next(_ids)}")
    source: ActionSource
    source_id: str  # alarm id, invariant id, fallback id, death id
    skill: str
    params: dict[str, Any] = Field(default_factory=dict)
    priority: Priority = Priority.SUPERVISOR
    preempt: bool = False  # cancel a running discretionary call for this
    exclusive: bool = False  # while pending, only forced options are offered
    phase: str | None = None  # phase it was raised in
    phase_bound: bool = True  # dropped when the phase changes
    created_tick: int = 0
    reason: str = ""
    attempts: int = 0
    advisory: bool = False  # offered, never forced over the arbiter's choice (pause-tier alarm reflexes)
    on_blocked: tuple[str, dict[str, Any]] | None = None  # (skill, params) offered instead when a gate removes this one

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.source.value, self.source_id, self.skill)

    def sort_key(self) -> tuple[int, int, int, int]:
        return (-int(self.priority), _RANK[self.source], self.created_tick, int(self.action_id[2:]) if self.action_id[2:].isdigit() else 0)


_SUCCESS = {OutcomeStatus.SUCCEEDED}
_NEUTRAL = {OutcomeStatus.CANCELLED}  # preempted or cancelled: not a failure of the action itself
NEUTRAL_REASONS = frozenset({"core.world_paused", "core.preempted"})  # interrupted by the pause or a lease, not failed
HOLD_REASONS = frozenset({"attempts_exhausted", "skill_not_registered", "invalid_params"})


class ActionQueue:
    """Pending forced actions with de-duplication, attempts and phase scoping."""

    def __init__(
        self,
        bus: EventBus,
        *,
        max_attempts: int = 3,
        now_tick: Callable[[], int] | None = None,
        hold_ticks: int = 0,
    ) -> None:
        self.bus = bus
        self.max_attempts = max_attempts
        self.hold_ticks = max(0, hold_ticks)
        self._now = now_tick
        self._by_key: dict[tuple[str, str, str], ForcedAction] = {}
        self._held: dict[tuple[str, str, str], int] = {}

    def __len__(self) -> int:
        return len(self._by_key)

    def push(self, action: ForcedAction) -> ForcedAction:
        """Queue ``action`` (or refresh the pending one with the same key, keeping its attempts)."""
        old = self._by_key.get(action.key)
        if old is not None:
            merged = action.model_copy(update={"action_id": old.action_id, "attempts": old.attempts, "created_tick": old.created_tick})
            self._by_key[action.key] = merged
            return merged
        self._by_key[action.key] = action
        self.bus.publish(
            ForcedActionQueued(
                action_id=action.action_id,
                source=action.source.value,
                source_id=action.source_id,
                skill=action.skill,
                priority=int(action.priority),
                preempt=action.preempt,
                exclusive=action.exclusive,
                reason=action.reason,
            )
        )
        return action

    def pending(self) -> list[ForcedAction]:
        return sorted(self._by_key.values(), key=lambda a: a.sort_key())

    def head(self) -> ForcedAction | None:
        p = self.pending()
        return p[0] if p else None

    def get(self, action_id: str) -> ForcedAction | None:
        return next((a for a in self._by_key.values() if a.action_id == action_id), None)

    def exclusive(self) -> bool:
        return any(a.exclusive for a in self._by_key.values())

    def preempting(self) -> list[ForcedAction]:
        return [a for a in self.pending() if a.preempt]

    def drop(self, action: ForcedAction, reason: str, detail: str = "") -> None:
        if self._by_key.pop(action.key, None) is not None:
            if reason in HOLD_REASONS and self.hold_ticks > 0 and self._now is not None:
                self._held[action.key] = self._now() + self.hold_ticks
            self.bus.publish(ForcedActionDropped(action_id=action.action_id, skill=action.skill, source_id=action.source_id, reason=reason, detail=detail))

    def held(self, key: tuple[str, str, str], tick: int | None = None) -> bool:
        """True while an action with ``key`` is held off after a drop it cannot recover from."""
        until = self._held.get(key)
        if until is None:
            return False
        now = tick if tick is not None else (self._now() if self._now is not None else until)
        if now >= until or until - now > self.hold_ticks:  # expired (or the clock went backwards)
            del self._held[key]
            return False
        return True

    def release(self, source: ActionSource, source_id: str) -> None:
        """Lift the hold-off of ``source_id``'s actions (its condition cleared)."""
        for k in [k for k in self._held if k[0] == source.value and k[1] == source_id]:
            del self._held[k]

    def resolve(self, source: ActionSource, source_id: str, *, keep_skill: str | None = None) -> None:
        """The condition behind ``source_id`` cleared: drop its pending actions (except ``keep_skill``)."""
        for a in list(self._by_key.values()):
            if a.source is source and a.source_id == source_id and a.skill != keep_skill:
                self.drop(a, "resolved")

    def drop_phase(self, phase: str | None) -> None:
        """A phase change drops phase-bound actions raised in another phase."""
        for a in list(self._by_key.values()):
            if a.phase_bound and a.phase is not None and a.phase != phase:
                self.drop(a, "phase_changed", f"raised in {a.phase}, now {phase}")

    def note_attempt(self, action: ForcedAction, reason: str = "attempt_failed", detail: str = "") -> bool:
        """Count a failed or blocked attempt; returns False (and drops it) when attempts are exhausted."""
        cur = self._by_key.get(action.key)
        if cur is None:
            return False
        n = cur.attempts + 1
        if n >= self.max_attempts:
            self.drop(cur, "attempts_exhausted", f"{reason}: {detail}" if detail else reason)
            return False
        self._by_key[action.key] = cur.model_copy(update={"attempts": n})
        return True

    def complete(self, action: ForcedAction, outcome: Outcome) -> None:
        """Record the outcome of the call that served ``action``."""
        cur = self._by_key.get(action.key)
        if cur is None or cur.action_id != action.action_id:
            return  # gone, or superseded by a newer action with the same key (a re-assessment after an alarm)
        if outcome.status in _SUCCESS:
            self._by_key.pop(action.key, None)
        elif outcome.status in _NEUTRAL or outcome.reason in NEUTRAL_REASONS:
            return
        else:
            self.note_attempt(cur, outcome.status.value, outcome.reason)

    def clear(self) -> None:
        for a in list(self._by_key.values()):
            self.drop(a, "cleared")
