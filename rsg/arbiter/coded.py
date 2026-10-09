"""CodedScheduler: the default tactic arbiter, a deterministic priority scheduler.

Tiers, first match wins (the tier is recorded in the decision rationale and the stats):

1. ``forced``: a supervisor-forced option (fallback skill, invariant action, alarm
   advisory). The option generator gives these its forced weight, so any option scoring at
   or above ``forced_score_floor`` is forced. Among them the alarm responses come first
   (the hazard reflexes: fire, lava, fall, air; then the threat response and the fights it
   hands on; then the generic back-away ``reflex.retreat_and_eat``:
   :func:`~rsg.arbiter.catalog.alarm_response_skills`), then the highest-scored one.
2. ``safety``: a coded safety rule whose trigger holds on the view, in rule order
   (on fire > creeper close > a hostile mob acting on the player (an attack-severity
   subtitle of ``alarms.yaml``) > health below the retreat threshold > hunger below the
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
from rsg.core.errors import FactNotFound, NotConfigured
from rsg.core.events import EventBus
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import FactBase
from rsg.core.latency import LatencyMonitor
from rsg.core.outcome import Outcome
from rsg.core.worldview import WorldView
from rsg.knowledge.foods import FoodTable, food_held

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
from .catalog import NEUTRAL_MOB_CLASSES, THREAT_RESPONSE_SKILLS, alarm_response_skills, attack_subtitle_keys, healing_or_shelter_skills, hostile_mob_classes, hostile_subtitle_keys, reflex_actions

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

GENERIC_REFLEXES: frozenset[str] = frozenset({"reflex.retreat_and_eat"})
"""A scripted back-away: ranked after the threat response (in a 1-wide tunnel backing away only trades hits)."""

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


SafetyTrigger = Literal["on_fire", "creeper_near", "hostile_attack", "low_health", "hungry"]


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
        id="safety.threat",
        trigger="hostile_attack",
        skills=("survival.threat_response", "survival.fight_threat", "survival.pillar_fight", "reflex.retreat_and_eat"),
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
    # covering (:meth:`CodedScheduler.decide_covering`): the coded scheduler picking in a model's place
    cover_gather_skills: tuple[str, ...] = ("overworld.gather",)  # count skills whose ``item`` / ``count`` a goal bounds
    cover_kit_skills: tuple[str, ...] = ("overworld.craft_kit",)  # kit skills whose ``items`` targets a goal bounds
    cover_margin: int = Field(2, ge=0, le=16)  # units a covering call may gather beyond the goal it covers for
    cover_tool_ladder: tuple[str, ...] = ("minecraft:wooden_pickaxe", "minecraft:stone_pickaxe")
    """Without a goal in the directive, an unbounded kit call covers for the first of these tools not held (the next
    recipe step of the early game) instead of the whole exit-gate kit (64 cobblestone)."""
    cover_max_tick_budget: int = Field(2400, ge=20)
    """A covering gather or kit call (``cover_gather_skills`` / ``cover_kit_skills``) hands control back after at most
    this (120 s IGT). Other skills keep their budget: an endgame triangulation needs ~390 s IGT, and 120 s slices of
    it time out three times in a row, the supervisor's same-call loop threshold (review 2026-10-08 [early-fixes])."""
    generic_reflex_needs_threat: bool = True  # safety rules pick reflex.retreat_and_eat only with a threat in view (threat_in_view)


@dataclass(frozen=True)
class SafetyContext:
    """What safety triggers read: the risk policy in force and the fact-derived thresholds."""

    risk: RiskPolicy
    regen_min_hunger: float | None
    creeper_cancel_blocks: float | None
    creeper_fuse_s: float | None
    no_food: bool = False  # a known inventory and the hotbar hold nothing the food table would eat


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


HOSTILE_ATTACK_FRESH_S = 1.5
"""A hostile attack line older than this is lingering (the alarm table's ``max_age_s``)."""


