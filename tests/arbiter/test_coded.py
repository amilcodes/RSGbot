"""CodedScheduler: priority tiers, parameters, abort conditions, cool-downs, bookkeeping."""

import random

import pytest
from pydantic import BaseModel

from rsg.arbiter import ArbiterInvalidAnswer, CodedScheduler, CodedSchedulerConfig, CodedTier
from rsg.arbiter.base import CallBuilder, CallPolicy, DecisionDraft
from rsg.arbiter.testing import arbiter_view, directive, offer, option_set, registry, stub_spec
from rsg.core.arbiter import ArbiterStatus
from rsg.core.directive import ObjectiveSpec, RiskPolicy, RiskPolicyUpdate
from rsg.core.events import ArbiterDecided, EventBus, LatencyAlarm, MemorySink, NotConfiguredEncountered
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordEntry, CoordinateBookSnapshot, CoordKind
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.testing import ok
from rsg.core.units import Dimension, Vec3
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.observation import Detection, Subtitle
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.predicates import OnUnknown
from rsg.core.version import TICKS_PER_SECOND

FACTS = FactBase.load_core()


def sched(**kw) -> CodedScheduler:
    return CodedScheduler(facts=FACTS, **kw)


def tier_of(decision) -> str:
    return decision.rationale.split(";")[0].removeprefix("tier=")


# --- tiers ------------------------------------------------------------------------------------------------------


async def test_phase_default_picks_best_score_ties_by_offered_order():
    s = sched()
    os_ = option_set(offer("overworld.loot_chest", 1.0), offer("overworld.mine_iron", 2.5), offer("overworld.chop_tree", 2.5))
    d = await s.choose(arbiter_view(), None, os_)
    assert d.status is ArbiterStatus.OK and d.chosen == "overworld.mine_iron"
    assert tier_of(d) == CodedTier.PHASE_DEFAULT
    assert d.call.issued_by is Issuer.ARBITER and d.call.stage_epoch == 0 and d.option_set_id == os_.option_set_id


async def test_forced_option_beats_everything():
    s = sched()
    view = arbiter_view(health=3.0, on_fire=True)
    os_ = option_set(offer("reflex.extinguish", 1.0), offer("survival.bank_or_retrieve", 100.0), offer("overworld.mine_iron", 3.0))
    d = await s.choose(view, None, os_)
    assert d.chosen == "survival.bank_or_retrieve" and tier_of(d) == CodedTier.FORCED


@pytest.mark.parametrize(
    ("view_kw", "offered", "expected"),
    [
        ({"on_fire": True}, ["overworld.mine_iron", "reflex.extinguish", "survival.eat"], "reflex.extinguish"),
        ({"health": 6.0}, ["overworld.mine_iron", "survival.eat", "survival.seal_and_eat"], "survival.seal_and_eat"),
        ({"health": 6.0}, ["overworld.mine_iron", "survival.reinforce_shelter"], "survival.reinforce_shelter"),  # protective fallback
        ({"hunger": 17}, ["overworld.mine_iron", "survival.eat"], "survival.eat"),
        (
            {"detections": [Detection(cls="entity.minecraft.creeper", distance_est=5.0, confidence=0.9)]},
            ["overworld.mine_iron", "reflex.creeper_evade"],
            "reflex.creeper_evade",
        ),
        (
            {"subtitles": [Subtitle(text="Creeper hisses", key="entity.creeper.primed", age_s=0.5)]},
            ["overworld.mine_iron", "survival.break_line_of_sight"],
            "survival.break_line_of_sight",
        ),
    ],
)
async def test_safety_rules_fire_on_the_view(view_kw, offered, expected):
    s = sched()
    os_ = option_set(*[offer(n, 3.0 if n.startswith("overworld") else 0.5) for n in offered])
    d = await s.choose(arbiter_view(**view_kw), None, os_)
    assert d.chosen == expected and tier_of(d) == CodedTier.SAFETY


async def test_safety_does_not_fire_on_healthy_view_or_far_creeper():
    s = sched()
    far = [Detection(cls="entity.minecraft.creeper", distance_est=15.0, confidence=0.9)]
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5), offer("reflex.creeper_evade", 0.5))
    d = await s.choose(arbiter_view(hunger=18, detections=far), None, os_)
    assert d.chosen == "overworld.mine_iron"


