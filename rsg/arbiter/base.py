"""Shared arbiter machinery: the decision template, call building, bookkeeping and events.

Every arbiter in this package (coded, random, Jev, OpenJev) derives from
:class:`BaseArbiter`, whose :meth:`BaseArbiter.choose` is the one path a decision takes:

1. The directive is used only when it is fresh for the view's stage epoch
   (:func:`fresh_directive`); a stale directive is treated as absent.
2. An empty option set, or one built for another stage epoch, gives ``NO_OPTION``.
3. The subclass decides (``_decide``). ``NotConfigured`` becomes ``UNAVAILABLE`` (and a
   ``NotConfiguredEncountered`` event); any other exception becomes ``UNAVAILABLE``.
4. The decision passes through :func:`rsg.core.arbiter.validate_decision`. A decision
   that picks an option that was not offered is replaced by an ``INVALID`` decision with
   no call, counted and logged (``ArbiterInvalidAnswer``).
5. The wall latency is recorded on ``Layer.ARBITER`` in the :class:`LatencyMonitor`
   (which publishes ``LatencyAlarm`` above the alarm bound) and ``ArbiterDecided`` is
   published on the bus. The executive must not publish ``ArbiterDecided`` again.

:class:`CallBuilder` turns an offered option into a :class:`SkillCall`: parameters from
the option and the directive (validated against the skill's params model when a
:class:`SkillRegistry` is available), the tick budget, and the default abort conditions
(``core.health_below`` at the retreat threshold of the risk policy in force, and
``core.dead``). Objective-derived parameters (item targets, coordinate-book targets) are
filled only into options tied to that objective (:attr:`CallPolicy.objective_filler_skills`
or a directive that names the skill), never into survival or reflex skills, so a safety
retreat is never pointed at the objective.

:class:`FailureCooldown` is the shared failure cool-down: after a FAILED, UNVERIFIED or
UNAVAILABLE outcome the ``(skill, params)`` pair (or, when the params of the call are not
known, every variant of the skill) is skipped for a few IGT seconds.
"""

import fnmatch
import json
import logging
import time
from abc import ABC, abstractmethod
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rsg.core.arbiter import ArbiterDecision, ArbiterKind, ArbiterStatus, validate_decision
from rsg.core.availability import HealthReport
from rsg.core.directive import Directive, RiskPolicy
from rsg.core.errors import ContractViolation, NotConfigured
from rsg.core.events import ArbiterDecided, Event, EventBus, NotConfiguredEncountered
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus, SkillCall
from rsg.core.predicates import OnUnknown, PredicateSpec
from rsg.core.skill import SkillRegistry, SkillSpec
from rsg.core.units import Dimension
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView

from .catalog import HEALING_OR_SHELTER_SKILLS

log = logging.getLogger(__name__)

RATIONALE_MAX_CHARS = 500
"""``ArbiterDecision.rationale`` is capped at 500 characters by core."""

ISSUED_CALLS_KEPT = 256
"""How many issued calls an arbiter remembers (call id -> params) for late outcome reports."""

MOTOR_BASE_NAMESPACES: tuple[str, ...] = ("motor", "reflex")
"""Skill namespaces that form the motor base (primitives, frame-rate reflexes).

A Jev-style decision model never chooses among these (rejected claim RC-S11)."""


# --- events -----------------------------------------------------------------------------------------------------


class ArbiterInvalidAnswer(Event):
    """An arbiter produced a choice outside the offered options (rejected and counted)."""

    kind: ClassVar[str] = "arbiter.invalid_answer"
    arbiter: str
    option_set_id: str | None = None
    answer: str = ""
    detail: str = ""


class ArbiterUnavailable(Event):
    """An arbiter could not serve a decision (the executive falls back to the coded scheduler)."""

    kind: ClassVar[str] = "arbiter.unavailable"
    arbiter: str
    reason: str  # not_configured | timeout | transport | auth | rate_limited | server_error | http_<code> | bad_response | motor_base_refused | channel_forbidden | exception
    option_set_id: str | None = None
    detail: str = ""


# --- helpers ----------------------------------------------------------------------------------------------------


def fresh_directive(directive: Directive | None, view: WorldView) -> Directive | None:
    """The directive if it was produced for the view's stage epoch, else ``None`` (stale is dropped)."""
    if directive is None or directive.is_stale(view.stage_epoch):
        return None
    return directive