def _hostile_attack(view: WorldView, ctx: SafetyContext) -> bool | None:
    subs = view.subtitles.value_or_none()
    if subs is None:
        return None
    keys = attack_subtitle_keys()
    for s in subs:
        k = s.key[len("subtitles.") :] if s.key is not None and s.key.startswith("subtitles.") else s.key
        if k in keys and (s.age_s is None or s.age_s <= HOSTILE_ATTACK_FRESH_S):
            return True
    return False


THREAT_SUBTITLE_FRESH_S = 3.0
"""A hostile subtitle line at most this old is a mob that is here now (:func:`threat_in_view`)."""


def threat_in_view(view: WorldView) -> bool:
    """A hostile mob detected in view (a neutral class only when tagged ``aggro``) or a fresh hostile subtitle.

    The generic back-away (``reflex.retreat_and_eat``) needs one: low health from a fall with nothing around it
    ended ``reflex.no_threat`` every time (safety cuts 2026-10-09, 12 of 12 in 24 S1 attempts)."""
    dets = view.detections.value_or_none()
    for d in dets or ():
        cls = str(d.cls)
        if not cls.startswith("entity.minecraft."):
            continue
        name = cls.removeprefix("entity.minecraft.").split(".", 1)[0]
        if name in hostile_mob_classes() and (name not in NEUTRAL_MOB_CLASSES or "aggro" in (d.tags or ())):
            return True
    subs = view.subtitles.value_or_none()
    keys = hostile_subtitle_keys()
    for sub in subs or ():
        k = (sub.key or "").removeprefix("subtitles.")
        if k in keys and (sub.age_s is None or sub.age_s <= THREAT_SUBTITLE_FRESH_S):
            return True
    return False


def _low_health(view: WorldView, ctx: SafetyContext) -> bool | None:
    h = view.health()  # any value-carrying reading proves danger (no confidence floor)
    return None if h is None else h < ctx.risk.retreat_health_hp


def _hungry(view: WorldView, ctx: SafetyContext) -> bool | None:
    if ctx.regen_min_hunger is None:
        return None
    n = view.hunger()
    if n is None:
        return None
    # hungry with nothing to eat is not an eating trigger (C2, 2026-10-07: survival.eat picked 9x on a
    # fresh spawn with no food); the objective proceeds and food is the planner's problem
    return n < ctx.regen_min_hunger and not ctx.no_food


SAFETY_TRIGGERS: Mapping[str, Callable[[WorldView, SafetyContext], bool | None]] = {
    "on_fire": _on_fire,
    "creeper_near": _creeper_near,
    "hostile_attack": _hostile_attack,
    "low_health": _low_health,
    "hungry": _hungry,
}