async def test_eat_threshold_comes_from_the_fact_base():
    regen = FACTS.num("food.regen_min_hunger")
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5))
    assert (await s.choose(arbiter_view(hunger=int(regen)), None, os_)).chosen == "overworld.mine_iron"
    assert (await s.choose(arbiter_view(hunger=int(regen) - 1), None, os_)).chosen == "survival.eat"


async def test_retreat_threshold_follows_the_directive_risk_update():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5))
    view = arbiter_view(health=12.0)
    assert (await s.choose(view, None, os_)).chosen == "overworld.mine_iron"  # default retreat 10 hp
    d = directive(risk=RiskPolicyUpdate(retreat_health_hp=14.0))
    assert (await s.choose(view, d, os_)).chosen == "survival.eat"


async def test_supervisor_risk_policy_is_authoritative():
    calls = CallBuilder(risk_policy=lambda: RiskPolicy(retreat_health_hp=16.0))
    s = sched(calls=calls)
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5))
    d = directive(risk=RiskPolicyUpdate(retreat_health_hp=6.0))  # ignored: the policy in force already applied what was accepted
    assert (await s.choose(arbiter_view(health=15.0), d, os_)).chosen == "survival.eat"


async def test_unknown_hud_never_triggers_hunger_rule():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5))
    assert (await s.choose(arbiter_view(hud=False), None, os_)).chosen == "overworld.mine_iron"


async def test_directive_objectives_by_priority_then_preferred_then_bias():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.loot_chest", 1.0), offer("overworld.chop_tree", 1.0))
    d1 = directive(
        objectives=[
            ObjectiveSpec(kind="skill", target="overworld.chop_tree", priority=3),
            ObjectiveSpec(kind="skill", target="overworld.loot_chest", priority=8),
            ObjectiveSpec(kind="skill", target="overworld.not_offered", priority=10),
        ]
    )
    d = await s.choose(arbiter_view(), d1, os_)
    assert d.chosen == "overworld.loot_chest" and tier_of(d) == CodedTier.OBJECTIVE and d.call.directive_id == d1.directive_id
    d2 = directive(preferred=["overworld.not_offered", "overworld.chop_tree"])
    d = await s.choose(arbiter_view(), d2, os_)
    assert d.chosen == "overworld.chop_tree" and tier_of(d) == CodedTier.PREFERRED
    d3 = directive(bias={"overworld.loot_chest": 0.4, "overworld.chop_tree": 0.7, "overworld.mine_iron": -0.5})
    d = await s.choose(arbiter_view(), d3, os_)
    assert d.chosen == "overworld.chop_tree" and tier_of(d) == CodedTier.BIAS


async def test_directive_tiers_can_be_ablated():
    s = sched(config=CodedSchedulerConfig(use_objectives=False, use_preferred=False, use_bias=False))
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0))
    d = directive(objectives=[ObjectiveSpec(kind="skill", target="overworld.chop_tree")], preferred=["overworld.chop_tree"], bias={"overworld.chop_tree": 1.0})
    assert (await s.choose(arbiter_view(), d, os_)).chosen == "overworld.mine_iron"
    assert s.decide_sync(arbiter_view(), d, os_).call.skill == "overworld.mine_iron"


async def test_milestone_objective_uses_registry_specs():
    reg = registry(stub_spec("overworld.mine_iron", milestones=("ow.iron_8",)), stub_spec("overworld.chop_tree", milestones=("ow.logs",)))
    s = sched(calls=CallBuilder(registry=reg))
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0))
    d = await s.choose(arbiter_view(), directive(objectives=[ObjectiveSpec(kind="milestone", target="ow.logs")]), os_)
    assert d.chosen == "overworld.chop_tree"


async def test_stale_directive_is_ignored():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0), stage_epoch=2)
    stale = directive(stage_epoch=1, preferred=["overworld.chop_tree"])
    d = await s.choose(arbiter_view(stage_epoch=2), stale, os_)
    assert d.chosen == "overworld.mine_iron" and d.call.directive_id is None


async def test_safety_outranks_directive():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5))
    d = await s.choose(arbiter_view(health=4.0), directive(preferred=["overworld.mine_iron"]), os_)
    assert d.chosen == "survival.eat"


