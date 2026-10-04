"""The directive gate: the only door from the strategist into the run.

``submit(directive)`` (sync, usable as the strategist scheduler's ``on_directive`` sink):

1. Not a Directive, or a ``stage`` other than the current phase: dropped (``invalid``).
2. Built for another stage epoch: dropped (``stale_epoch``).
3. Each part is re-validated, whatever the strategist already checked:
   * deadline adjustments must name a known deadline with ``bounds`` and stay inside
     them (``out_of_bounds``), and must still be able to matter (``inactive``: already fired
     or met in the current phase);
   * ``preferred_skills`` must be among the options offered most recently
     (``unknown_skill``), ``option_bias`` and ``skill`` objectives must name registered
     skills, ``route`` objectives known and not abandoned routes, ``milestone`` objectives
     milestones of the phase table;
   * the risk-policy update is applied on top of the policy in force and re-validated
     against the core bounds.
4. Lenient mode (default): offending parts are stripped (``supervisor.directive_part_dropped``)
   and the rest is accepted (``DirectiveReceived`` with ``reason="partial: ..."``). Strict
   mode drops the whole directive on the first offending part.
5. Accepted: deadline thresholds move, the risk policy in force is replaced, the
   highest-priority route objective switches the sub-route (an abandoned route is never
   revived), a structure ``explore``/``route`` objective records the structure choice, and the
   sanitised directive is stored until the epoch moves on.

A directive can never delete or loosen anything structural: the core ``Directive`` model has
no fields for gates, deadlines or invariants, and the RiskPolicy bounds are floors.
"""

from typing import Callable, Iterable

from pydantic import ValidationError

from rsg.core.directive import Directive, ObjectiveSpec, RiskPolicy
from rsg.core.events import DirectiveDropped, DirectiveReceived, EventBus
from rsg.core.gates import OptionSet
from rsg.core.ledger import CoordKind

from .clock import DeadlineAdjustmentRejected, DeadlineState, MilestoneClock
from .events import DirectivePartDropped
from .predicates import OW_STRUCTURE_KINDS

__all__ = ["DirectiveGate", "DirectiveVerdict"]


class DirectiveVerdict:
    """What happened to one submitted directive."""

    __slots__ = ("accepted", "reason", "directive", "dropped_parts")

    def __init__(self, accepted: bool, reason: str, directive: Directive | None, dropped_parts: list[tuple[str, str, str]]) -> None:
        self.accepted = accepted
        self.reason = reason
        self.directive = directive
        self.dropped_parts = dropped_parts

    def __repr__(self) -> str:
        return f"DirectiveVerdict(accepted={self.accepted}, reason={self.reason!r}, dropped={self.dropped_parts})"


