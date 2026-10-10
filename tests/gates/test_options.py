"""The option generator: candidates, filters, gates, scoring, and logging of every option set."""

import pytest
from pydantic import BaseModel

from rsg.core.body import BodyCapabilities, BodyKind
from rsg.core.directive import Directive, ObjectiveSpec, RiskPolicy
from rsg.core.events import EventBus, MemorySink, OptionSetOffered
from rsg.core.gates import OptionGenerator
from rsg.core.knowledge import FactBase, PhaseCard, PhaseId
from rsg.core.observation import HudState
from rsg.core.predicates import PredicateSpec
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension
from rsg.gates import ForcedOption, GatedOptionGenerator, GateRegistry, OptionScoring, StaticPhaseGuide
from rsg.gates.options import (
    FILTER_CAPABILITY,
    FILTER_CAPABILITY_UNKNOWN,
    FILTER_INVALID_PARAMS,
    FILTER_PHASE,
    FILTER_PRECONDITION,
    FILTER_PRECONDITION_UNREGISTERED,
    FILTER_UNKNOWN_SKILL,
)
from rsg.gates.testing import gate_view, make_spec, skill_registry

CORE = FactBase.load_core()


class BearingParams(BaseModel):
    bearing_deg: float


SPECS = {
    "barter": make_spec("nether.booth_barter", tags=["barter", "approach_piglins"], phases=["pearls"], milestones=["pearls.pearls_14"]),
    "build_booth": make_spec("nether.build_booth", phases=["pearls"], risk=RiskClass.SAFE),
    "hunt": make_spec("nether.enderman_cell_hunt", tags=["look_at_enderman", "melee"], phases=["pearls"], risk=RiskClass.MEDIUM),
    "bank": make_spec("survival.bank_objectives", tags=["store_irreplaceables"]),
    "eat": make_spec("survival.eat", risk=RiskClass.SAFE),
    "seal": make_spec("survival.seal_1x1", tags=["shelter_1x1"]),
    "search": make_spec("nether.search_step_out", phases=["nether_search"], params_model=BearingParams),
    "reflex": make_spec("reflex.retreat_and_eat"),
    "motor": make_spec("motor.walk_to"),
    "sword": make_spec("survival.craft_sword_iron", tags=["sword"]),
    "pillar": make_spec("survival.pillar_up", phases=["pearls"], required_capabilities=["aim_at_screen"]),
    "weird_cap": make_spec("survival.weird", phases=["pearls"], required_capabilities=["teleport"]),
    "low_hp_only": make_spec(
        "survival.retreat", phases=["pearls"], preconditions=[PredicateSpec(name="core.health_below", args={"hp": 10})]
    ),
    "unreg_pre": make_spec("survival.mystery", phases=["pearls"], preconditions=[PredicateSpec(name="nether.not_registered")]),
}
SKILLS = skill_registry(*SPECS.values())
CAPS = BodyCapabilities(kind=BodyKind.SIM, channels=frozenset(), has_frames=False, aim_at_screen=True)
GUIDE = StaticPhaseGuide(
    phase_skills={"pearls": ("nether.build_booth", "nether.booth_barter", "survival.*")},
    routes={"pearls.warped_forest_endermen": ("nether.enderman_cell_hunt",)},
)


@pytest.fixture
def env():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    gates = GateRegistry(CORE, bus=bus)
    gen = GatedOptionGenerator(gates, bus, guide=GUIDE, capabilities=CAPS)
    return gen, sink


def nether_view(**kw):
    base = dict(dimension=Dimension.NETHER, phase="pearls", detections=[], hazards=[], hud=HudState(health=20.0, hunger=20))
    base.update(kw)
    return gate_view(**base)


def directive(**kw) -> Directive:
    base = dict(model_id="test", based_on_stage_epoch=0, stage="pearls")
    base.update(kw)
    return Directive(**base)


def test_implements_the_core_protocol(env):
    gen, _ = env
    assert isinstance(gen, OptionGenerator)