async def test_pre_fight_top_up_swaps_a_combat_pick():
    s = sched()
    os_ = option_set(offer("nether.fight_blazes", 3.0, tags=("combat", "melee")), offer("survival.eat", 0.5))
    top_up = directive(risk=RiskPolicyUpdate(pre_fight_min_hunger=20))
    assert (await s.choose(arbiter_view(hunger=20), top_up, os_)).chosen == "nether.fight_blazes"
    d = await s.choose(arbiter_view(hunger=19), top_up, os_)  # above the regen minimum, below the pre-fight minimum
    assert d.chosen == "survival.eat" and tier_of(d) == CodedTier.PRE_FIGHT
    # non-combat picks are never swapped
    calm = option_set(offer("overworld.mine_iron", 3.0), offer("survival.eat", 0.5))
    assert (await s.choose(arbiter_view(hunger=19), top_up, calm)).chosen == "overworld.mine_iron"


async def test_idle_options_only_when_nothing_else():
    s = sched()
    assert (await s.choose(arbiter_view(), None, option_set(offer("overworld.wait", 9.0), offer("overworld.mine_iron", 1.0)))).chosen == "overworld.mine_iron"
    assert (await s.choose(arbiter_view(), None, option_set(offer("overworld.wait", 9.0)))).chosen == "overworld.wait"


async def test_failed_skill_cools_down_then_returns():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0))
    v0 = arbiter_view(igt_ticks=1000)
    d = await s.choose(v0, None, os_)
    assert d.chosen == "overworld.mine_iron"
    s.record_outcome(Outcome.failed(d.call, "core.verification_failed"), v0)
    assert s.recent[-1].outcome == "failed"
    assert (await s.choose(arbiter_view(igt_ticks=1001), None, os_)).chosen == "overworld.chop_tree"
    later = 1000 + int(s.config.failure_cooldown_s * TICKS_PER_SECOND) + 1
    assert (await s.choose(arbiter_view(igt_ticks=later), None, os_)).chosen == "overworld.mine_iron"


async def test_cooldown_never_blocks_the_only_option_or_preemption():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 3.0))
    v = arbiter_view(igt_ticks=10)
    d = await s.choose(v, None, os_)
    s.record_outcome(Outcome.failed(d.call, "core.timeout"), v)
    assert (await s.choose(v, None, os_)).chosen == "overworld.mine_iron"
    os2 = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0))
    s2 = sched()
    d = await s2.choose(v, None, os2)
    s2.record_outcome(Outcome.cancelled(d.call, "core.preempted"), v)
    assert (await s2.choose(v, None, os2)).chosen == "overworld.mine_iron"


# --- params, budgets, abort conditions -------------------------------------------------------------------------------------


class IronParams(BaseModel):
    item: str = "minecraft:iron_ore"
    count: int = 1


class GotoParams(BaseModel):
    x: int
    z: int


async def test_params_from_directive_objective_and_item_target_validated_by_registry():
    reg = registry(
        stub_spec("overworld.mine", params_model=IronParams, budget=600),
        stub_spec("overworld.goto", params_model=GotoParams, budget=300),
    )
    s = sched(calls=CallBuilder(registry=reg))
    os_ = option_set(offer("overworld.mine", 3.0), offer("overworld.goto", 1.0))
    d1 = directive(objectives=[ObjectiveSpec(kind="item_target", target="minecraft:iron_ore", params={"count": 8})])
    d = await s.choose(arbiter_view(), d1, os_)
    assert d.chosen == "overworld.mine" and d.call.params == {"item": "minecraft:iron_ore", "count": 8}
    assert d.call.tick_budget == 600
    d2 = directive(objectives=[ObjectiveSpec(kind="skill", target="overworld.goto", params={"x": 10, "z": -4}, priority=9)])
    d = await s.choose(arbiter_view(), d2, os_)
    assert d.chosen == "overworld.goto" and d.call.params == {"x": 10, "z": -4} and d.call.tick_budget == 300