def _food_table(facts: FactBase) -> FoodTable | None:
    try:
        return FoodTable.from_facts(facts)
    except (NotConfigured, FactNotFound):
        return None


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
        self._foods = _food_table(self.facts)

    def no_food(self, view: WorldView) -> bool:
        """True only when a known inventory and the hotbar show no food :class:`~rsg.knowledge.foods.FoodTable` would eat."""
        if self._foods is None:
            return False
        hud = view.hud.value_or_none()
        hunger = view.hunger()
        return food_held(hud.hotbar if hud is not None else None, view.inventory, self._foods, hunger if hunger is not None else 0) is False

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

    def decide_covering(self, view: WorldView, directive: Directive | None, options: OptionSet, *, why: str = "") -> DecisionDraft:
        """:meth:`decide_sync` for a pick made in a model's place (a takeover, a provider error's one-off pick, the
        backoff, the rest of an attempt): the call is bounded to the goal it covers for (:meth:`bound_to_goal`).

        Pre-existing bug, fixed 2026-10-08 [early-fixes] FIX-3: with the directive's gather objective on failure
        cool-down, the phase default ``overworld.craft_kit {items: null}`` ran the whole exit-gate kit (64
        cobblestone, a 600 s budget) in place of "gather 6 cobblestone"; it mined 80-99 and wore out the only
        pickaxe."""
        d = self.decide_sync(view, directive, options)
        if d.status is not ArbiterStatus.OK or d.call is None:
            return d
        return self.bound_to_goal(d, view, fresh_directive(directive, view), why=why)

    def bound_to_goal(self, d: DecisionDraft, view: WorldView, directive: Directive | None, *, why: str = "") -> DecisionDraft:
        """``d`` with its call bounded to the goal it covers for (:func:`covering_goal`): a gather's count to the
        goal plus ``cover_margin``, a kit call's targets to the goal (no goal: the next tool of
        ``cover_tool_ladder``), and a gather's or kit call's tick budget to ``cover_max_tick_budget`` (other skills
        keep theirs: the bug was the early-game kit, and a long skill cut into slices loops). Safety and forced picks
        (tiers ``forced`` / ``safety`` / ``pre_fight``) are never changed. A bounded params dict that the skill's
        params model rejects is dropped (the original params stay)."""
        call = d.call
        if call is None or d.tier in (CodedTier.FORCED, CodedTier.SAFETY, CodedTier.PRE_FIGHT):
            return d
        cfg = self.config
        goal = covering_goal(directive, view, gather_skills=cfg.cover_gather_skills, kit_skills=cfg.cover_kit_skills)
        params = dict(call.params)
        notes: list[str] = []
        if call.skill in cfg.cover_gather_skills and isinstance(params.get("item"), str) and params["item"] in goal:
            item = params["item"]
            held = _held(view, item) or 0
            cap = max(1, goal[item] + cfg.cover_margin - held)
            n = _as_int(params.get("count"), 1)
            if n > cap:
                params["count"] = cap
                notes.append(f"count {n} -> {cap} ({_short(item)} goal {goal[item]} + margin {cfg.cover_margin}, held {held})")
        elif call.skill in cfg.cover_kit_skills:
            items = params.get("items")
            if isinstance(items, Mapping) and items:
                capped = {k: min(_as_int(v, 1), goal[k] + cfg.cover_margin) if k in goal else _as_int(v, 1) for k, v in items.items()}
                if capped != {k: _as_int(v, 1) for k, v in items.items()}:
                    params["items"] = capped
                    notes.append(f"targets capped to the goal + {cfg.cover_margin}: {_items_text(capped)}")
            elif goal:
                params["items"] = dict(goal)
                notes.append(f"targets = the covered goal {_items_text(goal)} (not the whole exit-gate kit)")
            else:
                nxt = self.next_tool(view)
                if nxt is not None:
                    params["items"] = {nxt: 1}
                    notes.append(f"targets = the next tool {_short(nxt)} (no goal in the directive; not the whole exit-gate kit)")
        bounded_skill = call.skill in cfg.cover_gather_skills or call.skill in cfg.cover_kit_skills
        budget = min(call.tick_budget, cfg.cover_max_tick_budget) if bounded_skill else call.tick_budget
        if budget < call.tick_budget:
            notes.append(f"budget {call.tick_budget} -> {budget} ticks")
        if params != call.params:
            spec = self.calls.spec(call.skill)
            if spec is not None:
                try:
                    params = spec.validate_params(params)
                except (ValueError, TypeError):
                    params, notes = dict(call.params), [n for n in notes if n.startswith("budget")] + ["bounded params rejected by the skill"]
        if not notes:
            return d
        lead = f"covering for the model ({why})" if why else "covering for the model"
        bounded = call.model_copy(update={"params": params, "tick_budget": budget})
        return d.model_copy(update={"call": bounded, "rationale": f"{d.rationale or ''}; {lead}: {'; '.join(notes)}"[:400]})

    def next_tool(self, view: WorldView) -> str | None:
        """The first tool of ``cover_tool_ladder`` not held (a known inventory or the hotbar), or None (all held, or
        nothing known)."""
        for item in self.config.cover_tool_ladder:
            held = _held(view, item)
            if held is None:
                return None
            if held < 1:
                return item
        return None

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
                # alarm responses first (a reflex, then the threat response and its fights): among
                # equal forced scores the alphabetical tie-break would otherwise put survival.eat first
                hazard = [o for o in fo if o.skill in reflex_actions() and o.skill not in GENERIC_REFLEXES]
                threat = [o for o in fo if o.skill in THREAT_RESPONSE_SKILLS]
                generic = [o for o in fo if o.skill in GENERIC_REFLEXES]
                pool = hazard or threat or generic or fo
                o = best_by_score(pool, order)
                why = "alarm response" if o.skill in alarm_response_skills() else "forced option"
                sc.draft = self._pick(o, view, directive, sc, CodedTier.FORCED, f"{why} {o.skill} (score {o.score})")
                return sc

        # 2. safety
        sctx = SafetyContext(
            risk=risk,
            regen_min_hunger=self._regen_min_hunger,
            creeper_cancel_blocks=self._creeper_cancel,
            creeper_fuse_s=self._creeper_fuse,
            no_food=self.no_food(view),
        )
        now = view.clock.igt_ticks
        for rule in self.config.safety_rules:
            if not SAFETY_TRIGGERS[rule.trigger](view, sctx):
                continue
            listed = [sc.by_name[n] for n in rule.skills if n in sc.by_name]
            if self.config.generic_reflex_needs_threat and any(o.skill in GENERIC_REFLEXES for o in listed) and not threat_in_view(view):
                listed = [o for o in listed if o.skill not in GENERIC_REFLEXES]  # nothing to back away from: eat / shelter only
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
        if hunger is None or hunger >= sc.risk.pre_fight_min_hunger or self.no_food(view):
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


