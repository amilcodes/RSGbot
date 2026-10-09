"""The milestone clock over ``phases.yaml``: phases, exit gates, sub-routes and code-owned deadlines.

* **Phases** advance only through exit gates: the item and food part comes from the
  ledger via the M01 goal graph (:class:`ExitGateChecker`), the ``conditions`` through the
  ``supervisor.*`` predicates with unknown forced to FALSE, and an invariant may block the
  exit (INV-D). Every phase change increments the stage epoch and publishes
  ``PhaseChanged``; strategist directives for an older epoch become stale. Phases never go
  backwards. The dragon phase's gate (credits) completes the run.
* **Sub-routes.** Each phase may have an active route id (``pearls.barter`` ...). The
  default at phase start is the route of a ROUTE_MINUTES deadline that no fallback
  switches *to* (the playbook's first choice), else the first card route that no fallback
  targets. A route-switch fallback abandons the old route for the rest of the phase, and a
  directive cannot switch back to it (a deadline can never be bypassed).
* **Route budgets are never bypassed.** ROUTE_MINUTES time is accumulated per route over
  the whole phase (switching away and back resumes the clock, it never restarts it). A
  route with no budget of its own that replaces a budgeted route keeps spending the old
  budget (``pearls.leave_bastion`` -> ``pearls.next_source`` still answers to
  ``pearls.barter_budget``), unless it is that budget's own fallback target. When the
  anti-stall abandons the active route, the next route is the abandoned route's budget
  fallback target, else the next default route that is neither abandoned nor timed out.
* **Deadlines**, all five kinds, are code-owned timers on IGT ticks (pauses and loading
  screens do not count):

    IGT_MINUTES     absolute run IGT
    PHASE_MINUTES   IGT minutes since the phase started
    ROUTE_MINUTES   IGT minutes spent on the named route in this phase (counted while it is active)
    DAY_TIME_TICK   estimated world day time; watched for the whole night: after a firing it
                    re-arms once the condition stayed false (like CONDITION) and may fire again
                    the same night; reset each new day
    CONDITION       the condition predicate holds (rising edge; re-armed after it stayed false)

  A timed deadline whose threshold passes while its extra condition is false is met
  (``supervisor.deadline_satisfied``) and never fires in this phase. A firing publishes
  ``DeadlineExpired`` and ``FallbackTriggered``; route switches apply here, other
  fallback kinds are returned to the supervisor.
* **Fault isolation.** The exit gate and the deadlines are evaluated independently: an
  exception in a predicate, the goal graph or a payload makes that part unknown (exit:
  not met; deadline condition: its ``on_unknown``) and is published as
  ``supervisor.executive_error``; a deadline is never skipped because the exit gate broke.
* **Adjustments** are accepted only inside ``DeadlineSpec.bounds`` (fixed deadlines have
  none). There is no API to delete or disable a deadline.
* **Early-game hold.** A deadline in ``ClockConfig.early_game_deadlines`` (the structure box,
  the iron deadline, dusk) does not fire while no stone-or-better pickaxe is verified (the
  inventory, or the ``ow.stone_pickaxe`` milestone): it stays armed, forces nothing (no route
  switch, no skill) and is reported once as ``supervisor.deadline_not_forced`` (``early_game``).
  It fires on the first tick after the pickaxe is verified if its condition still holds.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.events import DeadlineExpired, EventBus, FallbackTriggered, PhaseChanged
from rsg.core.knowledge import (
    DeadlineKind,
    DeadlineSpec,
    FallbackKind,
    FallbackSpec,
    PhaseId,
    PhaseSpec,
)
from rsg.core.predicates import OnUnknown, PredicateRegistry, PredicateSpec
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.signals import EXTRA_ARMOR_WORN, ArmorWorn

from .config import ClockConfig
from .context import RouteState, SupervisorContext
from .events import DeadlineAdjusted, DeadlineNotForced, DeadlineSatisfied, ExecutiveError, ExitGateStatusChanged, RouteChanged, RunCompleted
from .readings import count_matching, extra_payload

__all__ = [
    "TICKS_PER_MINUTE",
    "ClockReport",
    "DeadlineAdjustmentRejected",
    "DeadlineState",
    "DeadlineTracker",
    "ExitGateStatus",
    "FallbackRequest",
    "MilestoneClock",
]

TICKS_PER_MINUTE = TICKS_PER_SECOND * 60
GOLD_BOOTS_MILESTONE = "nether.gold_boots_on"
STONE_PICKAXE_MILESTONE = "ow.stone_pickaxe"


class DeadlineAdjustmentRejected(ValueError):
    """A deadline adjustment outside the declared bounds, for a fixed deadline, or for an unknown id."""

    def __init__(self, deadline_id: str, reason: Literal["unknown", "fixed", "out_of_bounds"], detail: str) -> None:
        self.deadline_id = deadline_id
        self.reason = reason
        super().__init__(detail)


class DeadlineState(StrEnum):
    ARMED = "armed"
    FIRED = "fired"
    SATISFIED = "satisfied"


@dataclass
class DeadlineTracker:
    spec: DeadlineSpec
    state: DeadlineState = DeadlineState.ARMED
    fired_tick: int | None = None
    fire_count: int = 0
    false_since_tick: int | None = None
    held_reported: bool = False  # the early-game hold was reported (once per tracker)


class FallbackRequest(BaseModel):
    """A fallback the supervisor must carry out (skills, re-plans, restarts; route switches are applied)."""

    model_config = ConfigDict(frozen=True)

    fallback: FallbackSpec
    phase: PhaseId
    deadline_id: str | None
    source: Literal["deadline", "stall", "death", "loop", "invariant", "operator"]
    reason: str
    tick: int


class ExitGateStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    phase: PhaseId
    satisfied: bool
    items_satisfied: bool | None
    missing: tuple[str, ...] = ()
    food_points: float | None = None
    conditions: dict[str, bool | None] = Field(default_factory=dict)
    blocked_by: tuple[str, ...] = ()


@dataclass
class ClockReport:
    phase_changes: list[PhaseChanged] = field(default_factory=list)
    fallbacks: list[FallbackRequest] = field(default_factory=list)
    exit: ExitGateStatus | None = None
    completed: bool = False


PhaseChangeHook = Callable[[PhaseId | None, PhaseId, int], None]


class MilestoneClock:
    """Code-owned phases, exit gates, sub-routes and deadlines (one per run)."""

    def __init__(
        self,
        ctx: SupervisorContext,
        predicates: PredicateRegistry,
        bus: EventBus,
        *,
        config: ClockConfig | None = None,
        phase_routes: Mapping[str, Sequence[str]] | None = None,
        on_phase_change: PhaseChangeHook | None = None,
        reached: Callable[[str], bool] | None = None,
    ) -> None:
        self.ctx = ctx
        self.table = ctx.phase_table
        self.predicates = predicates
        self.bus = bus
        self.config = config or ClockConfig()
        self.phase_routes = {k: tuple(v) for k, v in (phase_routes or {}).items()}
        self.on_phase_change = on_phase_change
        self._reached = reached or (lambda _m: False)
        self._thresholds: dict[str, float | None] = {d.id: d.threshold for p in self.table.phases for d in p.deadlines}
        self._trackers: dict[str, DeadlineTracker] = {}
        self._exit_blocks: dict[str, str] = {}
        self._last_exit: tuple[bool, tuple[str, ...], tuple[str, ...]] | None = None
        self._started = False
        self.completed = False
        self._fallback_targets = {f.target for f in self.table.fallbacks if f.kind is FallbackKind.ROUTE_SWITCH}

    # -- state --------------------------------------------------------------------------------------------------
    @property
    def phase(self) -> PhaseId:
        return self.ctx.phase

    @property
    def stage_epoch(self) -> int:
        return self.ctx.stage_epoch

    @property
    def phase_spec(self) -> PhaseSpec:
        return self.table.phase(self.ctx.phase)

    @property
    def started(self) -> bool:
        return self._started

    def known_routes(self) -> set[str]:
        routes = set(self._fallback_targets)
        for v in self.phase_routes.values():
            routes |= set(v)
        for p in self.table.phases:
            routes |= {d.route for d in p.deadlines if d.route}
        return routes

    def start(self, tick: int, phase: PhaseId | str | None = None) -> None:
        """Begin the run in ``phase`` (default: the context's phase) at IGT ``tick``."""
        if phase is not None:
            self.ctx.phase = PhaseId(phase)
        self.ctx.phase_started_tick = tick
        self._reset_trackers()
        self._started = True
        self._default_route(tick)
        if self.on_phase_change is not None:
            self.on_phase_change(None, self.ctx.phase, self.ctx.stage_epoch)

    def _reset_trackers(self) -> None:
        self._trackers = {d.id: DeadlineTracker(spec=d) for d in self.phase_spec.deadlines}

    def tracker(self, deadline_id: str) -> DeadlineTracker | None:
        return self._trackers.get(deadline_id)

    def deadline_states(self) -> dict[str, DeadlineState]:
        return {k: t.state for k, t in self._trackers.items()}

    # -- thresholds -----------------------------------------------------------------------------------------------
    def threshold(self, deadline_id: str) -> float | None:
        if deadline_id not in self._thresholds:
            raise KeyError(deadline_id)
        return self._thresholds[deadline_id]

    def thresholds(self) -> dict[str, float]:
        """Thresholds in force (after accepted adjustments) for every timed deadline."""
        return {k: v for k, v in self._thresholds.items() if v is not None}

    def validate_adjustment(self, deadline_id: str, threshold: float) -> DeadlineSpec:
        try:
            spec = self.table.deadline(deadline_id)
        except KeyError as exc:
            raise DeadlineAdjustmentRejected(deadline_id, "unknown", f"unknown deadline {deadline_id!r}") from exc
        if spec.bounds is None:
            raise DeadlineAdjustmentRejected(deadline_id, "fixed", f"deadline {deadline_id} is fixed; it cannot be adjusted")
        try:
            spec.validate_adjustment(float(threshold))
        except (ValueError, TypeError) as exc:
            raise DeadlineAdjustmentRejected(deadline_id, "out_of_bounds", str(exc)) from exc
        return spec

    def adjust(self, deadline_id: str, threshold: float, *, source: str) -> float:
        """Move a threshold inside its declared bounds (raises :class:`DeadlineAdjustmentRejected`)."""
        self.validate_adjustment(deadline_id, threshold)
        old = self._thresholds[deadline_id]
        new = float(threshold)
        self._thresholds[deadline_id] = new
        if old != new:
            self.bus.publish(DeadlineAdjusted(deadline_id=deadline_id, old=old, new=new, source=source))
        return new

    # -- routes ---------------------------------------------------------------------------------------------------
    def active_route(self) -> RouteState | None:
        return self.ctx.routes.get(self.ctx.phase.value)

    def active_routes(self) -> tuple[str, ...]:
        r = self.active_route()
        return (r.route_id,) if r is not None else ()

    def abandoned(self) -> set[str]:
        return set(self.ctx.abandoned_routes.get(self.ctx.phase.value, set()))

    def _route_candidates(self) -> list[str]:
        spec = self.phase_spec
        cands = [d.route for d in spec.deadlines if d.kind is DeadlineKind.ROUTE_MINUTES and d.route]
        cands += list(self.phase_routes.get(spec.id.value, ()))
        return [r for r in cands if r]

    def _default_route(self, tick: int) -> None:
        for r in self._route_candidates():
            if r not in self._fallback_targets:
                self.switch_route(r, tick=tick, source="phase_start", reason="phase default route")
                return

    def route_deadline(self, route_id: str | None) -> DeadlineSpec | None:
        """The current phase's ROUTE_MINUTES deadline that budgets ``route_id`` (if any)."""
        if not route_id:
            return None
        for d in self.phase_spec.deadlines:
            if d.kind is DeadlineKind.ROUTE_MINUTES and d.route == route_id:
                return d
        return None

    def _budget_fallback_target(self, d: DeadlineSpec) -> str | None:
        try:
            fb = self.table.fallback(d.fallback)
        except KeyError:
            return None
        return fb.target if fb.kind is FallbackKind.ROUTE_SWITCH else None

    def _timed_out(self, route_id: str) -> bool:
        d = self.route_deadline(route_id)
        t = None if d is None else self._trackers.get(d.id)
        return t is not None and t.state is DeadlineState.FIRED

    def _bank(self, key: str, cur: RouteState, tick: int) -> None:
        banked = self.ctx.route_elapsed.setdefault(key, {})
        banked[cur.clock_key] = banked.get(cur.clock_key, 0) + max(0, tick - cur.started_tick)

    def _budget_for(self, route_id: str, cur: RouteState | None) -> str | None:
        """Which budget the new activation of ``route_id`` spends (its own, or one carried over)."""
        if self.route_deadline(route_id) is not None:
            return route_id
        if cur is None:
            return None
        d = self.route_deadline(cur.clock_key)
        t = None if d is None else self._trackers.get(d.id)
        if d is None or t is None or t.state is not DeadlineState.ARMED:
            return None
        if route_id == self._budget_fallback_target(d):
            return None  # the budget's own answer: its clock has done its job
        return cur.clock_key

    def switch_route(
        self,
        route_id: str,
        *,
        tick: int,
        source: Literal["phase_start", "fallback", "directive", "stall", "operator"],
        reason: str = "",
        params: Mapping[str, object] | None = None,
    ) -> bool:
        """Make ``route_id`` the phase's active route. A directive may not revive an abandoned route."""
        key = self.ctx.phase.value
        cur = self.ctx.routes.get(key)
        if cur is not None and cur.route_id == route_id:
            return False
        if source == "directive" and route_id in self.ctx.abandoned_routes.get(key, set()):
            return False
        budget = self._budget_for(route_id, cur)
        if cur is not None:
            self._bank(key, cur, tick)
            if source in ("fallback", "stall"):
                self.ctx.abandoned_routes.setdefault(key, set()).add(cur.route_id)
        self.ctx.routes[key] = RouteState(route_id=route_id, started_tick=tick, source=source, params=dict(params or {}), budget_route=budget)
        self.bus.publish(RouteChanged(phase=key, old=cur.route_id if cur else None, new=route_id, source=source, reason=reason))
        return True

    def _next_route_after(self, cur: RouteState) -> str | None:
        abandoned = self.abandoned() | {cur.route_id}
        d = self.route_deadline(cur.clock_key)
        if d is not None:
            target = self._budget_fallback_target(d)
            if target and target not in abandoned:
                return target
        for r in self._route_candidates():
            if r not in abandoned and not self._timed_out(r):
                return r
        return None

    def abandon_route(self, *, tick: int, reason: str) -> str | None:
        """Stall level 3: drop the active sub-route (it cannot be re-chosen in this phase).

        The phase is not left without a timed route: the abandoned route's budget fallback
        target (or the next default route that is neither abandoned nor timed out) becomes
        active, so its ROUTE_MINUTES deadline keeps running.
        """
        key = self.ctx.phase.value
        cur = self.ctx.routes.get(key)
        if cur is None:
            return None
        nxt = self._next_route_after(cur)
        if nxt is not None:
            self.switch_route(nxt, tick=tick, source="stall", reason=f"{reason}; abandoned {cur.route_id}")
            return cur.route_id
        self.ctx.routes.pop(key, None)
        self._bank(key, cur, tick)
        self.ctx.abandoned_routes.setdefault(key, set()).add(cur.route_id)
        self.bus.publish(RouteChanged(phase=key, old=cur.route_id, new=None, source="stall", reason=reason))
        return cur.route_id

    def route_minutes(self, route_id: str, tick: int) -> float | None:
        """IGT minutes spent on ``route_id``'s budget in this phase; ``None`` unless it is running now."""
        cur = self.active_route()
        if cur is None or route_id not in (cur.route_id, cur.clock_key):
            return None
        banked = self.ctx.route_elapsed.get(self.ctx.phase.value, {}).get(cur.clock_key, 0)
        return (banked + max(0, tick - cur.started_tick)) / TICKS_PER_MINUTE

    # -- exit gate ---------------------------------------------------------------------------------------------
    def block_exit(self, source: str, reason: str) -> None:
        self._exit_blocks[source] = reason

    def unblock_exit(self, source: str) -> None:
        self._exit_blocks.pop(source, None)

    def _worn(self, view: WorldView) -> tuple[str, ...] | None:
        worn = extra_payload(view, EXTRA_ARMOR_WORN, ArmorWorn, floor=self.ctx.floor())
        if worn is not None:
            return tuple(worn.items)
        if view.milestones.reached(GOLD_BOOTS_MILESTONE) or self._reached(GOLD_BOOTS_MILESTONE):
            return ("minecraft:golden_boots",)
        return None

    def evaluate_exit(self, view: WorldView) -> ExitGateStatus:
        spec = self.phase_spec
        gate = spec.exit_gate
        missing: tuple[str, ...] = ()
        food: float | None = None
        if not gate.items and gate.food_points_min is None:
            items_ok: bool | None = True
        else:
            try:
                chk = self.ctx.exit_gates.check(spec, view.inventory, worn=self._worn(view), following_eyes=self.ctx.following_eyes)
            except Exception as exc:  # noqa: BLE001 - a broken goal graph is "not met", never a pass
                self.bus.publish(ExecutiveError(step="clock.exit_items", error=repr(exc)))
                chk = None
            if chk is None:
                items_ok = None
            else:
                items_ok = chk.items_satisfied
                missing = tuple(f"{m.item} x{m.min}" for m in chk.missing)
                food = chk.food_points
                if chk.food_ok is False:
                    missing = (*missing, f"food points {chk.food_points} < {chk.food_points_min}")
        conds: dict[str, bool | None] = {}
        all_ok = True
        for c in gate.conditions:
            strict = c.model_copy(update={"on_unknown": OnUnknown.FALSE})
            try:
                res = self.predicates.evaluate(strict, view)
                conds[c.name] = res.value
                all_ok = all_ok and res.effective
            except KeyError:
                conds[c.name] = None
                all_ok = False
            except Exception as exc:  # noqa: BLE001 - unknown is FALSE for an exit condition
                self.bus.publish(ExecutiveError(step=f"clock.exit_condition.{c.name}", error=repr(exc)))
                conds[c.name] = None
                all_ok = False
        blocked = tuple(sorted(self._exit_blocks))
        satisfied = items_ok is True and all_ok and not blocked
        status = ExitGateStatus(
            phase=spec.id, satisfied=satisfied, items_satisfied=items_ok, missing=missing, food_points=food, conditions=conds, blocked_by=blocked
        )
        sig = (satisfied, missing, blocked)
        if sig != self._last_exit:
            self._last_exit = sig
            self.bus.publish(
                ExitGateStatusChanged(
                    phase=spec.id.value,
                    satisfied=satisfied,
                    items_satisfied=items_ok,
                    missing=list(missing),
                    conditions=conds,
                    blocked_by=list(blocked),
                )
            )
        return status

    def _advance(self, view: WorldView, tick: int, reason: str) -> PhaseChanged | None:
        ids = [p.id for p in self.table.phases]
        i = ids.index(self.ctx.phase)
        if i + 1 >= len(ids):
            return None
        old, new = self.ctx.phase, ids[i + 1]
        self.ctx.phase = new
        self.ctx.stage_epoch += 1
        self.ctx.phase_started_tick = tick
        self._exit_blocks.clear()
        self._last_exit = None
        self._reset_trackers()
        ev = PhaseChanged(stamp=view.stamp, old=old.value, new=new.value, stage_epoch=self.ctx.stage_epoch, reason=reason)
        self.bus.publish(ev)
        self._default_route(tick)
        if self.on_phase_change is not None:
            self.on_phase_change(old, new, self.ctx.stage_epoch)
        return ev

    # -- deadlines ---------------------------------------------------------------------------------------------
    def progress(self, spec: DeadlineSpec, view: WorldView, tick: int) -> float | None:
        """The deadline's clock in its own unit (minutes or day-time ticks); ``None`` when not running."""
        if spec.kind is DeadlineKind.IGT_MINUTES:
            return tick / TICKS_PER_MINUTE
        if spec.kind is DeadlineKind.PHASE_MINUTES:
            return (tick - self.ctx.phase_started_tick) / TICKS_PER_MINUTE
        if spec.kind is DeadlineKind.ROUTE_MINUTES:
            return self.route_minutes(spec.route or "", tick)
        if spec.kind is DeadlineKind.DAY_TIME_TICK:
            return None if view.clock.day_time_ticks is None else float(view.clock.day_time_ticks)
        return None

    def remaining(self, view: WorldView) -> dict[str, float | None]:
        """Time left before each armed timed deadline of the current phase fires (own unit)."""
        tick = view.clock.igt_ticks
        out: dict[str, float | None] = {}
        for did, t in self._trackers.items():
            thr = self._thresholds.get(did)
            if t.spec.kind is DeadlineKind.CONDITION or thr is None or t.state is not DeadlineState.ARMED:
                continue
            p = self.progress(t.spec, view, tick)
            out[did] = None if p is None else max(0.0, thr - p)
        return out

    def _condition(self, spec: PredicateSpec | None, view: WorldView) -> bool:
        if spec is None:
            return True
        try:
            return self.predicates.evaluate(spec, view).effective
        except KeyError:
            return self._on_unknown(spec)
        except Exception as exc:  # noqa: BLE001 - a broken condition takes its declared unknown branch
            self.bus.publish(ExecutiveError(step=f"clock.deadline_condition.{spec.name}", error=repr(exc)))
            return self._on_unknown(spec)

    def _on_unknown(self, spec: PredicateSpec) -> bool:
        unk = spec.on_unknown
        if unk is None:
            d = getattr(self.predicates, "_defs", {}).get(spec.name)  # the registry's declared default
            unk = None if d is None else d.default_on_unknown
        return (unk or OnUnknown.FALSE) is OnUnknown.TRUE

    def early_game(self, view: WorldView) -> bool:
        """True while no stone-or-better pickaxe is verified (unknown inventory counts as not verified)."""
        if self._reached(STONE_PICKAXE_MILESTONE) or view.milestones.reached(STONE_PICKAXE_MILESTONE):
            return False
        return not count_matching(view, self.config.early_game_ends_with)

    def _held(self, t: DeadlineTracker, view: WorldView) -> bool:
        """The early-game hold: this deadline would fire now but forces nothing yet (it stays armed)."""
        if t.spec.id not in self.config.early_game_deadlines or not self.early_game(view):
            return False
        if not t.held_reported:
            t.held_reported = True
            self.bus.publish(
                DeadlineNotForced(
                    stamp=view.stamp,
                    deadline_id=t.spec.id,
                    fallback_id=t.spec.fallback,
                    reason="early_game",
                    detail=f"held until one of {', '.join(i.removeprefix('minecraft:') for i in self.config.early_game_ends_with)} is verified: {t.spec.text}"[:300],
                )
            )
        return True

    def _fire(self, t: DeadlineTracker, view: WorldView, tick: int) -> FallbackRequest:
        spec = t.spec
        t.state = DeadlineState.FIRED
        t.fired_tick = tick
        t.fire_count += 1
        t.false_since_tick = None
        thr = self._thresholds.get(spec.id)
        self.bus.publish(DeadlineExpired(stamp=view.stamp, deadline_id=spec.id, phase=spec.phase.value, threshold=thr, fallback_id=spec.fallback))
        return self.trigger_fallback(spec.fallback, source="deadline", reason=spec.text, tick=tick, deadline_id=spec.id, view=view)

    def trigger_fallback(
        self,
        fallback_id: str,
        *,
        source: Literal["deadline", "stall", "death", "loop", "invariant", "operator"],
        reason: str,
        tick: int,
        deadline_id: str | None = None,
        view: WorldView | None = None,
    ) -> FallbackRequest:
        """Publish ``FallbackTriggered``; apply route switches and phase restarts here."""
        fb = self.table.fallback(fallback_id)
        self.bus.publish(FallbackTriggered(stamp=view.stamp if view else None, fallback_id=fb.id, deadline_id=deadline_id, reason=reason))
        if fb.kind is FallbackKind.ROUTE_SWITCH:
            how: Literal["fallback", "stall", "operator"] = "stall" if source == "stall" else ("operator" if source == "operator" else "fallback")
            self.switch_route(fb.target, tick=tick, source=how, reason=fb.text, params=fb.params)
        elif fb.kind is FallbackKind.PHASE_RESTART:
            self.ctx.phase_started_tick = tick
            self._reset_trackers()
        return FallbackRequest(fallback=fb, phase=self.ctx.phase, deadline_id=deadline_id, source=source, reason=reason, tick=tick)

    def _deadlines(self, view: WorldView, tick: int) -> list[FallbackRequest]:
        out: list[FallbackRequest] = []
        rearm = int(self.config.condition_rearm_s * TICKS_PER_SECOND)
        refire = int(self.config.condition_refire_min_s * TICKS_PER_SECOND)
        for t in list(self._trackers.values()):
            spec = t.spec
            if spec.kind is DeadlineKind.CONDITION:
                cond = self._condition(spec.condition, view)
                if t.state is DeadlineState.ARMED:
                    if cond and (t.fired_tick is None or tick - t.fired_tick >= refire) and not self._held(t, view):
                        out.append(self._fire(t, view, tick))
                elif not cond:
                    if t.false_since_tick is None:
                        t.false_since_tick = tick
                    if tick - t.false_since_tick >= rearm:
                        t.state = DeadlineState.ARMED
                        t.false_since_tick = None
                else:
                    t.false_since_tick = None
                continue
            thr = self._thresholds.get(spec.id)
            p = self.progress(spec, view, tick)
            if thr is None or p is None:
                continue
            if spec.kind is DeadlineKind.DAY_TIME_TICK:
                if p < thr:
                    if t.state is not DeadlineState.ARMED:
                        t.state = DeadlineState.ARMED  # a new day: dusk is watched again
                    t.false_since_tick = None
                    t.fired_tick = None
                    continue
                cond = self._condition(spec.condition, view)
                if t.state is DeadlineState.ARMED:
                    if cond and (t.fired_tick is None or tick - t.fired_tick >= refire) and not self._held(t, view):
                        out.append(self._fire(t, view, tick))
                elif not cond:
                    # fired earlier tonight: re-arm once the player stayed safe for condition_rearm_s,
                    # so leaving the shelter later the same night fires the gate again
                    if t.false_since_tick is None:
                        t.false_since_tick = tick
                    if tick - t.false_since_tick >= rearm:
                        t.state = DeadlineState.ARMED
                        t.false_since_tick = None
                else:
                    t.false_since_tick = None
                continue
            if p < thr or t.state is not DeadlineState.ARMED:
                continue
            if self._condition(spec.condition, view):
                if not self._held(t, view):
                    out.append(self._fire(t, view, tick))
            else:
                t.state = DeadlineState.SATISFIED
                self.bus.publish(DeadlineSatisfied(deadline_id=spec.id, phase=spec.phase.value, threshold=thr))
        return out

    # -- tick ---------------------------------------------------------------------------------------------------
    def tick(self, view: WorldView) -> ClockReport:
        """One 1 Hz step: exit gates (possibly several advances), then the current phase's deadlines."""
        tick = view.clock.igt_ticks
        if not self._started:
            self.start(tick)
        report = ClockReport()
        if self.completed:
            report.completed = True
            return report
        try:
            for _ in range(self.config.max_phase_advances_per_tick):
                status = self.evaluate_exit(view)
                report.exit = status
                if not status.satisfied:
                    break
                if self.ctx.phase is self.table.phases[-1].id:
                    self.completed = True
                    report.completed = True
                    self.bus.publish(RunCompleted(phase=self.ctx.phase.value, igt_seconds=tick / TICKS_PER_SECOND))
                    return report
                ev = self._advance(view, tick, f"exit gate met: {self.phase_spec.exit_gate.text}")
                if ev is None:
                    break
                report.phase_changes.append(ev)
                view = view.evolve(phase=self.ctx.phase.value, stage_epoch=self.ctx.stage_epoch)
        except Exception as exc:  # noqa: BLE001 - an exit-gate fault must never disable this phase's deadlines
            self.bus.publish(ExecutiveError(step="clock.exit_gate", error=repr(exc)))
        report.fallbacks = self._deadlines(view, tick)
        return report

    def next_milestone(self) -> str:
        """The first milestone of the current phase not yet reached (the strategist's GOAL restatement)."""
        for m in self.phase_spec.milestones:
            if not self._reached(m):
                return m
        return f"exit gate of {self.ctx.phase.value}: {self.phase_spec.exit_gate.text}"