async def test_unresolvable_params_skip_the_option():
    reg = registry(stub_spec("overworld.goto", params_model=GotoParams), stub_spec("overworld.chop_tree"))
    s = sched(calls=CallBuilder(registry=reg))
    os_ = option_set(offer("overworld.goto", 5.0), offer("overworld.chop_tree", 1.0))
    assert (await s.choose(arbiter_view(), None, os_)).chosen == "overworld.chop_tree"
    d = await s.choose(arbiter_view(), None, option_set(offer("overworld.goto", 5.0)))
    assert d.status is ArbiterStatus.NO_OPTION and d.call is None


async def test_default_tick_budget_without_registry():
    s = sched(calls=CallBuilder(CallPolicy(default_tick_budget_s=12.5)))
    d = await s.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron")))
    assert d.call.tick_budget == int(round(12.5 * TICKS_PER_SECOND))


async def test_default_abort_conditions():
    s = sched()
    d = await s.choose(arbiter_view(health=18.0), directive(risk=RiskPolicyUpdate(retreat_health_hp=12.0)), option_set(offer("overworld.mine_iron")))
    names = {(a.name, tuple(sorted(a.args.items()))) for a in d.call.abort_conditions}
    assert ("core.health_below", (("hp", 12.0),)) in names and ("core.dead", ()) in names
    hb = next(a for a in d.call.abort_conditions if a.name == "core.health_below")
    assert hb.on_unknown is OnUnknown.FALSE
    # survival skills fix low health: no health abort on them
    d = await s.choose(arbiter_view(health=18.0), None, option_set(offer("survival.eat")))
    assert [a.name for a in d.call.abort_conditions] == ["core.dead"]


async def test_no_health_abort_when_already_below_threshold():
    s = sched()
    d = await s.choose(arbiter_view(health=5.0), None, option_set(offer("overworld.mine_iron")))
    assert [a.name for a in d.call.abort_conditions] == ["core.dead"]


async def test_health_abort_on_unknown_is_configurable():
    s = sched(calls=CallBuilder(CallPolicy(health_abort_on_unknown=True)))
    d = await s.choose(arbiter_view(hud=False), None, option_set(offer("overworld.mine_iron")))
    hb = next(a for a in d.call.abort_conditions if a.name == "core.health_below")
    assert hb.on_unknown is OnUnknown.TRUE


# --- edge cases and bookkeeping ------------------------------------------------------------------------------------------


async def test_empty_or_stale_option_set_gives_no_option():
    s = sched()
    assert (await s.choose(arbiter_view(), None, option_set())).status is ArbiterStatus.NO_OPTION
    d = await s.choose(arbiter_view(stage_epoch=3), None, option_set(offer("overworld.mine_iron"), stage_epoch=2))
    assert d.status is ArbiterStatus.NO_OPTION and "stage epoch" in d.rationale


async def test_only_offered_options_are_ever_chosen():
    rng = random.Random(7)
    pool = ["overworld.mine_iron", "overworld.chop_tree", "survival.eat", "reflex.extinguish", "overworld.wait", "survival.seal_and_eat", "nether.barter"]
    s = sched()
    for i in range(300):
        names = rng.sample(pool, rng.randint(1, len(pool)))
        os_ = option_set(*[offer(n, rng.choice([None, rng.uniform(-1, 5), 100.0])) for n in names])
        view = arbiter_view(health=rng.choice([None, 2.0, 20.0]), hunger=rng.choice([None, 5, 20]), on_fire=rng.choice([None, True, False]), seq=i + 1)
        d = await s.choose(view, directive(preferred=[rng.choice(pool)]), os_)
        assert d.status is ArbiterStatus.OK
        assert os_.contains(d.chosen) and d.call.skill == d.chosen


async def test_latency_recorded_and_events_published():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    mon = LatencyMonitor(publish=bus.publish)
    s = sched(bus=bus, monitor=mon)
    for _ in range(3):
        await s.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron")))
    assert sum(mon.histogram(Layer.ARBITER).values()) == 3
    ev = sink.of(ArbiterDecided)
    assert len(ev) == 3 and ev[0].arbiter == "coded" and ev[0].chosen == "overworld.mine_iron" and ev[0].status == "ok"
    st = s.stats()
    assert st.decisions == 3 and st.chosen == {"overworld.mine_iron": 3} and st.tiers == {CodedTier.PHASE_DEFAULT: 3}
    assert st.latency_p50_ms is not None and st.latency_p50_ms < 250.0