def covering_goal(
    directive: Directive | None,
    view: WorldView,
    *,
    gather_skills: Sequence[str] = ("overworld.gather",),
    kit_skills: Sequence[str] = ("overworld.craft_kit",),
) -> dict[str, int]:
    """The item totals the fresh ``directive``'s objectives ask for: the goal a coded pick covers for.

    A gather skill objective ``{item, count}`` asks for ``count`` more than held (the gather counts its gain); a kit
    skill objective's ``items`` and an ``item_target`` objective's ``count`` are totals. Several objectives on one
    item: the largest. No directive or no item objective: ``{}``."""
    out: dict[str, int] = {}
    if directive is None:
        return out
    for obj in directive.objectives:
        p = obj.params or {}
        if obj.kind == "skill" and obj.target in gather_skills and isinstance(p.get("item"), str):
            item = p["item"]
            want = (_held(view, item) or 0) + _as_int(p.get("count"), 1)
        elif obj.kind == "skill" and obj.target in kit_skills and isinstance(p.get("items"), Mapping):
            for k, v in p["items"].items():
                out[str(k)] = max(out.get(str(k), 0), _as_int(v, 1))
            continue
        elif obj.kind == "item_target":
            item, want = obj.target, _as_int(p.get("count"), 1)
        else:
            continue
        out[item] = max(out.get(item, 0), want)
    return out


def _held(view: WorldView, item: str) -> int | None:
    """Held count of ``item``: the larger of the verified inventory and the hotbar read (None when both unknown)."""
    led = view.inventory.count(item)
    hb: int | None = None
    hud = view.hud.value_or_none()
    if hud is not None and len(hud.hotbar) == 9 and all(s.state != "unknown" for s in hud.hotbar):
        hb = sum(s.stack.count for s in hud.hotbar if s.stack is not None and s.stack.item == item)
    if led is None and hb is None:
        return None
    return max(led or 0, hb or 0)


def _as_int(v: object, default: int) -> int:
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v)
    return default


def _short(item: str) -> str:
    return item.split(":", 1)[-1]


def _items_text(items: Mapping[str, int]) -> str:
    return ", ".join(f"{_short(k)} {v}" for k, v in items.items())


def _by_score(cands: Sequence[OfferedOption], order: Mapping[str, int]) -> list[OfferedOption]:
    return sorted(cands, key=lambda o: (-(o.score if o.score is not None else float("-inf")), order.get(o.skill, 1 << 30), o.skill))
