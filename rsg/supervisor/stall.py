"""Anti-stall levels and loop detection (``phases.yaml`` ``anti_stall`` block).

**Progress** is ledger progress, never activity: a new milestone, a new accepted
coordinate-book entry (structures, portals, chests, eye throws; not hazards, waypoints or
death points), or an inventory count rising above its high-water mark for an item that
counts toward the current phase's exit gate (the gate items, their goal-graph
prerequisites, and food when the gate has a food budget). Eating, walking in circles or
farming potatoes is not progress; that is the Vals AI failure this guards against. When the
knowledge data that names the relevant items is missing, no inventory change counts (only
milestones and coordinate entries do): progress fails closed, never open.

**Stall levels.** With no progress for the phase's ``stall_seconds`` of IGT, each further
window without progress is one expiry: expiry 1 forces a re-plan, expiry 2 runs the phase's
scripted fallback (:data:`~rsg.supervisor.config.DEFAULT_STALL_FALLBACKS`), expiry 3 and
later abort the sub-route and force a route change (``core.route_change``). Any progress
resets the count. Level-3 expiries beyond ``max_level3_repeats`` mark the run STALLED.

**Loops.** The same skill with the same arguments failing K times (``loop_same_call_failures``,
FAILED / UNVERIFIED / UNAVAILABLE; preemption, the supervisor's pause (``core.world_paused``)
and calls the executive reports as interrupted do not count) is a loop, and so is a
movement skill whose position stays within ``min_displacement_blocks`` of where it was for
``position_window_s``. A loop withholds that call from the arbiter for a cool-down and forces
a re-plan; the position loop also cancels the running call.
"""

import fnmatch
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Mapping

from rsg.core.events import EventBus, LoopDetected, StallDetected
from rsg.core.knowledge import AntiStallSpec
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.outcome import Outcome, OutcomeStatus, SkillCall
from rsg.core.units import Vec3
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView

from .actions import NEUTRAL_REASONS
from .config import StallConfig
from .context import SupervisorContext
from .readings import position_of

__all__ = ["AntiStall", "LoopDetector", "LoopVerdict", "ProgressTracker", "StallVerdict", "params_key"]

NOT_PROGRESS_KINDS = frozenset({CoordKind.HAZARD, CoordKind.WAYPOINT, CoordKind.DEATH_POINT})
FAILURES = frozenset({OutcomeStatus.FAILED, OutcomeStatus.UNVERIFIED, OutcomeStatus.UNAVAILABLE})
STUCK_PARTIAL_REASONS = frozenset({"motor.blocked"})
"""PARTIAL outcomes that still count toward the same-call loop: ``motor.blocked`` is PARTIAL once
the body moved more than 0.5 blocks from where the call started, which an agent rocking in a pit
does every time (live A/B 2026-10-07 attempt 20261007-154250-commander: the coded fallback re-issued
the same blocked ``walk_to`` 15 times over 400 s, each PARTIAL clearing the count)."""


def params_key(params: Mapping[str, Any] | None) -> str:
    return json.dumps(dict(params or {}), sort_keys=True, default=str, separators=(",", ":"))