async def test_slow_decision_raises_latency_alarm():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    ticks = iter([0.0, 0.9])  # 900 ms
    s = CodedScheduler(facts=FACTS, bus=bus)
    s._timer = lambda: next(ticks)  # type: ignore[assignment]
    await s.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron")))
    alarms = sink.of(LatencyAlarm)
    assert alarms and alarms[0].layer == Layer.ARBITER.value


class _Rogue(CodedScheduler):
    async def _decide(self, view, directive, options):
        call = SkillCall(skill="nether.not_offered", tick_budget=20, issued_by=Issuer.ARBITER, stage_epoch=view.stage_epoch)
        return DecisionDraft(status=ArbiterStatus.OK, call=call)


class _Broken(CodedScheduler):
    async def _decide(self, view, directive, options):
        raise NotConfigured("arbiter.test", "set something")


async def test_unoffered_choice_is_rejected_and_counted():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    s = _Rogue(facts=FACTS, bus=bus)
    d = await s.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron")))
    assert d.status is ArbiterStatus.INVALID and d.call is None and d.chosen is None
    assert s.stats().invalid == 1
    inv = sink.of(ArbiterInvalidAnswer)
    assert inv and inv[0].answer == "nether.not_offered"


async def test_not_configured_inside_decide_becomes_unavailable():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    s = _Broken(facts=FACTS, bus=bus)
    d = await s.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron")))
    assert d.status is ArbiterStatus.UNAVAILABLE and d.call is None
    assert sink.of(NotConfiguredEncountered)[0].component == "arbiter.test"


async def test_coded_is_always_available():
    assert sched().availability().availability.value == "available"


class TravelParams(BaseModel):
    x: int
    y: int | None = None
    z: int
    entry_id: str | None = None


def _book(*entries):
    return CoordinateBookSnapshot(
        entries=tuple(
            CoordEntry(entry_id=eid, kind=kind, dimension=dim, pos=Vec3(*pos), confidence=0.9, provenance=Provenance.SIM, stamp=Stamp(tick=t), proposer="t")
            for eid, kind, dim, pos, t in entries
        )
    )


async def test_coordinate_book_target_fills_travel_params_from_the_digest():
    reg = registry(stub_spec("nether.travel_to", params_model=TravelParams))
    s = sched(calls=CallBuilder(registry=reg))
    book = _book(
        ("b-old", CoordKind.BASTION, Dimension.NETHER, (10.2, 70.0, -5.0), 5),
        ("b-new", CoordKind.BASTION, Dimension.NETHER, (-120.7, 64.0, 33.9), 9),
        ("b-ow", CoordKind.BASTION, Dimension.OVERWORLD, (1.0, 1.0, 1.0), 20),
    )
    view = arbiter_view(coords=book, dimension=ok(Dimension.NETHER))
    d = directive(objectives=[ObjectiveSpec(kind="explore", target="bastion")])
    dec = await s.choose(view, d, option_set(offer("nether.travel_to")))
    assert dec.call.params == {"x": -121, "y": 64, "z": 33, "entry_id": "b-new"}
    explicit = directive(objectives=[ObjectiveSpec(kind="route", target="pearls.next_source", params={"x": 5, "z": 6})])
    dec = await s.choose(view, explicit, option_set(offer("nether.travel_to")))
    assert dec.call.params["x"] == 5 and dec.call.params["z"] == 6
    # nothing known -> params unresolvable -> nothing chosen (never a fabricated target)
    dec = await s.choose(arbiter_view(), d, option_set(offer("nether.travel_to")))
    assert dec.status is ArbiterStatus.NO_OPTION


async def test_custom_fillers_extend_but_never_override():
    reg = registry(stub_spec("overworld.goto", params_model=GotoParams))
    calls = CallBuilder(registry=reg, fillers=[lambda o, v, d, f: {"x": 1, "z": 2}])
    s = sched(calls=calls)
    assert (await s.choose(arbiter_view(), None, option_set(offer("overworld.goto")))).call.params == {"x": 1, "z": 2}
    d = await s.choose(arbiter_view(), None, option_set(offer("overworld.goto", params={"x": 9, "z": 9})))
    assert d.call.params == {"x": 9, "z": 9}


