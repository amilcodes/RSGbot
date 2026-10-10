"""The option generator: candidates -> filters -> gates -> scored, logged OptionSet.

``GatedOptionGenerator`` implements ``rsg.core.gates.OptionGenerator``. Per call:

1. **Candidates** (each remembers why it is a candidate):
   * ``forced``: supervisor-forced skills (fallbacks, invariant actions), passed by the
     executive as ``forced=``. They skip the phase filter but NOT the gates.
   * ``phase``: the phase card's allowed skills (names or globs) from the
     :class:`PhaseGuide`; without a guide, every registered skill whose
     ``SkillSpec.phases`` names the current phase or is empty (= any phase). Namespaces in
     ``exclude_namespaces`` (reflexes and motor primitives by default) are never
     phase candidates.
   * ``route``: skills mapped to the active sub-routes (``routes=`` from the supervisor
     plus the directive's ``route`` objectives).
   * ``objective``: the fresh directive's ``skill`` objectives. A directive for another
     stage epoch is ignored entirely.
   * ``preferred``: the directive's ``preferred_skills`` only BOOST a skill that is
     already a candidate from another source (core: "must be among offered options");
     a preferred name that is not a candidate is dropped as ``filter.not_offered``.
   * ``situation``: a reflex the current reading calls for (``situational``; default:
     ``reflex.breath_avoidance`` while the HUD reads fewer than 4 air bubbles, the
     ``alarm.low_air`` threshold). In the pause tier an alarm only pauses; without this the
     arbiter had no option that surfaces a drowning player (live S1 2026-10-06: air 3 -> 1
     and 3 HP lost while forced and picked skills failed). Directives still cannot surface it.
   Namespaces in ``exclude_namespaces`` (reflexes and motor primitives, which sit below
   the skill layer and need not declare gate tags) enter ONLY as forced or situational
   options; from any other source they are dropped as ``filter.excluded_namespace``.
2. **Filters**: unknown skill, phase (``SkillSpec.phases``), required body capabilities,
   preconditions (an unregistered precondition predicate, or one that raises, removes
   the skill).
3. **Gates**: :meth:`GateRegistry.evaluate` (publishes ``GateBlocked``).
4. **Scoring**: source weight + directive ``option_bias`` + milestone-objective bonus,
   minus a risk-class penalty scaled up when health is below the risk policy's retreat
   threshold (or unknown), minus a penalty on fight-tagged skills when hunger is below
   the pre-fight minimum (or unknown). Forced options always come first.
5. Returns the ``OptionSet`` and publishes ``OptionSetOffered`` on every call, also when
   a collaborator fails: a raising phase guide, capability source or risk-policy source
   is logged (``("*", "filter.<source>_error:<Exc>")``) and replaced by its fail-closed
   default (no guide candidates, capabilities unknown, the core RiskPolicy); any other
   unexpected error yields an empty, logged OptionSet. Filter removals appear in
   ``removed`` with a ``filter.<reason>`` id beside the gate ids.

The scorer only orders; it never removes. Hard safety lives in the gates.
"""

import fnmatch
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import BodyCapabilities
from rsg.core.directive import Directive, RiskPolicy
from rsg.core.events import EventBus, OptionSetOffered
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import PhaseCard
from rsg.core.predicates import PredicateRegistry
from rsg.core.skill import RiskClass, SkillRegistry, SkillSpec
from rsg.core.worldview import WorldView

from .policy import danger_value
from .registry import GateRegistry
from .signals import COMBAT_TAGS

# --- removal reason ids ---------------------------------------------------------------------------------------

FILTER_UNKNOWN_SKILL = "filter.unknown_skill"
FILTER_PHASE = "filter.phase"
FILTER_CAPABILITY = "filter.capability"
FILTER_CAPABILITY_UNKNOWN = "filter.capability_unknown"
FILTER_PRECONDITION = "filter.precondition"
FILTER_PRECONDITION_UNREGISTERED = "filter.precondition_unregistered"
FILTER_INVALID_PARAMS = "filter.invalid_params"
FILTER_PRECONDITION_ERROR = "filter.precondition_error"
FILTER_EXCLUDED_NAMESPACE = "filter.excluded_namespace"
FILTER_NOT_OFFERED = "filter.not_offered"
FILTER_GUIDE_ERROR = "filter.guide_error"
FILTER_CAPABILITIES_ERROR = "filter.capabilities_error"
FILTER_RISK_POLICY_ERROR = "filter.risk_policy_error"
FILTER_GENERATOR_ERROR = "filter.generator_error"
ANY_SKILL = "*"
"""Pseudo skill name for removal entries that concern the whole option set (collaborator errors)."""


