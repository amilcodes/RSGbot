"""CodedScheduler: the default tactic arbiter, a deterministic priority scheduler.

Tiers, first match wins (the tier is recorded in the decision rationale and the stats):

1. ``forced``: a supervisor-forced option (fallback skill, invariant action). The
   option generator gives these its forced weight, so any option scoring at or above
   ``forced_score_floor`` is forced; the highest-scored one is chosen.
2. ``safety``: a coded safety rule whose trigger holds on the view, in rule order
   (on fire > creeper close > health below the retreat threshold > hunger below the
   regeneration minimum). The first offered skill from the rule's preference list is
   chosen; the low-health rule then falls back to any offered healing or shelter skill
   (:data:`~rsg.arbiter.catalog.HEALING_OR_SHELTER_SKILLS`), never to banking, respawn or
   corpse-run trips. Thresholds come from the risk policy in force and the fact base.
   A skill on failure cool-down is passed over for another skill of the same rule; the
   non-urgent ``hungry`` rule is skipped entirely while all its skills are cooling down,
   the urgent rules (fire, creeper, low health) still fall back to a cooled-down skill.
3. ``objective``: the fresh directive's objectives by priority (``skill`` objectives by
   name, ``milestone`` objectives through ``SkillSpec.milestones`` when a registry is
   available), then ``preferred``: the directive's preferred skills in order, then
   ``bias``: positive ``option_bias`` entries, strongest first.
4. ``phase_default``: the option generator's best score (ties: offered order).

Discretionary tiers (3-4) never fight below the retreat threshold (combat-tagged options
are removed while health is below ``RiskPolicy.retreat_health_hp``, and while health is
unknown unless ``fight_on_unknown_health``; with only fights left the answer is
NO_OPTION), skip skills on failure cool-down and idle skills (``*.wait``) when anything
else is offered, and the pre-fight rule swaps a combat pick for ``survival.eat`` when
hunger is below the risk policy's pre-fight minimum ("top up before any fight").

Tiers 1-2 and those filters form :meth:`CodedScheduler.screen`, which the decision-model
and random arbiters reuse as their safety-first pre-filter. Every choice is an offered
option; parameters, tick budget and the default abort conditions come from the shared
:class:`~rsg.arbiter.base.CallBuilder`.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.arbiter import ArbiterKind, ArbiterStatus
from rsg.core.availability import Availability, HealthReport
from rsg.core.directive import Directive, RiskPolicy
from rsg.core.errors import FactNotFound
from rsg.core.events import EventBus
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import FactBase
from rsg.core.latency import LatencyMonitor
from rsg.core.outcome import Outcome
from rsg.core.worldview import WorldView

from .base import (
    BaseArbiter,
    CallBuilder,
    DecisionDraft,
    FailureCooldown,
    best_by_score,
    fresh_directive,
    is_forced,
    matches_any,
    option_index,
)
from .catalog import healing_or_shelter_skills

COMBAT_TAGS: frozenset[str] = frozenset(
    {
        "melee",
        "combat",
        "attack_piglin",
        "melee_wither_skeleton",
        "fight_blaze_open",
        "attack_golem",
        "attack_dragon",
        "melee_crystal",
        "jump_attack",
        "deflect_fireball",
    }
)
"""Gate tags (docs/MODULES.md vocabulary) that mean "this skill fights".