# --- review fixes: safety tier, cool-downs, fights, fillers, abort exemptions ---------------------------------------------


async def test_low_health_never_falls_back_to_long_trips():
    s = sched()
    view = arbiter_view(health=6.0)
    for trip in ("survival.set_respawn", "survival.bank_objectives", "survival.bank_or_retrieve", "survival.death_recovery", "reflex.water_bucket_save"):
        d = await s.choose(view, None, option_set(offer("overworld.mine_iron", 3.0), offer(trip, 0.5)))
        assert d.chosen == "overworld.mine_iron" and tier_of(d) == CodedTier.PHASE_DEFAULT, trip


async def test_no_fight_below_the_retreat_threshold():
    s = sched()
    fight = offer("nether.attack_piglin", 5.0, tags=("attack_piglin",))
    calm = offer("nether.loot_chest", 1.0)
    d = await s.choose(arbiter_view(health=6.0), None, option_set(fight, calm))
    assert d.chosen == "nether.loot_chest"
    d = await s.choose(arbiter_view(health=6.0), directive(preferred=["nether.attack_piglin"]), option_set(fight))
    assert d.status is ArbiterStatus.NO_OPTION and "no fight" in d.rationale
    # unknown health is not proof of safety, unless configured
    assert (await s.choose(arbiter_view(hud=False), None, option_set(fight))).status is ArbiterStatus.NO_OPTION
    lax = sched(config=CodedSchedulerConfig(fight_on_unknown_health=True))
    assert (await lax.choose(arbiter_view(hud=False), None, option_set(fight))).chosen == "nether.attack_piglin"
    # healthy: the fight is fine; forced fights are the supervisor's call
    assert (await s.choose(arbiter_view(health=20.0), None, option_set(fight, calm))).chosen == "nether.attack_piglin"
    forced = offer("nether.attack_piglin", 100.0, tags=("attack_piglin",))
    assert (await s.choose(arbiter_view(health=6.0), None, option_set(forced, calm))).chosen == "nether.attack_piglin"


def test_combat_tags_match_the_gates_definition():
    from rsg.gates.signals import COMBAT_TAGS as GATES_COMBAT_TAGS

    from rsg.arbiter.coded import COMBAT_TAGS

    assert COMBAT_TAGS == GATES_COMBAT_TAGS


@pytest.mark.parametrize("tag", ["jump_attack", "deflect_fireball"])
async def test_new_combat_tags_trigger_the_pre_fight_top_up(tag):
    s = sched()
    os_ = option_set(offer("endgame.fight", 3.0, tags=(tag,)), offer("survival.eat", 0.5))
    d = await s.choose(arbiter_view(hunger=19), directive(risk=RiskPolicyUpdate(pre_fight_min_hunger=20)), os_)
    assert d.chosen == "survival.eat" and tier_of(d) == CodedTier.PRE_FIGHT


async def test_failing_eat_does_not_livelock_the_hungry_rule():
    s = sched()
    os_ = option_set(offer("overworld.mine_iron", 1.0), offer("survival.eat", 0.5))
    goal = directive(objectives=[ObjectiveSpec(kind="skill", target="overworld.mine_iron")])
    v0 = arbiter_view(hunger=17, igt_ticks=100)
    d = await s.choose(v0, goal, os_)
    assert d.chosen == "survival.eat" and tier_of(d) == CodedTier.SAFETY
    s.record_outcome(Outcome.failed(d.call, "core.verification_failed"), v0)
    for t in (101, 120, 150):
        d = await s.choose(arbiter_view(hunger=17, igt_ticks=t), goal, os_)
        assert d.chosen == "overworld.mine_iron" and tier_of(d) == CodedTier.OBJECTIVE
    later = 100 + int(s.config.failure_cooldown_s * TICKS_PER_SECOND) + 1
    assert (await s.choose(arbiter_view(hunger=17, igt_ticks=later), goal, os_)).chosen == "survival.eat"
    # the only option is still chosen while cooling down
    d = await s.choose(arbiter_view(hunger=17, igt_ticks=later), goal, option_set(offer("survival.eat")))
    s.record_outcome(Outcome.failed(d.call, "core.verification_failed"), arbiter_view(igt_ticks=later))
    assert (await s.choose(arbiter_view(hunger=17, igt_ticks=later + 1), goal, option_set(offer("survival.eat")))).chosen == "survival.eat"