class DirectiveGate:
    """Validates strategist directives, applies the bounded parts, holds the directive and risk policy in force."""

    def __init__(
        self,
        clock: MilestoneClock,
        bus: EventBus,
        *,
        skill_names: Callable[[], Iterable[str]] | None = None,
        offered: Callable[[], OptionSet | None] | None = None,
        base_policy: RiskPolicy | None = None,
        strict: bool = False,
        now_tick: Callable[[], int] | None = None,
    ) -> None:
        self.clock = clock
        self.bus = bus
        self._skill_names = skill_names
        self._offered = offered
        self._policy = base_policy or RiskPolicy()
        self.strict = strict
        self._now = now_tick or (lambda: clock.ctx.phase_started_tick)
        self._current: Directive | None = None
        self.accepted_count = 0
        self.dropped_count = 0

    # -- wiring -------------------------------------------------------------------------------------------------
    def set_offered_source(self, offered: Callable[[], OptionSet | None]) -> None:
        self._offered = offered

    def set_skill_names(self, names: Callable[[], Iterable[str]]) -> None:
        self._skill_names = names

    @property
    def policy_in_force(self) -> RiskPolicy:
        return self._policy

    def current(self, stage_epoch: int | None = None) -> Directive | None:
        """The accepted directive, or ``None`` when there is none or it is for an older epoch."""
        d = self._current
        epoch = self.clock.stage_epoch if stage_epoch is None else stage_epoch
        if d is None or d.is_stale(epoch):
            return None
        return d

    # -- submit ------------------------------------------------------------------------------------------------
    def _drop(self, directive_id: str, reason: str, detail: str) -> DirectiveVerdict:
        self.dropped_count += 1
        self.bus.publish(DirectiveDropped(directive_id=directive_id, reason=reason))
        return DirectiveVerdict(False, f"{reason}: {detail}" if detail else reason, None, [])

    def submit(self, directive: object) -> DirectiveVerdict:
        if not isinstance(directive, Directive):
            return self._drop(getattr(directive, "directive_id", "unparsed"), "invalid", "not a Directive")
        d = directive
        if d.is_stale(self.clock.stage_epoch):
            return self._drop(d.directive_id, "stale_epoch", f"epoch {d.based_on_stage_epoch} != {self.clock.stage_epoch}")
        if d.stage != self.clock.phase.value:
            return self._drop(d.directive_id, "invalid", f"stage {d.stage!r} is not the current phase {self.clock.phase.value!r}")
        dropped: list[tuple[str, str, str]] = []  # (part, item, reason)
        names = set(self._skill_names()) if self._skill_names is not None else None
        offered_set = self._offered() if self._offered is not None else None
        offered = set(offered_set.offered_names()) if offered_set is not None and offered_set.stage_epoch == self.clock.stage_epoch else set()

        adjustments = []
        for adj in d.deadline_adjustments:
            try:
                self.clock.validate_adjustment(adj.deadline_id, adj.threshold)
            except DeadlineAdjustmentRejected as exc:
                dropped.append(("deadline_adjustments", adj.deadline_id, "invalid" if exc.reason == "unknown" else "out_of_bounds"))
                continue
            t = self.clock.tracker(adj.deadline_id)
            if t is not None and t.state is not DeadlineState.ARMED:
                dropped.append(("deadline_adjustments", adj.deadline_id, "inactive"))
                continue
            adjustments.append(adj)

        preferred = []
        for s in d.preferred_skills:
            if s in offered:
                preferred.append(s)
            else:
                dropped.append(("preferred_skills", s, "unknown_skill"))

        bias = {}
        for s, b in d.option_bias.items():
            if names is None or s in names:
                bias[s] = b
            else:
                dropped.append(("option_bias", s, "unknown_skill"))

        objectives: list[ObjectiveSpec] = []
        known_routes = self.clock.known_routes()
        abandoned = self.clock.abandoned()
        all_milestones = {m for p in self.clock.table.phases for m in p.milestones}
        for o in d.objectives:
            if o.kind == "skill" and names is not None and o.target not in names:
                dropped.append(("objectives", o.target, "unknown_skill"))
            elif o.kind == "route" and o.target not in known_routes and not _is_structure(o.target):
                dropped.append(("objectives", o.target, "invalid"))
            elif o.kind == "route" and o.target in abandoned:
                dropped.append(("objectives", o.target, "abandoned_route"))
            elif o.kind == "milestone" and o.target not in all_milestones:
                dropped.append(("objectives", o.target, "invalid"))
            else:
                objectives.append(o)

        new_policy = self._policy
        if d.risk_policy is not None:
            try:
                new_policy = self._policy.apply(d.risk_policy)
            except ValidationError:
                dropped.append(("risk_policy", "update", "out_of_bounds"))

        if dropped:
            for part, item, reason in dropped:
                self.bus.publish(DirectivePartDropped(directive_id=d.directive_id, part=part, item=item, reason=reason))
            if self.strict:
                part, item, reason = dropped[0]
                core_reason = reason if reason in ("out_of_bounds", "unknown_skill", "stale_epoch") else "invalid"
                return self._drop(d.directive_id, core_reason, f"{part} {item}: {reason}")

        # -- apply --------------------------------------------------------------------------------------------
        tick = self._now()
        for adj in adjustments:
            self.clock.adjust(adj.deadline_id, adj.threshold, source=d.directive_id)
        self._policy = new_policy
        for o in sorted(objectives, key=lambda o: -o.priority):
            if o.kind == "route" and o.target in known_routes:
                self.clock.switch_route(o.target, tick=tick, source="directive", reason=f"directive {d.directive_id}", params=o.params)
                break
        for o in objectives:
            if o.kind in ("explore", "route") and _is_structure(o.target):
                self.clock.ctx.structure_choice = o.target
                break
        sanitized = d.model_copy(
            update={
                "preferred_skills": tuple(preferred),
                "option_bias": bias,
                "objectives": tuple(objectives),
                "deadline_adjustments": tuple(adjustments),
                "risk_policy": d.risk_policy if ("risk_policy", "update", "out_of_bounds") not in dropped else None,
            }
        )
        self._current = sanitized
        self.accepted_count += 1
        reason = "ok" if not dropped else "partial: " + ", ".join(f"{p}:{i}:{r}" for p, i, r in dropped)
        self.bus.publish(DirectiveReceived(directive_id=d.directive_id, accepted=True, reason=reason, model_id=d.model_id))
        return DirectiveVerdict(True, reason, sanitized, dropped)

    def clear(self) -> None:
        self._current = None


def _is_structure(target: str) -> bool:
    try:
        return CoordKind(target) in OW_STRUCTURE_KINDS
    except ValueError:
        return False