Must equal ``rsg.gates.signals.COMBAT_TAGS`` (the arbiter may not import rsg.gates; a core
change request asks for one shared definition, and a test keeps the two in step)."""

CREEPER_DETECTION_PREFIX = "entity.minecraft.creeper"
CREEPER_PRIMED_SUBTITLE = "entity.creeper.primed"


class CodedTier(StrEnum):
    """Which tier produced a coded decision (recorded in the rationale and in ``ArbiterStats.tiers``)."""

    FORCED = "forced"
    SAFETY = "safety"
    OBJECTIVE = "objective"
    PREFERRED = "preferred"
    BIAS = "bias"
    PHASE_DEFAULT = "phase_default"
    PRE_FIGHT = "pre_fight"


SafetyTrigger = Literal["on_fire", "creeper_near", "low_health", "hungry"]


class SafetyRule(BaseModel):
    """When ``trigger`` holds, choose the first offered skill of ``skills``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    trigger: SafetyTrigger
    skills: tuple[str, ...]
    any_protective: bool = False  # after the list, fall back to any offered healing / shelter skill (catalog.HEALING_OR_SHELTER_SKILLS)
    respect_cooldown: bool = True  # False for emergencies: a cooled-down skill is still chosen when nothing else of the rule is offered


DEFAULT_SAFETY_RULES: tuple[SafetyRule, ...] = (
    SafetyRule(id="safety.extinguish", trigger="on_fire", skills=("reflex.extinguish",), respect_cooldown=False),
    SafetyRule(
        id="safety.creeper",
        trigger="creeper_near",
        skills=("reflex.creeper_evade", "survival.break_line_of_sight", "reflex.break_line_of_sight"),
        respect_cooldown=False,
    ),
    SafetyRule(
        id="safety.low_health",
        trigger="low_health",
        skills=(
            "reflex.retreat_and_eat",
            "survival.seal_and_eat",
            "survival.eat",
            "survival.break_line_of_sight",
            "reflex.break_line_of_sight",
            "survival.sleep_or_seal_in",
        ),
        any_protective=True,
        respect_cooldown=False,
    ),
    SafetyRule(id="safety.eat", trigger="hungry", skills=("survival.eat", "survival.seal_and_eat")),
)