ZOMBIE = (Detection(cls="entity.minecraft.zombie", yaw_offset_deg=5.0, distance_est=4.0, confidence=0.95),)  # a threat in view


async def test_urgent_rules_prefer_a_fresh_skill_but_never_give_up():
    s = sched()
    v = arbiter_view(health=4.0, igt_ticks=10, detections=ZOMBIE)
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("reflex.retreat_and_eat", 0.5), offer("survival.seal_and_eat", 0.5))
    d = await s.choose(v, None, os_)
    assert d.chosen == "reflex.retreat_and_eat"
    s.record_outcome(Outcome.failed(d.call, "core.timeout"), v)
    d = await s.choose(arbiter_view(health=4.0, igt_ticks=11, detections=ZOMBIE), None, os_)
    assert d.chosen == "survival.seal_and_eat" and tier_of(d) == CodedTier.SAFETY
    s.record_outcome(Outcome.failed(d.call, "core.timeout"), v)
    d = await s.choose(arbiter_view(health=4.0, igt_ticks=12, detections=ZOMBIE), None, os_)
    assert d.chosen == "reflex.retreat_and_eat" and "cool-down" in d.rationale  # an emergency is never skipped
    fire = sched()
    fv = arbiter_view(on_fire=True, igt_ticks=10)
    fos = option_set(offer("overworld.mine_iron", 3.0), offer("reflex.extinguish", 0.5))
    d = await fire.choose(fv, None, fos)
    fire.record_outcome(Outcome.failed(d.call, "core.timeout"), fv)
    assert (await fire.choose(arbiter_view(on_fire=True, igt_ticks=11), None, fos)).chosen == "reflex.extinguish"


async def test_pre_fight_swap_skips_a_cooling_eat():
    s = sched()
    top_up = directive(risk=RiskPolicyUpdate(pre_fight_min_hunger=20))
    os_ = option_set(offer("nether.fight_blazes", 3.0, tags=("combat",)), offer("survival.eat", 0.5))
    v = arbiter_view(hunger=19, igt_ticks=50)
    d = await s.choose(v, top_up, os_)
    assert d.chosen == "survival.eat"
    s.record_outcome(Outcome.failed(d.call, "core.verification_failed"), v)
    assert (await s.choose(arbiter_view(hunger=19, igt_ticks=51), top_up, os_)).chosen == "nether.fight_blazes"


async def test_late_outcome_still_cools_the_right_call_down():
    s = sched(history=2)
    v = arbiter_view(igt_ticks=200)
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0))
    first = await s.choose(v, None, os_)
    for i in range(12):  # many polls while the first call runs: evicted from ``recent``
        await s.choose(arbiter_view(igt_ticks=200, seq=i + 2), None, os_)
    assert all(rc.call_id != first.call.call_id for rc in s.recent)
    s.record_outcome(Outcome.failed(first.call, "core.timeout"), v)
    assert s.cooling_down("overworld.mine_iron", first.call.params, at_tick=201)
    assert (await s.choose(arbiter_view(igt_ticks=201), None, os_)).chosen == "overworld.chop_tree"


async def test_outcome_of_an_unknown_call_cools_every_variant_down():
    s = sched()
    v = arbiter_view(igt_ticks=300)
    foreign = SkillCall(skill="overworld.mine_iron", params={"n": 3}, tick_budget=20, issued_by=Issuer.SUPERVISOR, stage_epoch=0)
    s.record_outcome(Outcome.failed(foreign, "core.timeout"), v)
    assert s.cooling_down("overworld.mine_iron", {}, at_tick=301) and s.cooling_down("overworld.mine_iron", {"n": 9}, at_tick=301)
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 1.0))
    assert (await s.choose(arbiter_view(igt_ticks=301), None, os_)).chosen == "overworld.chop_tree"


@pytest.mark.parametrize("skill", ["survival.death_recovery", "survival.bank_objectives", "survival.bank_or_retrieve", "survival.set_respawn"])
async def test_long_survival_trips_keep_the_health_abort(skill):
    d = await sched().choose(arbiter_view(health=18.0), None, option_set(offer(skill)))
    assert {a.name for a in d.call.abort_conditions} == {"core.health_below", "core.dead"}