def test_every_call_is_logged_even_when_empty(env):
    gen, sink = env
    a = gen.options(nether_view(), None, SKILLS)
    b = gen.options(gate_view(), None, skill_registry())
    events = sink.of(OptionSetOffered)
    assert len(events) == 2
    assert events[0].offered == a.offered_names() and events[0].view_seq == a.view_seq
    assert [tuple(r) for r in events[0].removed] == list(a.removed)
    assert events[1].offered == [] and b.offered == ()
    assert len(a.decisions) == len(gen.gates.ids())


def test_phase_card_candidates_and_filters(env):
    gen, _ = env
    os_ = gen.options(nether_view(), None, SKILLS)
    names = os_.offered_names()
    assert "nether.build_booth" in names and "survival.eat" in names
    assert "nether.enderman_cell_hunt" not in names  # route not active
    assert "reflex.retreat_and_eat" not in names and "motor.walk_to" not in names
    assert "survival.pillar_up" in names  # capability present
    removed = dict(os_.removed)
    assert removed["survival.weird"] == f"{FILTER_CAPABILITY_UNKNOWN}:teleport"
    assert removed["survival.retreat"] == f"{FILTER_PRECONDITION}:core.health_below"
    assert removed["survival.mystery"] == f"{FILTER_PRECONDITION_UNREGISTERED}:nether.not_registered"
    # gated, with the gate id as the reason
    assert ("nether.booth_barter", "gate.piglin.gold_before_view") in os_.removed
    assert ("survival.seal_1x1", "gate.shelter.geometry") in os_.removed
    assert ("survival.craft_sword_iron", "gate.weapon.no_sword") in os_.removed


def test_missing_capability_and_unknown_capabilities_source(env):
    gen, _ = env
    no_aim = GatedOptionGenerator(gen.gates, gen.bus, guide=GUIDE, capabilities=CAPS.model_copy(update={"aim_at_screen": False}))
    assert dict(no_aim.options(nether_view(), None, SKILLS).removed)["survival.pillar_up"] == f"{FILTER_CAPABILITY}:aim_at_screen"
    unknown = GatedOptionGenerator(gen.gates, gen.bus, guide=GUIDE, capabilities=lambda: None)
    assert dict(unknown.options(nether_view(), None, SKILLS).removed)["survival.pillar_up"] == f"{FILTER_CAPABILITY_UNKNOWN}:aim_at_screen"


def test_routes_from_supervisor_and_directive(env):
    gen, _ = env
    view = nether_view()
    assert "nether.enderman_cell_hunt" not in gen.options(view, None, SKILLS).offered_names()
    d = directive(objectives=(ObjectiveSpec(kind="route", target="pearls.warped_forest_endermen"),))
    os_ = gen.options(view, d, SKILLS)
    # the hunt is a candidate but no enderman is in view, so the look gate stays inactive; melee needs no lava
    assert "nether.enderman_cell_hunt" in os_.offered_names()
    os2 = gen.options(view, None, SKILLS, routes=["pearls.warped_forest_endermen"])
    assert "nether.enderman_cell_hunt" in os2.offered_names()


def test_directive_objectives_preferences_and_bias(env):
    gen, _ = env
    view = nether_view()
    base = gen.options(view, None, SKILLS)
    assert base.offered_names().index("nether.build_booth") < base.offered_names().index("survival.pillar_up")
    d = directive(
        objectives=(ObjectiveSpec(kind="skill", target="survival.bank_objectives", priority=9),),
        preferred_skills=("survival.eat",),
        option_bias={"survival.pillar_up": 1.0},
    )
    os_ = gen.options(view, d, SKILLS)
    assert os_.directive_id == d.directive_id
    names = os_.offered_names()
    scores = {o.skill: o.score for o in os_.offered}
    assert "survival.bank_objectives" not in names  # an objective cannot bypass the banking gate
    assert ("survival.bank_objectives", "gate.bank.sealed_near_respawn_only") in os_.removed
    assert scores["survival.eat"] > scores["nether.build_booth"]
    assert names.index("survival.pillar_up") < names.index("nether.build_booth")  # bias moved it up