def truncate(text: str, limit: int = RATIONALE_MAX_CHARS) -> str:
    """Cut ``text`` to ``limit`` characters with an ellipsis marker."""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def namespace_of(skill: str) -> str:
    """``"survival.eat"`` -> ``"survival"``."""
    return skill.split(".", 1)[0]


def matches_any(skill: str, patterns: Iterable[str]) -> bool:
    """True when ``skill`` matches any glob in ``patterns``."""
    return any(fnmatch.fnmatchcase(skill, p) for p in patterns)


def option_index(options: OptionSet) -> dict[str, int]:
    """Offered position of each skill (first occurrence wins)."""
    out: dict[str, int] = {}
    for i, o in enumerate(options.offered):
        out.setdefault(o.skill, i)
    return out


def best_by_score(candidates: Sequence[OfferedOption], order: dict[str, int]) -> OfferedOption:
    """Highest score first (``None`` scores last), ties broken by offered position, then name."""
    return min(
        candidates,
        key=lambda o: (-(o.score if o.score is not None else float("-inf")), order.get(o.skill, 1 << 30), o.skill),
    )


def is_forced(option: OfferedOption, floor: float) -> bool:
    """Supervisor-forced options carry the generator's forced weight (rsg.gates scores them first)."""
    return option.score is not None and option.score >= floor


# --- call building ------------------------------------------------------------------------------------------------


RiskPolicySource = RiskPolicy | Callable[[], RiskPolicy | None] | None