class OptionSource(StrEnum):
    FORCED = "forced"
    SITUATION = "situation"
    OBJECTIVE = "objective"
    PREFERRED = "preferred"
    ROUTE = "route"
    PHASE = "phase"


class ForcedOption(BaseModel):
    """A supervisor-forced candidate (fallback skill, invariant action)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    skill: str
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


# --- phase guide -----------------------------------------------------------------------------------------------


@runtime_checkable
class PhaseGuide(Protocol):
    """Where phase-card candidates come from (rsg.knowledge supplies the cards and route map)."""

    def allowed_skills(self, phase: str | None) -> Sequence[str]:
        """Skill names or glob patterns the phase card allows."""
        ...

    def route_skills(self, phase: str | None, route_id: str) -> Sequence[str]:
        """Skill names or glob patterns mapped to a sub-route id."""
        ...


@dataclass(frozen=True)
class StaticPhaseGuide:
    """A PhaseGuide over plain mappings (phase id -> skills, route id -> skills)."""

    phase_skills: Mapping[str, Sequence[str]] = field(default_factory=dict)
    routes: Mapping[str, Sequence[str]] = field(default_factory=dict)

    @classmethod
    def from_cards(cls, cards: Iterable[PhaseCard], routes: Mapping[str, Sequence[str]] | None = None) -> "StaticPhaseGuide":
        return cls({c.phase_id.value: tuple(c.allowed_skills) for c in cards}, dict(routes or {}))

    def allowed_skills(self, phase: str | None) -> Sequence[str]:
        return tuple(self.phase_skills.get(phase, ())) if phase is not None else ()

    def route_skills(self, phase: str | None, route_id: str) -> Sequence[str]:
        return tuple(self.routes.get(route_id, ()))


# --- scoring -----------------------------------------------------------------------------------------------------


class OptionScoring(BaseModel):
    """Ordering weights (design parameters, not game numbers). Scores order options; they never remove one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    forced: float = 100.0
    situation: float = 90.0  # a reflex the reading calls for: above every directive source, at the arbiters' forced floor (50) so the coded screen takes it without a model call
    objective: float = 3.0
    objective_priority_scale: float = 0.1  # x ObjectiveSpec.priority (0..10)
    preferred: float = 2.0
    route: float = 1.5
    phase: float = 1.0
    milestone_objective_bonus: float = 0.5
    bias_weight: float = 1.0
    risk_penalty: dict[RiskClass, float] = Field(
        default_factory=lambda: {RiskClass.SAFE: 0.0, RiskClass.LOW: 0.1, RiskClass.MEDIUM: 0.3, RiskClass.HIGH: 0.6}
    )
    caution_multiplier: float = Field(2.0, ge=1.0)  # health below the retreat threshold, or unknown
    unfed_fight_penalty: float = Field(0.5, ge=0.0)  # fight-tagged skill with hunger below the pre-fight minimum


@dataclass(frozen=True)
class SituationalOption:
    """A skill offered while ``when(view)`` returns a reason (``None``: not now)."""

    skill: str
    when: Callable[[WorldView], str | None]


LOW_AIR_BUBBLES = 4
"""``alarm.low_air`` trigger threshold (rsg/core/data/alarms.yaml: air_below bubbles 4)."""


def low_air(view: WorldView) -> str | None:
    """Fewer than :data:`LOW_AIR_BUBBLES` air bubbles on any HUD reading (a danger signal: low confidence counts)."""
    hud = danger_value(view.hud)
    air = getattr(hud, "air", None)
    if air is None:
        return None
    return f"air {air} < {LOW_AIR_BUBBLES}" if air < LOW_AIR_BUBBLES else None