def test_milestone_objective_bonus(env):
    gen, _ = env
    from rsg.gates import signals as S

    view = nether_view(extras={S.EXTRA_ARMOR_WORN: S.ArmorWorn(items=("minecraft:golden_boots",))})
    plain = {o.skill: o.score for o in gen.options(view, None, SKILLS).offered}
    d = directive(objectives=(ObjectiveSpec(kind="milestone", target="pearls.pearls_14"),))
    boosted = {o.skill: o.score for o in gen.options(view, d, SKILLS).offered}
    assert boosted["nether.booth_barter"] > plain["nether.booth_barter"]
    assert boosted["nether.build_booth"] == plain["nether.build_booth"]


def test_stale_directive_is_ignored_entirely(env):
    gen, _ = env
    d = directive(based_on_stage_epoch=3, preferred_skills=("survival.eat",), objectives=(ObjectiveSpec(kind="skill", target="nether.search_step_out"),))
    os_ = gen.options(nether_view(stage_epoch=4), d, SKILLS)
    assert os_.directive_id is None
    assert "nether.search_step_out" not in os_.offered_names() and all(s != "nether.search_step_out" for s, _ in os_.removed)


def test_directive_skill_outside_its_phase_is_filtered(env):
    gen, _ = env
    d = directive(objectives=(ObjectiveSpec(kind="skill", target="nether.search_step_out", params={"bearing_deg": 90}),))
    assert dict(gen.options(nether_view(), d, SKILLS).removed)["nether.search_step_out"] == FILTER_PHASE


def test_unknown_skills_are_reported(env):
    gen, _ = env
    d = directive(preferred_skills=("nether.no_such_skill",))
    os_ = gen.options(nether_view(), d, SKILLS, forced=["survival.no_such_fallback"])
    assert ("nether.no_such_skill", FILTER_UNKNOWN_SKILL) in os_.removed
    assert ("survival.no_such_fallback", FILTER_UNKNOWN_SKILL) in os_.removed


def test_forced_options_come_first_skip_the_phase_filter_but_not_the_gates(env):
    gen, _ = env
    view = nether_view()
    os_ = gen.options(
        view,
        None,
        SKILLS,
        forced=[ForcedOption(skill="nether.search_step_out", params={"bearing_deg": 45.0}, reason="deadline"), "survival.seal_1x1"],
    )
    assert os_.offered[0].skill == "nether.search_step_out"
    assert os_.offered[0].params == {"bearing_deg": 45.0}
    assert ("survival.seal_1x1", "gate.shelter.geometry") in os_.removed


def test_forced_option_with_invalid_params_is_removed_and_directive_params_are_dropped(env):
    gen, _ = env
    os_ = gen.options(nether_view(), None, SKILLS, forced=[ForcedOption(skill="nether.search_step_out", params={"bogus": 1})])
    assert ("nether.search_step_out", FILTER_INVALID_PARAMS) in os_.removed
    d = directive(objectives=(ObjectiveSpec(kind="skill", target="survival.eat", params={"bogus": 1}),))
    eat = next(o for o in gen.options(nether_view(), d, SKILLS).offered if o.skill == "survival.eat")
    assert eat.params == {}


def test_no_sword_even_when_forced_preferred_or_biased(env):
    gen, _ = env
    d = directive(preferred_skills=("survival.craft_sword_iron",), option_bias={"survival.craft_sword_iron": 1.0})
    for view in (nether_view(), gate_view(dimension=Dimension.OVERWORLD, phase="overworld_kit"), gate_view()):
        os_ = gen.options(view, d.model_copy(update={"based_on_stage_epoch": view.stage_epoch}), SKILLS, forced=["survival.craft_sword_iron"])
        assert "survival.craft_sword_iron" not in os_.offered_names()