@pytest.mark.parametrize("skill", ["survival.eat", "survival.seal_and_eat", "survival.break_line_of_sight", "reflex.retreat_and_eat", "reflex.extinguish"])
async def test_healing_and_reflex_skills_are_exempt_from_the_health_abort(skill):
    d = await sched().choose(arbiter_view(health=18.0), None, option_set(offer(skill)))
    assert [a.name for a in d.call.abort_conditions] == ["core.dead"]


class EatParams(BaseModel):
    item: str | None = None


class RetreatParams(BaseModel):
    x: int | None = None
    z: int | None = None


class LootParams(BaseModel):
    item: str | None = None
    count: int | None = None


async def test_objective_fillers_never_touch_safety_skills():
    reg = registry(stub_spec("survival.eat", params_model=EatParams), stub_spec("reflex.retreat_and_eat", params_model=RetreatParams))
    s = sched(calls=CallBuilder(registry=reg))
    pearls = directive(objectives=[ObjectiveSpec(kind="item_target", target="minecraft:ender_pearl", params={"count": 12})], preferred=["survival.eat"])
    d = await s.choose(arbiter_view(hunger=10), pearls, option_set(offer("survival.eat")))
    assert d.chosen == "survival.eat" and d.call.params == {"item": None}
    book = _book(("b1", CoordKind.BASTION, Dimension.NETHER, (300.0, 70.0, 300.0), 5))
    view = arbiter_view(health=4.0, coords=book, dimension=ok(Dimension.NETHER))
    explore = directive(objectives=[ObjectiveSpec(kind="explore", target="bastion")])
    d = await s.choose(view, explore, option_set(offer("reflex.retreat_and_eat")))
    assert d.chosen == "reflex.retreat_and_eat" and d.call.params == {"x": None, "z": None}


async def test_objective_fillers_only_reach_tied_skills():
    reg = registry(stub_spec("overworld.loot_chest", params_model=LootParams), stub_spec("overworld.mine_iron", params_model=LootParams))
    s = sched(calls=CallBuilder(registry=reg))
    obj = ObjectiveSpec(kind="item_target", target="minecraft:obsidian", params={"count": 10})
    d = await s.choose(arbiter_view(), directive(objectives=[obj]), option_set(offer("overworld.loot_chest")))
    assert d.call.params == {"item": None, "count": None}  # not in the filler scope, not named by the directive
    d = await s.choose(arbiter_view(), directive(objectives=[obj], preferred=["overworld.loot_chest"]), option_set(offer("overworld.loot_chest")))
    assert d.call.params == {"item": "minecraft:obsidian", "count": 10}  # the planner tied it to its objectives
    d = await s.choose(arbiter_view(), directive(objectives=[obj]), option_set(offer("overworld.mine_iron")))
    assert d.call.params == {"item": "minecraft:obsidian", "count": 10}  # in the default scope (*.mine_*)


async def test_coordinate_targets_fail_closed_on_unknown_or_wrong_dimension():
    reg = registry(stub_spec("nether.travel_to", params_model=TravelParams))
    s = sched(calls=CallBuilder(registry=reg))
    book = _book(("p-ow", CoordKind.BASTION, Dimension.OVERWORLD, (800.0, 70.0, 800.0), 50), ("b-n", CoordKind.BASTION, Dimension.NETHER, (100.0, 70.0, 100.0), 5))
    explore = directive(objectives=[ObjectiveSpec(kind="explore", target="bastion")])
    unknown_dim = arbiter_view(coords=book)  # dimension reading unavailable
    d = await s.choose(unknown_dim, explore, option_set(offer("nether.travel_to")))
    assert d.status is ArbiterStatus.NO_OPTION and d.call is None
    in_ow = arbiter_view(coords=book, dimension=ok(Dimension.OVERWORLD))  # nether skill, overworld view
    assert (await s.choose(in_ow, explore, option_set(offer("nether.travel_to")))).status is ArbiterStatus.NO_OPTION
    in_nether = arbiter_view(coords=book, dimension=ok(Dimension.NETHER))
    assert (await s.choose(in_nether, explore, option_set(offer("nether.travel_to")))).call.params["entry_id"] == "b-n"