class ProgressTracker:
    """Ledger-progress signature of a phase (milestones, coordinate entries, inventory high-water marks)."""

    def __init__(self, ctx: SupervisorContext) -> None:
        self.ctx = ctx
        self._milestones = 0
        self._entries: set[str] = set()
        self._high: dict[str, int] = {}
        self._primed = False
        self.last_reason = ""

    def reset(self) -> None:
        self._primed = False
        self._high.clear()

    def _relevant(self) -> frozenset[str] | None:
        spec = self.ctx.phase_spec()
        items = self.ctx.exit_gates.relevant_items(spec)
        if items is None:
            return None
        if spec.exit_gate.food_points_min is not None:
            foods = self.ctx.exit_gates.foods
            if foods is not None:
                items = items | frozenset(foods.items())
        return items

    def observe(self, view: WorldView) -> bool:
        """True when ``view`` shows ledger progress since the last observation."""
        reasons: list[str] = []
        n_ms = len(view.milestones.records)
        if n_ms > self._milestones:
            reasons.append(f"{n_ms - self._milestones} milestone(s)")
        self._milestones = max(self._milestones, n_ms)
        ids = {e.entry_id for e in view.coords.entries if e.status is EntryStatus.ACCEPTED and e.kind not in NOT_PROGRESS_KINDS}
        new_ids = ids - self._entries
        if new_ids and self._primed:
            reasons.append(f"new coordinate entries {sorted(new_ids)[:3]}")
        self._entries |= ids
        relevant = self._relevant() if view.inventory.known else None
        if relevant is not None:  # unknown relevance (no goal graph): inventory never counts as progress
            totals: dict[str, int] = {}
            for it in view.inventory.items:
                if it.item in relevant:
                    totals[it.item] = totals.get(it.item, 0) + it.count
            for item, n in totals.items():
                prev = self._high.get(item)
                if prev is None or n > prev:
                    if self._primed:
                        reasons.append(f"{item} {prev or 0}->{n}")
                    self._high[item] = n
        was_primed = self._primed
        self._primed = True
        self.last_reason = "; ".join(reasons)
        return was_primed and bool(reasons)


@dataclass(frozen=True)
class StallVerdict:
    level: int  # 1 re-plan, 2 scripted fallback, 3 abort / route change
    phase: str
    seconds_without_progress: float
    fallback_id: str | None
    terminal: bool = False


class AntiStall:
    """Escalating stall levels on IGT windows without ledger progress."""

    def __init__(self, ctx: SupervisorContext, bus: EventBus, spec: AntiStallSpec, config: StallConfig | None = None) -> None:
        self.ctx = ctx
        self.bus = bus
        self.spec = spec
        self.config = config or StallConfig()
        self.progress = ProgressTracker(ctx)
        self.expiries = 0
        self.level3_count = 0
        self.stalled_out = False
        self._last_progress_tick: int | None = None
        self._window_start: int | None = None

    @property
    def level(self) -> int:
        s = self.spec
        if self.expiries >= s.abort_after_expiries:
            return 3
        if self.expiries >= s.scripted_fallback_after_expiries:
            return 2
        if self.expiries >= s.replan_after_expiries:
            return 1
        return 0

    def reset(self, tick: int) -> None:
        """Phase change: a fresh window and fresh high-water marks."""
        self.expiries = 0
        self._last_progress_tick = tick
        self._window_start = tick
        self.progress.reset()

    def note_progress(self, tick: int) -> None:
        self.expiries = 0
        self._last_progress_tick = tick
        self._window_start = tick

    def update(self, view: WorldView) -> StallVerdict | None:
        tick = view.clock.igt_ticks
        if self._window_start is None or self._last_progress_tick is None:
            self.reset(tick)
        if self.progress.observe(view):
            self.note_progress(tick)
            return None
        window = int(self.ctx.phase_spec().stall_seconds * TICKS_PER_SECOND)
        start = self._window_start if self._window_start is not None else tick
        last = self._last_progress_tick if self._last_progress_tick is not None else tick
        if tick - start < window:
            return None
        self.expiries += 1
        self._window_start = tick
        level = self.level
        phase = self.ctx.phase.value
        waited = (tick - last) / TICKS_PER_SECOND
        fallback = None
        terminal = False
        if level == 2:
            fallback = self.config.stall_fallbacks.get(phase)
        elif level >= 3:
            fallback = "core.route_change"
            self.level3_count += 1
            if self.level3_count > self.config.max_level3_repeats:
                self.stalled_out = True
                terminal = True
        self.bus.publish(StallDetected(stamp=view.stamp, phase=phase, seconds_without_progress=waited, level=level))
        return StallVerdict(level=level, phase=phase, seconds_without_progress=waited, fallback_id=fallback, terminal=terminal)


@dataclass(frozen=True)
class LoopVerdict:
    skill: str
    params_key: str
    kind: str  # "same_call_failures" | "position_variance"
    detail: str
    cancel_running: bool = False


@dataclass
class _Running:
    call: SkillCall
    start_tick: int
    movement: bool
    samples: deque[tuple[int, Vec3]] = field(default_factory=deque)