DEFAULT_SITUATIONAL: tuple[SituationalOption, ...] = (SituationalOption("reflex.breath_avoidance", low_air),)


@dataclass
class _Candidate:
    spec: SkillSpec
    sources: set[OptionSource] = field(default_factory=set)
    params: dict[str, Any] = field(default_factory=dict)
    objective_priority: int | None = None
    forced_reason: str = ""


CapabilitySource = BodyCapabilities | Callable[[], BodyCapabilities | None] | None


class GatedOptionGenerator:
    """Implements ``rsg.core.gates.OptionGenerator`` (candidates -> filters -> gates -> score -> log)."""

    def __init__(
        self,
        gates: GateRegistry,
        bus: EventBus,
        *,
        guide: PhaseGuide | None = None,
        predicates: PredicateRegistry | None = None,
        capabilities: CapabilitySource = None,
        scoring: OptionScoring | None = None,
        exclude_namespaces: Sequence[str] = ("reflex", "motor"),
        situational: Sequence[SituationalOption] = DEFAULT_SITUATIONAL,
    ) -> None:
        self.gates = gates
        self.bus = bus
        self.guide = guide
        self.predicates = predicates if predicates is not None else gates.predicates
        self._capabilities = capabilities
        self.scoring = scoring or OptionScoring()
        self.exclude_namespaces = tuple(exclude_namespaces)
        self.situational = tuple(situational)
        self.enforce_gates = True  # False (safety none, the user 2026-10-10): gates are evaluated and logged, nothing is removed

    # -- public -------------------------------------------------------------------------------------------
    def options(
        self,
        view: WorldView,
        directive: Directive | None,
        registry: SkillRegistry,
        *,
        forced: Sequence[ForcedOption | str] = (),
        routes: Sequence[str] = (),
    ) -> OptionSet:
        fresh = directive if directive is not None and not directive.is_stale(view.stage_epoch) else None
        removed: list[tuple[str, str]] = []
        try:
            cands = self._collect(view, fresh, registry, forced, routes, removed)
            survivors = self._filter(view, cands, removed)
            ev = self.gates.evaluate(view, fresh, [c.spec for c in survivors], bus=self.bus)
            if self.enforce_gates:
                allowed = {s.name for s in ev.allowed}
                removed.extend(ev.removed)
            else:
                allowed = {c.spec.name for c in survivors}
            risk = self._risk(removed)
            offered = [self._offer(c, view, fresh, risk) for c in survivors if c.spec.name in allowed]
            offered.sort(key=lambda o: (-(o.score or 0.0), o.skill))
            option_set = OptionSet(
                view_seq=view.seq,
                stage_epoch=view.stage_epoch,
                phase=view.phase,
                offered=tuple(offered),
                removed=tuple(removed),
                decisions=ev.decisions,
                directive_id=fresh.directive_id if fresh is not None else None,
            )
        except Exception as exc:  # noqa: BLE001 - an option set is always produced and logged; offer nothing
            option_set = OptionSet(
                view_seq=view.seq,
                stage_epoch=view.stage_epoch,
                phase=view.phase,
                offered=(),
                removed=(*removed, (ANY_SKILL, f"{FILTER_GENERATOR_ERROR}:{type(exc).__name__}")),
                decisions=(),
                directive_id=fresh.directive_id if fresh is not None else None,
            )
        self.bus.publish(
            OptionSetOffered(
                stamp=view.stamp,
                view_seq=option_set.view_seq,
                stage_epoch=option_set.stage_epoch,
                offered=option_set.offered_names(),
                removed=[tuple(r) for r in option_set.removed],
                directive_id=option_set.directive_id,
            )
        )
        return option_set

    # -- candidates -----------------------------------------------------------------------------------------
    def _collect(
        self,
        view: WorldView,
        directive: Directive | None,
        registry: SkillRegistry,
        forced: Sequence[ForcedOption | str],
        routes: Sequence[str],
        removed: list[tuple[str, str]],
    ) -> list[_Candidate]:
        cands: dict[str, _Candidate] = {}
        specs = registry.specs()

        def add(name: str, source: OptionSource) -> _Candidate | None:
            if name not in registry:
                removed.append((name, FILTER_UNKNOWN_SKILL))
                return None
            if source not in (OptionSource.FORCED, OptionSource.SITUATION) and self._excluded(name):
                removed.append((name, FILTER_EXCLUDED_NAMESPACE))
                return None
            c = cands.get(name)
            if c is None:
                c = cands[name] = _Candidate(spec=registry.get(name).spec)
            c.sources.add(source)
            return c

        for f in forced:
            fo = ForcedOption(skill=f) if isinstance(f, str) else f
            c = add(fo.skill, OptionSource.FORCED)
            if c is not None:
                c.params = dict(fo.params)
                c.forced_reason = fo.reason

        for sit in self.situational:
            if sit.skill not in registry:
                continue  # a registry without the reflex (tests, sim profiles): nothing to offer
            try:
                why = sit.when(view)
            except Exception:  # noqa: BLE001 - an unreadable situation offers nothing extra
                why = None
            if why:
                c = add(sit.skill, OptionSource.SITUATION)
                if c is not None and not c.forced_reason:
                    c.forced_reason = why

        for spec in self._phase_specs(view, specs, removed):
            add(spec.name, OptionSource.PHASE)

        active_routes = list(routes)
        if directive is not None:
            active_routes += [o.target for o in directive.objectives if o.kind == "route"]
        if self.guide is not None:
            for route in dict.fromkeys(active_routes):
                try:
                    patterns = self.guide.route_skills(view.phase, route)
                except Exception as exc:  # noqa: BLE001 - a broken guide yields no route candidates
                    removed.append((ANY_SKILL, f"{FILTER_GUIDE_ERROR}:{type(exc).__name__}"))
                    continue
                for spec in _match(specs, patterns):
                    add(spec.name, OptionSource.ROUTE)

        if directive is not None:
            for o in directive.objectives:
                if o.kind != "skill":
                    continue
                c = add(o.target, OptionSource.OBJECTIVE)
                if c is not None:
                    if c.objective_priority is None or o.priority > c.objective_priority:
                        c.objective_priority = o.priority
                    if o.params and OptionSource.FORCED not in c.sources:
                        c.params = dict(o.params)
            for name in directive.preferred_skills:
                c = cands.get(name)
                if name not in registry:
                    removed.append((name, FILTER_UNKNOWN_SKILL))
                elif c is None:
                    removed.append((name, FILTER_NOT_OFFERED))  # preferred only boosts existing candidates
                else:
                    c.sources.add(OptionSource.PREFERRED)
        return list(cands.values())

    def _excluded(self, name: str) -> bool:
        return name.split(".", 1)[0] in self.exclude_namespaces

    def _phase_specs(self, view: WorldView, specs: Sequence[SkillSpec], removed: list[tuple[str, str]]) -> list[SkillSpec]:
        pool = [s for s in specs if not self._excluded(s.name)]
        if self.guide is not None:
            try:
                patterns = self.guide.allowed_skills(view.phase)
            except Exception as exc:  # noqa: BLE001 - a broken guide yields no phase candidates
                removed.append((ANY_SKILL, f"{FILTER_GUIDE_ERROR}:{type(exc).__name__}"))
                return []
            return _match(pool, patterns)
        return [s for s in pool if not s.phases or view.phase in s.phases]

    # -- filters ------------------------------------------------------------------------------------------------
    def _filter(self, view: WorldView, cands: Sequence[_Candidate], removed: list[tuple[str, str]]) -> list[_Candidate]:
        caps = self._caps(removed)
        out: list[_Candidate] = []
        for c in cands:
            reason = self._filter_reason(view, c, caps)
            if reason is None:
                reason = self._params_reason(c)
            if reason is not None:
                removed.append((c.spec.name, reason))
            else:
                out.append(c)
        return out

    def _filter_reason(self, view: WorldView, c: _Candidate, caps: BodyCapabilities | None) -> str | None:
        spec = c.spec
        if not ({OptionSource.FORCED, OptionSource.SITUATION} & c.sources) and spec.phases and view.phase not in spec.phases:
            return FILTER_PHASE
        for flag in spec.required_capabilities:
            if caps is None:
                return f"{FILTER_CAPABILITY_UNKNOWN}:{flag}"
            try:
                if not caps.has(flag):
                    return f"{FILTER_CAPABILITY}:{flag}"
            except Exception:  # noqa: BLE001 - KeyError (unknown flag) or a broken capability object
                return f"{FILTER_CAPABILITY_UNKNOWN}:{flag}"
        for pre in spec.preconditions:
            try:
                ok = self.predicates.evaluate(pre, view).effective
            except KeyError:
                return f"{FILTER_PRECONDITION_UNREGISTERED}:{pre.name}"
            except Exception:  # noqa: BLE001 - a raising precondition removes the skill
                return f"{FILTER_PRECONDITION_ERROR}:{pre.name}"
            if not ok:
                return f"{FILTER_PRECONDITION}:{pre.name}"
        return None

    @staticmethod
    def _params_reason(c: _Candidate) -> str | None:
        if not c.params:
            return None
        try:
            c.params = c.spec.validate_params(c.params)
        except Exception:  # noqa: BLE001 - ValidationError / ValueError / TypeError, or a broken params model
            if OptionSource.FORCED in c.sources:
                return FILTER_INVALID_PARAMS
            c.params = {}  # directive params that do not validate are dropped; the arbiter fills them
        return None

    def _caps(self, removed: list[tuple[str, str]]) -> BodyCapabilities | None:
        src = self._capabilities
        if src is None or isinstance(src, BodyCapabilities):
            return src
        try:
            return src()
        except Exception as exc:  # noqa: BLE001 - unknown capabilities: capability-requiring skills are removed
            removed.append((ANY_SKILL, f"{FILTER_CAPABILITIES_ERROR}:{type(exc).__name__}"))
            return None

    def _risk(self, removed: list[tuple[str, str]]) -> RiskPolicy:
        try:
            return self.gates.risk_policy()
        except Exception as exc:  # noqa: BLE001 - the gates already failed closed on the same error
            removed.append((ANY_SKILL, f"{FILTER_RISK_POLICY_ERROR}:{type(exc).__name__}"))
            return RiskPolicy()

    # -- scoring ---------------------------------------------------------------------------------------------------
    def _offer(self, c: _Candidate, view: WorldView, directive: Directive | None, risk: RiskPolicy) -> OfferedOption:
        return OfferedOption(
            skill=c.spec.name,
            summary=c.spec.summary,
            params=dict(c.params),
            score=round(self._score(c, view, directive, risk), 4),
            tags=tuple(c.spec.gate_tags),
        )

    def _score(self, c: _Candidate, view: WorldView, directive: Directive | None, risk: RiskPolicy) -> float:
        w = self.scoring
        base_by_source = {
            OptionSource.FORCED: w.forced,
            OptionSource.SITUATION: w.situation,
            OptionSource.OBJECTIVE: w.objective + w.objective_priority_scale * (c.objective_priority or 0),
            OptionSource.PREFERRED: w.preferred,
            OptionSource.ROUTE: w.route,
            OptionSource.PHASE: w.phase,
        }
        score = max(base_by_source[s] for s in c.sources)
        if directive is not None:
            score += w.bias_weight * directive.option_bias.get(c.spec.name, 0.0)
            wanted = {o.target for o in directive.objectives if o.kind == "milestone"}
            if wanted & set(c.spec.milestones):
                score += w.milestone_objective_bonus
        health = view.health(risk.min_perception_confidence)
        caution = w.caution_multiplier if health is None or health < risk.retreat_health_hp else 1.0
        score -= w.risk_penalty.get(c.spec.risk, 0.0) * caution
        if set(c.spec.gate_tags) & COMBAT_TAGS:
            hunger = view.hunger(risk.min_perception_confidence)
            if hunger is None or hunger < risk.pre_fight_min_hunger:
                score -= w.unfed_fight_penalty
        return score


def _match(specs: Sequence[SkillSpec], patterns: Sequence[str]) -> list[SkillSpec]:
    pats = tuple(patterns)
    if not pats:
        return []
    return [s for s in specs if any(fnmatch.fnmatchcase(s.name, p) for p in pats)]