def test_risk_policy_scoring_low_health_and_unfed_fights(env):
    gen, _ = env
    d = directive(objectives=(ObjectiveSpec(kind="route", target="pearls.warped_forest_endermen"),))
    healthy = {o.skill: o.score for o in gen.options(nether_view(), d, SKILLS).offered}
    hurt = {o.skill: o.score for o in gen.options(nether_view(hud=HudState(health=6.0, hunger=20)), d, SKILLS).offered}
    hungry = {o.skill: o.score for o in gen.options(nether_view(hud=HudState(health=20.0, hunger=12)), d, SKILLS).offered}
    w = OptionScoring()
    assert hurt["nether.enderman_cell_hunt"] == pytest.approx(healthy["nether.enderman_cell_hunt"] - w.risk_penalty[RiskClass.MEDIUM] * (w.caution_multiplier - 1))
    assert hurt["nether.build_booth"] == healthy["nether.build_booth"]  # SAFE skills carry no penalty
    assert hungry["nether.enderman_cell_hunt"] == pytest.approx(healthy["nether.enderman_cell_hunt"] - w.unfed_fight_penalty)
    assert hungry["survival.eat"] == healthy["survival.eat"]


def test_without_a_guide_skill_phases_select_candidates():
    bus = EventBus("t")
    gen = GatedOptionGenerator(GateRegistry(CORE), bus, capabilities=CAPS)
    names = gen.options(nether_view(), None, SKILLS).offered_names()
    assert "nether.build_booth" in names and "survival.eat" in names
    assert "nether.enderman_cell_hunt" in names  # phase-tagged skill, no card restricting it
    assert "nether.search_step_out" not in names and "reflex.retreat_and_eat" not in names


def test_guide_from_phase_cards():
    card = PhaseCard(
        phase_id=PhaseId.PEARLS,
        title="Pearls",
        entry="gold boots on",
        steps=("build the booth",),
        exit="14 pearls",
        allowed_skills=("nether.build_booth",),
    )
    guide = StaticPhaseGuide.from_cards([card], routes={"pearls.barter": ("nether.booth_barter",)})
    assert list(guide.allowed_skills("pearls")) == ["nether.build_booth"]
    assert list(guide.allowed_skills(None)) == []
    assert list(guide.route_skills("pearls", "pearls.barter")) == ["nether.booth_barter"]
    gen = GatedOptionGenerator(GateRegistry(CORE), EventBus("t"), guide=guide, capabilities=CAPS)
    assert gen.options(nether_view(), None, SKILLS).offered_names() == ["nether.build_booth"]


def test_offered_options_carry_summary_tags_and_scores(env):
    gen, _ = env
    os_ = gen.options(nether_view(), None, SKILLS)
    for o in os_.offered:
        spec = SKILLS.get(o.skill).spec
        assert o.summary == spec.summary and o.tags == spec.gate_tags and o.score is not None
    scores = [o.score for o in os_.offered]
    assert scores == sorted(scores, reverse=True)


def test_risk_policy_source_is_shared_with_the_gates():
    policy = RiskPolicy(min_perception_confidence=0.95)
    reg = GateRegistry(CORE, risk_policy=policy)
    assert reg.risk_policy() is policy


def test_option_generation_is_fast_enough_for_the_arbiter_cadence():
    import time

    from rsg.gates.signals import GATE_TAG_VOCABULARY

    tags = sorted(GATE_TAG_VOCABULARY)
    many = skill_registry(*[make_spec(f"nether.s{i}", tags=[tags[i % len(tags)]]) for i in range(120)])
    gen = GatedOptionGenerator(GateRegistry(CORE), EventBus("t"))
    view = nether_view()
    gen.options(view, None, many)
    t0 = time.perf_counter()
    for _ in range(10):
        gen.options(view, None, many)
    per_call_ms = (time.perf_counter() - t0) / 10 * 1000.0
    assert per_call_ms < 50.0  # arbiter budget is 250 ms for the whole decision


def test_unenforced_gates_remove_nothing(env):
    """Safety none (the user 2026-10-10: remove all safeties): gates are evaluated and logged, every skill that passed
    the filters stays offered; filters (phase, capability, preconditions) still apply."""
    gen, _ = env
    gen.enforce_gates = False
    os_ = gen.options(nether_view(), None, SKILLS)
    names = os_.offered_names()
    assert {"nether.booth_barter", "survival.seal_1x1", "survival.craft_sword_iron"} <= set(names)
    assert not [r for r in os_.removed if r[1].startswith("gate.")]
    assert dict(os_.removed)["survival.retreat"] == f"{FILTER_PRECONDITION}:core.health_below"