class LoopDetector:
    """Same call failing K times; no displacement over the window while a movement skill runs."""

    def __init__(self, ctx: SupervisorContext, bus: EventBus, spec: AntiStallSpec, config: StallConfig | None = None) -> None:
        self.ctx = ctx
        self.bus = bus
        self.spec = spec
        self.config = config or StallConfig()
        self._failures: dict[tuple[str, str], list[int]] = {}
        self._cooldown: dict[tuple[str, str], int] = {}
        self._running: _Running | None = None

    def is_movement(self, skill: str) -> bool:
        return any(fnmatch.fnmatchcase(skill, g) for g in self.config.movement_skill_globs)

    # -- same call failing ----------------------------------------------------------------------------------
    def note_outcome(self, call: SkillCall, outcome: Outcome, tick: int) -> LoopVerdict | None:
        key = (call.skill, params_key(call.params))
        stuck_partial = outcome.status is OutcomeStatus.PARTIAL and outcome.reason in STUCK_PARTIAL_REASONS
        if not stuck_partial and (outcome.status is OutcomeStatus.SUCCEEDED or outcome.status is OutcomeStatus.PARTIAL):
            self._failures.pop(key, None)
            return None
        if not stuck_partial and (outcome.status not in FAILURES or outcome.reason in NEUTRAL_REASONS):
            return None
        window = int(self.config.loop_failure_window_s * TICKS_PER_SECOND)
        hist = [t for t in self._failures.get(key, []) if tick - t <= window]
        hist.append(tick)
        self._failures[key] = hist
        k = self.spec.loop_same_call_failures
        if len(hist) < k:
            return None
        self._failures.pop(key, None)
        self._cooldown[key] = tick + int(self.config.loop_cooldown_s * TICKS_PER_SECOND)
        detail = f"{call.skill} {key[1]} failed {len(hist)} times (last: {outcome.status.value} {outcome.reason})"
        self.bus.publish(LoopDetected(skill=call.skill, failures=len(hist), detail=detail))
        return LoopVerdict(skill=call.skill, params_key=key[1], kind="same_call_failures", detail=detail)

    def cooling(self, tick: int) -> set[tuple[str, str]]:
        """``(skill, params_key)`` pairs withheld from the arbiter right now."""
        for k in [k for k, until in self._cooldown.items() if until <= tick]:
            del self._cooldown[k]
        return set(self._cooldown)

    # -- position variance ------------------------------------------------------------------------------------
    def start_call(self, call: SkillCall, tick: int) -> None:
        self._running = _Running(call=call, start_tick=tick, movement=self.is_movement(call.skill))

    def end_call(self) -> None:
        self._running = None

    def observe(self, view: WorldView) -> LoopVerdict | None:
        run = self._running
        if run is None or not run.movement:
            return None
        tick = view.clock.igt_ticks
        pos = position_of(view, self.ctx.floor())
        if pos is None:
            return None
        window = int(self.spec.position_window_s * TICKS_PER_SECOND)
        run.samples.append((tick, pos))
        while run.samples and tick - run.samples[0][0] > window:
            run.samples.popleft()
        if tick - run.start_tick < window or not run.samples or tick - run.samples[0][0] < window * 0.9:
            return None
        origin = run.samples[0][1]
        spread = max(origin.distance(p) for _t, p in run.samples)
        if spread >= self.spec.min_displacement_blocks:
            return None
        key = (run.call.skill, params_key(run.call.params))
        self._cooldown[key] = tick + int(self.config.loop_cooldown_s * TICKS_PER_SECOND)
        run.samples.clear()
        run.start_tick = tick
        detail = f"{run.call.skill} moved {spread:.1f} blocks in {self.spec.position_window_s:g} s (< {self.spec.min_displacement_blocks:g})"
        self.bus.publish(LoopDetected(stamp=view.stamp, skill=run.call.skill, failures=0, detail=detail))
        return LoopVerdict(skill=run.call.skill, params_key=key[1], kind="position_variance", detail=detail, cancel_running=True)