class CallPolicy(BaseModel):
    """How an offered option becomes a SkillCall. Design parameters, not game numbers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    default_tick_budget_s: float = Field(30.0, gt=0.0)  # used only without a SkillRegistry
    abort_on_low_health: bool = True  # core.health_below at RiskPolicy.retreat_health_hp
    health_abort_on_unknown: bool = False  # unknown HUD (GUI screens hide it) must not cancel a skill; alarms cover it
    abort_on_death: bool = True  # core.dead
    abort_exempt_namespaces: tuple[str, ...] = ("reflex",)  # frame-rate reflexes always run to completion
    # The skills that FIX low health (heal or break contact). Long survival trips (banking,
    # respawn setting, corpse runs, spare kits) keep the health abort.
    abort_exempt_skills: tuple[str, ...] = tuple(sorted(n for n in HEALING_OR_SHELTER_SKILLS if not n.startswith("reflex.")))
    # Skills that may receive objective-derived params (item_target item/count, explore/route
    # coordinates) without the directive naming them. Globs over skill names.
    objective_filler_skills: tuple[str, ...] = (
        "*.travel",
        "*.travel_to",
        "*.goto",
        "*.go_to",
        "*.approach",
        "*.*_approach",
        "*.mine",
        "*.mine_*",
        "*.gather",
        "*.gather_*",
        "*.collect",
        "*.collect_*",
        "*.barter",
        "*.booth_barter",
        "*.craft",
        "*.craft_*",
    )
    # Never given objective-derived params, even when named: safety skills keep their own targets.
    objective_filler_never: tuple[str, ...] = ("survival.*", "reflex.*", "motor.*")


class CallBuilder:
    """Offered option -> SkillCall (params, tick budget, abort conditions)."""

    def __init__(
        self,
        policy: CallPolicy | None = None,
        *,
        registry: SkillRegistry | None = None,
        risk_policy: RiskPolicySource = None,
        fillers: Sequence["ParamFiller"] = (),
    ) -> None:
        self.policy = policy or CallPolicy()
        self.registry = registry
        self._risk = risk_policy
        self.fillers: tuple[ParamFiller, ...] = tuple(fillers)

    # -- risk policy -------------------------------------------------------------------------------------------
    def risk(self, directive: Directive | None) -> RiskPolicy:
        """The risk policy in force.

        A supervisor-supplied policy (value or callable) is authoritative: it already
        includes every accepted directive update. Without one, the fresh directive's
        bounded update is applied to the playbook defaults.
        """
        src = self._risk
        if src is not None:
            pol = src() if callable(src) else src
            if pol is not None:
                return pol
        base = RiskPolicy()
        if directive is not None and directive.risk_policy is not None:
            try:
                return base.apply(directive.risk_policy)
            except ValidationError:
                return base
        return base

    # -- specs ------------------------------------------------------------------------------------------------------
    def spec(self, skill: str) -> SkillSpec | None:
        if self.registry is None or skill not in self.registry:
            return None
        return self.registry.get(skill).spec

    # -- params -----------------------------------------------------------------------------------------------------
    def resolve_params(self, option: OfferedOption, directive: Directive | None, view: WorldView | None = None) -> dict[str, Any] | None:
        """Parameters for ``option``, or ``None`` when no candidate validates.

        The option's own params (the generator already merged objective params) are
        completed, key by key and never overwritten, by each filler in order: the
        built-in :data:`DEFAULT_FILLERS` (directive skill-objective params, the
        ``item_target`` objective, coordinate-book targets of ``explore`` / ``route``
        objectives) and then any fillers passed to the builder. With a registry the
        merged dict must validate against the skill's params model; the option's own
        params are the fallback candidate.
        """
        base = dict(option.params)
        merged = dict(base)
        spec = self.spec(option.skill)
        fields = _param_fields(spec)
        scoped = self.objective_scoped(option.skill, directive)
        for filler in (*DEFAULT_FILLERS, *self.fillers):
            if getattr(filler, "objective_scoped", False) and not scoped:
                continue
            try:
                extra = filler(option, view, directive, fields)
            except (KeyError, TypeError, ValueError):
                continue
            for k, v in extra.items():
                merged.setdefault(k, v)
        if spec is None:
            return merged
        for cand in (merged, base) if merged != base else (base,):
            try:
                return spec.validate_params(cand)
            except (ValidationError, ValueError, TypeError):
                continue
        return None

    def objective_scoped(self, skill: str, directive: Directive | None) -> bool:
        """Whether objective-derived params (item / coordinate targets) may be filled into ``skill``.

        Never for :attr:`CallPolicy.objective_filler_never` (survival, reflex, motor). Otherwise
        when the skill matches :attr:`CallPolicy.objective_filler_skills`, or the fresh
        directive ties it to its objectives (a ``skill`` objective or a preferred skill).
        """
        p = self.policy
        if matches_any(skill, p.objective_filler_never):
            return False
        if matches_any(skill, p.objective_filler_skills):
            return True
        if directive is None:
            return False
        return skill in directive.preferred_skills or any(o.kind == "skill" and o.target == skill for o in directive.objectives)

    # -- budget -----------------------------------------------------------------------------------------------------
    def tick_budget(self, skill: str) -> int:
        spec = self.spec(skill)
        if spec is not None:
            return min(spec.default_tick_budget, spec.max_tick_budget)
        return max(1, int(round(self.policy.default_tick_budget_s * TICKS_PER_SECOND)))

    # -- abort conditions -----------------------------------------------------------------------------------------
    def exempt(self, skill: str) -> bool:
        return namespace_of(skill) in self.policy.abort_exempt_namespaces or matches_any(skill, self.policy.abort_exempt_skills)

    def abort_conditions(self, skill: str, view: WorldView, risk: RiskPolicy) -> tuple[PredicateSpec, ...]:
        """Default abort conditions for ``skill``.

        The health abort is omitted for exempt (survival / reflex) skills and when health
        is already below the threshold at decision time (it would cancel the call at
        once; the safety tier and the supervisor's alarms handle that state).
        """
        out: list[PredicateSpec] = []
        p = self.policy
        if p.abort_on_low_health and not self.exempt(skill):
            health = view.health()
            if health is None or health >= risk.retreat_health_hp:
                out.append(
                    PredicateSpec(
                        name="core.health_below",
                        args={"hp": risk.retreat_health_hp},
                        on_unknown=OnUnknown.TRUE if p.health_abort_on_unknown else OnUnknown.FALSE,
                    )
                )
        if p.abort_on_death:
            out.append(PredicateSpec(name="core.dead"))
        return tuple(out)

    # -- the call ---------------------------------------------------------------------------------------------------
    def build(self, option: OfferedOption, view: WorldView, directive: Directive | None, params: dict[str, Any] | None = None) -> SkillCall | None:
        """The SkillCall for ``option`` or ``None`` when its params cannot be resolved."""
        resolved = params if params is not None else self.resolve_params(option, directive, view)
        if resolved is None:
            return None
        risk = self.risk(directive)
        return SkillCall(
            skill=option.skill,
            params=resolved,
            tick_budget=self.tick_budget(option.skill),
            abort_conditions=self.abort_conditions(option.skill, view, risk),
            issued_by=Issuer.ARBITER,
            directive_id=directive.directive_id if directive is not None else None,
            stage_epoch=view.stage_epoch,
            created=view.stamp,
        )


def _param_fields(spec: SkillSpec | None) -> frozenset[str]:
    if spec is None or spec.params_model is None:
        return frozenset()
    return frozenset(spec.params_model.model_fields)


# --- parameter fillers -------------------------------------------------------------------------------------------------

ParamFiller = Callable[[OfferedOption, WorldView | None, Directive | None, frozenset[str]], Mapping[str, Any]]
"""``(option, view, fresh directive, params-model field names) -> params to add``.

Fillers only add keys that are still missing; the merged dict is validated against the
skill's params model, so a filler can never smuggle in an invalid parameter. Field names
are empty without a registry, so field-driven fillers do nothing there."""


def objective_params_filler(option: OfferedOption, view: WorldView | None, directive: Directive | None, fields: frozenset[str]) -> Mapping[str, Any]:
    """Params of the directive's ``skill`` objectives that target this skill (highest priority first)."""
    out: dict[str, Any] = {}
    if directive is None:
        return out
    for obj in sorted(directive.objectives, key=lambda o: -o.priority):
        if obj.kind == "skill" and obj.target == option.skill:
            for k, v in obj.params.items():
                out.setdefault(k, v)
    return out


def _objective_scoped(fn: "ParamFiller") -> "ParamFiller":
    """Mark a filler as objective-derived: :class:`CallBuilder` applies it only to tied options."""
    fn.objective_scoped = True  # type: ignore[attr-defined]
    return fn


_NAMESPACE_DIMENSION: dict[str, Dimension] = {"overworld": Dimension.OVERWORLD, "nether": Dimension.NETHER}


@_objective_scoped
def item_target_filler(option: OfferedOption, view: WorldView | None, directive: Directive | None, fields: frozenset[str]) -> Mapping[str, Any]:
    """``item`` / ``count`` fields from the highest-priority ``item_target`` objective."""
    if directive is None or not ({"item", "count"} & fields):
        return {}
    for obj in sorted(directive.objectives, key=lambda o: -o.priority):
        if obj.kind != "item_target":
            continue
        out: dict[str, Any] = {}
        if "item" in fields:
            out["item"] = obj.target
        n = obj.params.get("count", obj.params.get("n"))
        if "count" in fields and n is not None:
            out["count"] = n
        return out
    return {}


@_objective_scoped
def coordinate_target_filler(option: OfferedOption, view: WorldView | None, directive: Directive | None, fields: frozenset[str]) -> Mapping[str, Any]:
    """Block coordinates for ``explore`` / ``route`` objectives.

    Explicit ``x`` / ``y`` / ``z`` params on the objective win. Otherwise, when the
    objective's target names a coordinate-book kind (``bastion``, ``ow_portal`` ...), the
    latest non-retired entry of that kind in the current dimension (from the view's
    digest) supplies the block position and ``entry_id``.

    Fails closed: with the dimension reading unknown, or a skill whose namespace names
    another dimension (``nether.*`` while in the overworld), the book contributes nothing,
    so the params stay unresolved and the option is skipped. A wrong-dimension target is
    never handed out.
    """
    coord_fields = {"x", "y", "z", "entry_id"} & fields
    if directive is None or not coord_fields:
        return {}
    for obj in sorted(directive.objectives, key=lambda o: -o.priority):
        if obj.kind not in ("explore", "route"):
            continue
        explicit = {k: obj.params[k] for k in ("x", "y", "z") if k in obj.params and k in fields}
        if explicit:
            return explicit
        if view is None:
            continue
        try:
            kind = CoordKind(obj.target)
        except ValueError:
            continue
        dim = view.dimension.value_or_none()
        if dim is None:
            continue
        expected = _NAMESPACE_DIMENSION.get(namespace_of(option.skill))
        if expected is not None and expected is not dim:
            continue
        entries = [e for e in view.coords.entries if e.kind is kind and e.dimension is dim and e.status is not EntryStatus.RETIRED]
        if not entries:
            continue
        e = max(entries, key=lambda en: (en.stamp.tick if en.stamp.tick is not None else -1, en.entry_id))
        b = e.pos.block()
        out: dict[str, Any] = {k: v for k, v in (("x", b.x), ("y", b.y), ("z", b.z)) if k in fields}
        if "entry_id" in fields:
            out["entry_id"] = e.entry_id
        return out
    return {}


DEFAULT_FILLERS: tuple[ParamFiller, ...] = (objective_params_filler, item_target_filler, coordinate_target_filler)


# --- statistics ----------------------------------------------------------------------------------------------


class ArbiterStats(BaseModel):
    """Counters for ablations and reports (eval reads these)."""

    model_config = ConfigDict(frozen=True)

    arbiter: ArbiterKind
    decisions: int
    by_status: dict[str, int]
    invalid: int
    unavailable: int
    chosen: dict[str, int]
    tiers: dict[str, int] = Field(default_factory=dict)
    unavailable_reasons: dict[str, int] = Field(default_factory=dict)
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
    latency_max_ms: float | None = None


@dataclass
class RecentChoice:
    """One past decision, for the "your last choices" section and stickiness."""

    view_seq: int
    stage_epoch: int
    skill: str | None
    status: ArbiterStatus
    call_id: str | None = None
    params: dict[str, Any] | None = None
    outcome: str | None = None  # OutcomeStatus value once reported
    reason: str | None = None


class DecisionDraft(BaseModel):
    """What a subclass returns from ``_decide``; the template fills timing and ids."""

    model_config = ConfigDict(frozen=True)

    status: ArbiterStatus
    call: SkillCall | None = None
    model_id: str | None = None
    probabilities: dict[str, float] | None = None
    rationale: str | None = None
    tier: str | None = None
    unavailable_reason: str | None = None
    invalid_answer: str | None = None


# --- the template --------------------------------------------------------------------------------------------------


class BaseArbiter(ABC):
    """Implements ``rsg.core.arbiter.Arbiter``; subclasses provide ``_decide``."""

    kind: ArbiterKind

    def __init__(
        self,
        *,
        bus: EventBus | None = None,
        monitor: LatencyMonitor | None = None,
        calls: CallBuilder | None = None,
        history: int = 8,
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.bus = bus
        self.monitor = monitor or LatencyMonitor(publish=bus.publish if bus is not None else None)
        self.calls = calls or CallBuilder()
        self._timer = timer
        self.recent: deque[RecentChoice] = deque(maxlen=max(1, history))
        # Issued calls by id, kept independently of ``recent`` so an outcome reported long
        # after the call (a skill that runs through many polls) still finds its params.
        self._by_call: OrderedDict[str, RecentChoice] = OrderedDict()
        self._status: Counter[str] = Counter()
        self._chosen: Counter[str] = Counter()
        self._tiers: Counter[str] = Counter()
        self._unavailable_reasons: Counter[str] = Counter()
        self._latencies: deque[float] = deque(maxlen=4096)
        self._last_view: WorldView | None = None

    @property
    def label(self) -> str:
        """Arbiter name used in events (``ArbiterDecided.arbiter`` ...); the kind's value unless overridden."""
        return self.kind.value

    # -- protocol -----------------------------------------------------------------------------------------------
    async def choose(self, view: WorldView, directive: Directive | None, options: OptionSet) -> ArbiterDecision:
        t0 = self._timer()
        self._last_view = view
        fresh = fresh_directive(directive, view)
        if options.stage_epoch != view.stage_epoch:
            draft = DecisionDraft(
                status=ArbiterStatus.NO_OPTION,
                rationale=f"option set is for stage epoch {options.stage_epoch}, view is at {view.stage_epoch}",
            )
        elif not options.offered:
            draft = DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale="nothing offered")
        else:
            try:
                draft = await self._decide(view, fresh, options)
            except NotConfigured as exc:
                self._publish(NotConfiguredEncountered(stamp=view.stamp, component=exc.component, what_to_set=exc.what_to_set))
                draft = DecisionDraft(status=ArbiterStatus.UNAVAILABLE, unavailable_reason="not_configured", rationale=truncate(str(exc)))
            except Exception as exc:  # noqa: BLE001 - an arbiter failure must never crash the executive
                log.exception("%s arbiter raised", self.kind.value)
                draft = DecisionDraft(status=ArbiterStatus.UNAVAILABLE, unavailable_reason="exception", rationale=truncate(repr(exc)))
        latency_ms = (self._timer() - t0) * 1000.0
        decision = self._finalise(draft, options, latency_ms)
        decision = self._validated(decision, draft, view, options)
        self._record(decision, draft, view, options)
        return decision

    @abstractmethod
    async def _decide(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        """Pick one offered option (``directive`` is already fresh or ``None``)."""

    @abstractmethod
    def availability(self) -> HealthReport: ...

    # -- outcomes ------------------------------------------------------------------------------------------------
    def record_outcome(self, outcome: Outcome, view: WorldView | None = None) -> None:
        """Feed back what a call this arbiter issued did (history, cool-downs)."""
        rc = self._by_call.get(outcome.call_id)
        if rc is not None:
            rc.outcome = outcome.status.value
            rc.reason = outcome.reason
        self._on_outcome(outcome, view or self._last_view)

    def issued_params(self, call_id: str) -> dict[str, Any] | None:
        """The params of a call this arbiter issued (``None`` when unknown: not issued here, or long evicted)."""
        rc = self._by_call.get(call_id)
        return dict(rc.params) if rc is not None and rc.params is not None else None

    def _on_outcome(self, outcome: Outcome, view: WorldView | None) -> None:
        """Subclass hook (cool-downs of failed skills)."""

    # -- stats ------------------------------------------------------------------------------------------------------
    def stats(self) -> ArbiterStats:
        lat = sorted(self._latencies)

        def pct(q: float) -> float | None:
            if not lat:
                return None
            k = min(len(lat) - 1, max(0, int(round(q / 100.0 * (len(lat) - 1)))))
            return lat[k]

        return ArbiterStats(
            arbiter=self.kind,
            decisions=sum(self._status.values()),
            by_status=dict(self._status),
            invalid=self._status.get(ArbiterStatus.INVALID.value, 0),
            unavailable=self._status.get(ArbiterStatus.UNAVAILABLE.value, 0),
            chosen=dict(self._chosen),
            tiers=dict(self._tiers),
            unavailable_reasons=dict(self._unavailable_reasons),
            latency_p50_ms=pct(50),
            latency_p95_ms=pct(95),
            latency_max_ms=lat[-1] if lat else None,
        )

    # -- internals ---------------------------------------------------------------------------------------------------
    def _publish(self, event: Event) -> None:
        if self.bus is not None:
            self.bus.publish(event)

    def _finalise(self, draft: DecisionDraft, options: OptionSet, latency_ms: float) -> ArbiterDecision:
        call = draft.call
        status = draft.status
        if status is ArbiterStatus.OK and call is None:
            status = ArbiterStatus.NO_OPTION
        if status is not ArbiterStatus.OK:
            call = None
        rationale = draft.rationale
        if draft.tier:
            rationale = f"tier={draft.tier}" + (f"; {rationale}" if rationale else "")
        return ArbiterDecision(
            status=status,
            arbiter=self.kind,
            call=call,
            chosen=call.skill if call is not None else None,
            option_set_id=options.option_set_id,
            latency_ms=latency_ms,
            model_id=draft.model_id,
            probabilities=draft.probabilities,
            rationale=truncate(rationale) if rationale else None,
        )

    def _validated(self, decision: ArbiterDecision, draft: DecisionDraft, view: WorldView, options: OptionSet) -> ArbiterDecision:
        try:
            validate_decision(decision, options)
            if decision.call is not None and decision.call.stage_epoch != view.stage_epoch:
                raise ContractViolation("decision call carries a different stage epoch than the view")
        except ContractViolation as exc:
            answer = decision.call.skill if decision.call is not None else (draft.invalid_answer or "")
            return self._invalid(decision, options, answer, str(exc))
        if draft.status is ArbiterStatus.INVALID:
            return self._invalid(decision, options, draft.invalid_answer or "", draft.rationale or "answer not among the offered options")
        return decision

    def _invalid(self, decision: ArbiterDecision, options: OptionSet, answer: str, detail: str) -> ArbiterDecision:
        self._publish(
            ArbiterInvalidAnswer(
                arbiter=self.label,
                option_set_id=options.option_set_id,
                answer=truncate(answer, 200),
                detail=truncate(detail, 300),
            )
        )
        return decision.model_copy(
            update={
                "status": ArbiterStatus.INVALID,
                "call": None,
                "chosen": None,
                "rationale": truncate(f"rejected: {detail}"),
            }
        )

    def _record(self, decision: ArbiterDecision, draft: DecisionDraft, view: WorldView, options: OptionSet) -> None:
        self._status[decision.status.value] += 1
        self._latencies.append(decision.latency_ms)
        self.monitor.record(Layer.ARBITER, decision.latency_ms)
        if decision.chosen is not None:
            self._chosen[decision.chosen] += 1
        if draft.tier and decision.status is ArbiterStatus.OK:
            self._tiers[draft.tier] += 1
        if decision.status is ArbiterStatus.UNAVAILABLE:
            reason = draft.unavailable_reason or "unavailable"
            self._unavailable_reasons[reason] += 1
            self._publish(
                ArbiterUnavailable(
                    stamp=view.stamp,
                    arbiter=self.label,
                    reason=reason,
                    option_set_id=options.option_set_id,
                    detail=truncate(draft.rationale or "", 300),
                )
            )
        rc = RecentChoice(
            view_seq=view.seq,
            stage_epoch=view.stage_epoch,
            skill=decision.chosen,
            status=decision.status,
            call_id=decision.call.call_id if decision.call is not None else None,
            params=dict(decision.call.params) if decision.call is not None else None,
        )
        self.recent.append(rc)
        if rc.call_id is not None:
            self._by_call[rc.call_id] = rc
            while len(self._by_call) > ISSUED_CALLS_KEPT:
                self._by_call.popitem(last=False)
        self._publish(
            ArbiterDecided(
                stamp=view.stamp,
                arbiter=self.label,
                chosen=decision.chosen,
                call_id=rc.call_id,
                latency_ms=decision.latency_ms,
                status=decision.status.value,
            )
        )

    def last_choice(self, stage_epoch: int) -> RecentChoice | None:
        """The most recent OK decision within ``stage_epoch``."""
        for rc in reversed(self.recent):
            if rc.stage_epoch != stage_epoch:
                return None
            if rc.status is ArbiterStatus.OK and rc.skill is not None:
                return rc
        return None


FAILURE_STATUSES: frozenset[OutcomeStatus] = frozenset({OutcomeStatus.FAILED, OutcomeStatus.UNVERIFIED, OutcomeStatus.UNAVAILABLE})
"""Outcomes that put a skill on cool-down (preemption / cancellation are not the skill's fault)."""

FAILURE_STATUS_VALUES: frozenset[str] = frozenset(s.value for s in FAILURE_STATUSES)

ANY_PARAMS = "*"
"""Cool-down key that covers every params variant of a skill (used when a call's params are unknown)."""


def params_key(params: Mapping[str, Any]) -> str:
    """Canonical key of a params dict."""
    return json.dumps(dict(params), sort_keys=True, default=str)


class FailureCooldown:
    """Skill+params pairs skipped for ``cooldown_s`` IGT seconds after a failure.

    The research harness this follows blacklists failed options for 3 s. When a call's
    params are unknown (an outcome for a call this arbiter did not issue, or one it no
    longer remembers) every params variant of the skill is cooled down: a cool-down that
    silently never matches would re-issue the failed call at once.
    """

    def __init__(self, cooldown_s: float) -> None:
        self.cooldown_s = cooldown_s
        self._until: dict[tuple[str, str], int] = {}

    def note(self, outcome: Outcome, params: Mapping[str, Any] | None, now_tick: int) -> None:
        """Record ``outcome``; only FAILED / UNVERIFIED / UNAVAILABLE start a cool-down."""
        if outcome.status not in FAILURE_STATUSES or self.cooldown_s <= 0:
            return
        key = params_key(params) if params is not None else ANY_PARAMS
        self._until[(outcome.skill, key)] = now_tick + int(round(self.cooldown_s * TICKS_PER_SECOND))

    def active(self, skill: str, params: Mapping[str, Any] | None, now_tick: int) -> bool:
        """Whether ``skill`` with ``params`` is cooling down at IGT ``now_tick``."""
        if self._until.get((skill, ANY_PARAMS), -1) > now_tick:
            return True
        return self._until.get((skill, params_key(params or {})), -1) > now_tick

    def clear(self) -> None:
        self._until.clear()