class CodedSchedulerConfig(BaseModel):
    """Scheduler design parameters (game numbers come from facts and the risk policy)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    forced_score_floor: float = 50.0  # rsg.gates OptionScoring.forced is 100; penalties never reach 50
    safety_rules: tuple[SafetyRule, ...] = DEFAULT_SAFETY_RULES
    pre_fight_skills: tuple[str, ...] = ("survival.eat",)
    idle_skills: tuple[str, ...] = ("*.wait", "*.wait_*", "*.idle")
    failure_cooldown_s: float = Field(3.0, ge=0.0)  # IGT seconds a failed skill+params is skipped (when alternatives exist)
    combat_tags: frozenset[str] = COMBAT_TAGS
    no_fight_below_retreat: bool = True  # playbook: retreat & eat below the retreat threshold, never fight there
    fight_on_unknown_health: bool = False  # unknown health is not proof of safety: no discretionary fight
    use_objectives: bool = True
    use_preferred: bool = True
    use_bias: bool = True


@dataclass(frozen=True)
class SafetyContext:
    """What safety triggers read: the risk policy in force and the fact-derived thresholds."""

    risk: RiskPolicy
    regen_min_hunger: float | None
    creeper_cancel_blocks: float | None
    creeper_fuse_s: float | None


def _on_fire(view: WorldView, ctx: SafetyContext) -> bool | None:
    hud = view.hud.value_or_none()
    if hud is None:
        return None
    return bool(hud.on_fire) or bool(hud.in_lava_overlay)


def _creeper_near(view: WorldView, ctx: SafetyContext) -> bool | None:
    limit = ctx.risk.creeper_retreat_blocks
    if ctx.creeper_cancel_blocks is not None:
        limit = max(limit, ctx.creeper_cancel_blocks)
    dets = view.detections.value_or_none()
    near = None
    if dets is not None:
        near = any(d.cls.startswith(CREEPER_DETECTION_PREFIX) and d.distance_est is not None and d.distance_est <= limit for d in dets)
    hiss = view.subtitle_seen(CREEPER_PRIMED_SUBTITLE, ctx.creeper_fuse_s)
    if near or hiss:
        return True
    if near is None and hiss is None:
        return None
    return False


def _low_health(view: WorldView, ctx: SafetyContext) -> bool | None:
    h = view.health()  # any value-carrying reading proves danger (no confidence floor)
    return None if h is None else h < ctx.risk.retreat_health_hp


def _hungry(view: WorldView, ctx: SafetyContext) -> bool | None:
    if ctx.regen_min_hunger is None:
        return None
    n = view.hunger()
    return None if n is None else n < ctx.regen_min_hunger


SAFETY_TRIGGERS: Mapping[str, Callable[[WorldView, SafetyContext], bool | None]] = {
    "on_fire": _on_fire,
    "creeper_near": _creeper_near,
    "low_health": _low_health,
    "hungry": _hungry,
}


def _fact_num(facts: FactBase, fact_id: str, key: str | None = None) -> float | None:
    try:
        v = facts.value(fact_id).value
    except FactNotFound:
        return None
    if key is not None:
        v = v.get(key) if isinstance(v, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


@dataclass
class Screened:
    """What :meth:`CodedScheduler.screen` leaves for a discretionary chooser.

    ``draft`` set: the screen already decided (forced option, safety rule, or NO_OPTION) and
    the chooser must return it unchanged. Otherwise ``pool`` holds the discretionary
    candidates (non-empty, offered, params resolved, fights below the retreat threshold
    removed and, with hygiene, cooled-down and idle options removed while others remain).
    """

    draft: DecisionDraft | None
    pool: list[OfferedOption] = field(default_factory=list)
    params: dict[str, dict] = field(default_factory=dict)
    order: dict[str, int] = field(default_factory=dict)
    by_name: dict[str, OfferedOption] = field(default_factory=dict)
    risk: RiskPolicy = field(default_factory=RiskPolicy)


class CodedScheduler(BaseArbiter):
    """Deterministic priority scheduler (default arbiter and the fallback for every other one)."""

    kind = ArbiterKind.CODED

    def __init__(
        self,
        config: CodedSchedulerConfig | None = None,
        *,
        facts: FactBase | None = None,
        calls: CallBuilder | None = None,
        bus: EventBus | None = None,
        monitor: LatencyMonitor | None = None,
        history: int = 8,
    ) -> None:
        super().__init__(bus=bus, monitor=monitor, calls=calls, history=history)
        self.config = config or CodedSchedulerConfig()
        self.facts = facts if facts is not None else FactBase.load_core()
        self._regen_min_hunger = _fact_num(self.facts, "food.regen_min_hunger")
        self._creeper_cancel = _fact_num(self.facts, "creeper.fuse", "cancel_blocks")
        self._creeper_fuse = _fact_num(self.facts, "creeper.fuse", "fuse_s")
        self.cooldown = FailureCooldown(self.config.failure_cooldown_s)
        self._protective = healing_or_shelter_skills()

    def availability(self) -> HealthReport:
        return HealthReport(component="arbiter.coded", availability=Availability.AVAILABLE, detail="coded priority scheduler")

    # -- decision -----------------------------------------------------------------------------------------------
    async def _decide(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        return self.decide_sync(view, directive, options)

    def decide_sync(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        """The pure scheduling function (no events, no timing). A stale directive is ignored."""
        directive = fresh_directive(directive, view)
        sc = self.screen(view, directive, options)
        if sc.draft is not None:
            return sc.draft
        chosen = self._directive_pick(directive, sc.pool, sc.order)
        if chosen is None:
            o = best_by_score(sc.pool, sc.order)
            chosen = (o, CodedTier.PHASE_DEFAULT, f"best score {o.score}")
        o, tier, why = chosen
        swap = self.pre_fight_swap(view, o, sc)
        if swap is not None:
            return self._pick(swap, view, directive, sc, CodedTier.PRE_FIGHT, f"top up before {o.skill} (hunger below {sc.risk.pre_fight_min_hunger})")
        return self._pick(o, view, directive, sc, tier, why)

    def screen(
        self,
        view: WorldView,
        directive: Directive | None,
        options: OptionSet,
        *,
        forced: bool = True,
        hygiene: bool = True,
    ) -> Screened:
        """Tiers 1-2 plus the discretionary filters (shared with the model and random arbiters).

        ``directive`` must already be fresh. ``forced=False`` skips the forced tier (an
        ablation that ignores supervisor forcing); ``hygiene=False`` keeps cooled-down and
        idle options in the pool (the random baseline stays uniform over them).
        """
        order = option_index(options)
        params: dict[str, dict] = {}
        resolvable: list[OfferedOption] = []
        unresolved: list[str] = []
        for o in options.offered:
            if o.skill in params:
                continue
            p = self.calls.resolve_params(o, directive, view)
            if p is None:
                unresolved.append(o.skill)
                continue
            params[o.skill] = p
            resolvable.append(o)
        risk = self.calls.risk(directive)
        if not resolvable:
            return Screened(
                draft=DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale=f"no option has resolvable params ({', '.join(unresolved)})"),
                risk=risk,
            )
        sc = Screened(draft=None, params=params, order=order, by_name={o.skill: o for o in resolvable}, risk=risk)

        # 1. forced
        if forced:
            fo = [o for o in resolvable if is_forced(o, self.config.forced_score_floor)]
            if fo:
                o = best_by_score(fo, order)
                sc.draft = self._pick(o, view, directive, sc, CodedTier.FORCED, f"forced option {o.skill} (score {o.score})")
                return sc

        # 2. safety
        sctx = SafetyContext(
            risk=risk,
            regen_min_hunger=self._regen_min_hunger,
            creeper_cancel_blocks=self._creeper_cancel,
            creeper_fuse_s=self._creeper_fuse,
        )
        now = view.clock.igt_ticks
        for rule in self.config.safety_rules:
            if not SAFETY_TRIGGERS[rule.trigger](view, sctx):
                continue
            listed = [sc.by_name[n] for n in rule.skills if n in sc.by_name]
            extra: list[OfferedOption] = []
            if rule.any_protective:
                extra = _by_score([o for o in resolvable if o.skill in self._protective and o.skill not in rule.skills], order)
            candidates = listed + extra
            if not candidates:
                continue
            fresh = [o for o in candidates if not self._cooling(o, params, now)]
            if fresh:
                o, note = fresh[0], ""
            elif not rule.respect_cooldown:
                o, note = candidates[0], "; every option of the rule is on failure cool-down"
            else:
                continue  # non-urgent rule whose skills keep failing: let the objective proceed
            fallback = " (protective fallback)" if o.skill not in rule.skills else ""
            sc.draft = self._pick(o, view, directive, sc, CodedTier.SAFETY, f"{rule.id}: {rule.trigger}{fallback}{note}")
            return sc

        # discretionary filters
        pool = list(resolvable)
        if self._no_fight(view, sctx):
            calm = [o for o in pool if not self.is_combat(o)]
            if not calm:
                sc.draft = DecisionDraft(
                    status=ArbiterStatus.NO_OPTION,
                    rationale=f"no fight below retreat_health_hp {risk.retreat_health_hp} (or with health unknown); only combat options offered",
                )
                return sc
            pool = calm
        if hygiene:
            pool = [o for o in pool if not self._cooling(o, params, now)] or pool
            pool = [o for o in pool if not matches_any(o.skill, self.config.idle_skills)] or pool
        sc.pool = pool
        return sc

    def is_combat(self, option: OfferedOption) -> bool:
        """Whether ``option`` is a fight (its gate tags intersect ``config.combat_tags``)."""
        return bool(set(option.tags) & self.config.combat_tags)

    def _no_fight(self, view: WorldView, sctx: SafetyContext) -> bool:
        if not self.config.no_fight_below_retreat:
            return False
        low = _low_health(view, sctx)
        if low is None:
            return not self.config.fight_on_unknown_health
        return low

    def _cooling(self, o: OfferedOption, params: Mapping[str, dict], now: int) -> bool:
        return self.cooldown.active(o.skill, params.get(o.skill), now)

    def _pick(self, o: OfferedOption, view: WorldView, directive: Directive | None, sc: Screened, tier: str, why: str) -> DecisionDraft:
        call = self.calls.build(o, view, directive, sc.params[o.skill])
        return DecisionDraft(status=ArbiterStatus.OK, call=call, tier=tier, rationale=why)

    def pick_from(self, o: OfferedOption, view: WorldView, directive: Directive | None, sc: Screened, *, tier: str, why: str) -> DecisionDraft:
        """Build the decision for a pool option chosen by another arbiter over this screen."""
        return self._pick(o, view, directive, sc, tier, why)

    def _directive_pick(
        self, directive: Directive | None, pool: Sequence[OfferedOption], order: Mapping[str, int]
    ) -> tuple[OfferedOption, str, str] | None:
        if directive is None:
            return None
        names = {o.skill: o for o in pool}
        cfg = self.config
        if cfg.use_objectives:
            ranked = sorted(enumerate(directive.objectives), key=lambda t: (-t[1].priority, t[0]))
            for _, obj in ranked:
                if obj.kind == "skill" and obj.target in names:
                    return names[obj.target], CodedTier.OBJECTIVE, f"objective {obj.target} (priority {obj.priority})"
                if obj.kind == "milestone":
                    hits = [o for o in pool if (spec := self.calls.spec(o.skill)) is not None and obj.target in spec.milestones]
                    if hits:
                        o = best_by_score(hits, dict(order))
                        return o, CodedTier.OBJECTIVE, f"milestone objective {obj.target} via {o.skill}"
        if cfg.use_preferred:
            for name in directive.preferred_skills:
                if name in names:
                    return names[name], CodedTier.PREFERRED, f"preferred by directive {directive.directive_id}"
        if cfg.use_bias:
            pos = [(b, n) for n, b in directive.option_bias.items() if b > 0 and n in names]
            if pos:
                pos.sort(key=lambda t: (-t[0], order.get(t[1], 1 << 30), t[1]))
                b, n = pos[0]
                return names[n], CodedTier.BIAS, f"option bias {b:+.2f}"
        return None

    def pre_fight_swap(self, view: WorldView, o: OfferedOption, sc: Screened) -> OfferedOption | None:
        """``survival.eat`` (offered, not cooling down) instead of a fight while hunger is below the pre-fight minimum."""
        if not self.is_combat(o):
            return None
        hunger = view.hunger()
        if hunger is None or hunger >= sc.risk.pre_fight_min_hunger:
            return None
        now = view.clock.igt_ticks
        for name in self.config.pre_fight_skills:
            cand = sc.by_name.get(name)
            if cand is not None and name != o.skill and not self._cooling(cand, sc.params, now):
                return cand
        return None

    # -- outcomes --------------------------------------------------------------------------------------------------
    def _on_outcome(self, outcome: Outcome, view: WorldView | None) -> None:
        self.note_outcome(outcome, self.issued_params(outcome.call_id), view)

    def note_outcome(self, outcome: Outcome, params: Mapping | None, view: WorldView | None) -> None:
        """Feed the failure cool-down (``params=None``: unknown, so every variant of the skill cools down).

        Arbiters that use this scheduler as their pre-filter call it with the params of
        the call they issued.
        """
        now = view.clock.igt_ticks if view is not None else 0
        self.cooldown.note(outcome, params, now)

    def cooling_down(self, skill: str, params: Mapping | None = None, *, at_tick: int) -> bool:
        """Whether ``skill`` (with ``params``) is on failure cool-down at IGT ``at_tick``."""
        return self.cooldown.active(skill, dict(params or {}), at_tick)


def _by_score(cands: Sequence[OfferedOption], order: Mapping[str, int]) -> list[OfferedOption]:
    return sorted(cands, key=lambda o: (-(o.score if o.score is not None else float("-inf")), order.get(o.skill, 1 << 30), o.skill))
