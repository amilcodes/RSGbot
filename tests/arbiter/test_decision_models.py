"""JevArbiter / OpenJevArbiter: fail closed when unconfigured; with mocked HTTP: offered-only, invalid counted,
UNAVAILABLE on transport failure, never at the motor base, flip damping, health and probe."""

import os

import httpx
import pytest

from rsg.arbiter import ArbiterInvalidAnswer, ArbiterUnavailable, DecisionModelConfig, JevArbiter, OpenJevArbiter
from rsg.arbiter.testing import MockDecisionServer, arbiter_view, directive, offer, option_set
from rsg.core.arbiter import ArbiterKind, ArbiterStatus
from rsg.core.availability import PLACEHOLDER_REGISTRY, Availability
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden
from rsg.core.events import ArbiterDecided, EventBus, MemorySink
from rsg.core.latency import Layer
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.testing import sim_ruleset
from rsg.core.directive import RiskPolicyUpdate
from rsg.core.outcome import Outcome
from rsg.arbiter import TextStateConfig, TextStateRenderer

KEY_ENV = {"TYPESAFE_API_KEY": "sk-test"}


def jev_settings(endpoint: str | None = "https://openrouter.ai", model: str | None = None) -> Settings:
    s = Settings()
    s.models.jev_endpoint = endpoint
    s.models.jev_model = model
    return s


def make_jev(srv: MockDecisionServer, bus: EventBus | None = None, **kw) -> JevArbiter:
    return JevArbiter.from_settings(jev_settings(), sim_ruleset(), bus, env=KEY_ENV, transport=srv.transport(), **kw)


def three():
    return option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0), offer("survival.eat", 1.0))


# --- fail closed ----------------------------------------------------------------------------------------------------------


def test_placeholders_are_registered():
    names = {i.qualname.rsplit(".", 1)[-1]: i for i in PLACEHOLDER_REGISTRY.values()}
    assert names["JevArbiter"].component == "arbiter.jev" and names["JevArbiter"].untested
    assert names["OpenJevArbiter"].component == "arbiter.openjev"


def test_jev_not_configured_without_endpoint_or_key():
    with pytest.raises(NotConfigured) as e1:
        JevArbiter.from_settings(jev_settings(endpoint=None), sim_ruleset(), env=KEY_ENV)
    assert e1.value.config_key == "models.jev_endpoint"
    with pytest.raises(NotConfigured) as e2:
        JevArbiter.from_settings(jev_settings(), sim_ruleset(), env={})
    assert e2.value.env_var == "TYPESAFE_API_KEY"
    with pytest.raises(NotConfigured):  # TypeSafe's own API needs the full URL; we never invent a path
        JevArbiter.from_settings(jev_settings(endpoint="https://api.typesafe.ai"), sim_ruleset(), env=KEY_ENV)


def test_openjev_not_configured_without_base_url():
    with pytest.raises(NotConfigured) as ei:
        OpenJevArbiter.from_settings(Settings(), sim_ruleset())
    assert ei.value.config_key == "models.openjev_base_url"


def test_llm_channel_must_be_granted():
    evaluator = Ruleset.for_mode(RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR, tier=TimingTier.PAUSE)
    with pytest.raises(PrivilegedChannelForbidden):
        JevArbiter.from_settings(jev_settings(), evaluator, env=KEY_ENV)


def test_timeouts_follow_the_tier():
    srv = MockDecisionServer()
    pause = make_jev(srv)
    rt = JevArbiter.from_settings(jev_settings(), sim_ruleset(TimingTier.REALTIME), env=KEY_ENV, transport=srv.transport())
    assert pause.client.timeout_s == 2.0
    assert rt.client.timeout_s == Settings().latency.get(Layer.ARBITER).alarm_ms / 1000.0


# --- decisions over mocked HTTP --------------------------------------------------------------------------------------------


async def test_jev_decision_maps_answer_back_to_the_offered_option():
    srv = MockDecisionServer(choice="a1", probabilities={"a0": 0.3, "a1": 0.6, "a2": 0.1})
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    arb = make_jev(srv, bus)
    os_ = three()
    d = await arb.choose(arbiter_view(), None, os_)
    assert d.status is ArbiterStatus.OK and d.arbiter is ArbiterKind.JEV_HOSTED
    assert d.chosen == "overworld.chop_tree" and os_.contains(d.chosen)
    assert d.probabilities == {"overworld.mine_iron": 0.3, "overworld.chop_tree": 0.6, "survival.eat": 0.1}
    assert d.model_id == "typesafe/jev-1.13" and d.latency_ms > 0
    body = srv.bodies[0]
    crit = body["questions"]["action"]["criteria"]
    assert list(crit) == ["a0", "a1", "a2"] and "overworld.mine_iron" in crit["a0"]  # highest score first
    assert body["state"].startswith("## RULES") and "## NOW" in body["state"]
    assert sink.of(ArbiterDecided)[0].arbiter == "jev_hosted"
    assert sum(arb.monitor.histogram(Layer.ARBITER).values()) == 1
    assert arb.model_calls == 1


async def test_invalid_answer_is_rejected_and_counted():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    arb = make_jev(MockDecisionServer(choice="a9"), bus)
    d = await arb.choose(arbiter_view(), None, three())
    assert d.status is ArbiterStatus.INVALID and d.call is None and d.chosen is None
    assert arb.stats().invalid == 1 and sink.of(ArbiterInvalidAnswer)[0].answer == "a9"


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_transport_failure_is_unavailable_and_degrades_health(status):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    srv = MockDecisionServer(responder=lambda body: httpx.Response(status, json={}))
    arb = make_jev(srv, bus)
    assert arb.availability().availability is Availability.UNTESTED
    d = await arb.choose(arbiter_view(), None, three())
    assert d.status is ArbiterStatus.UNAVAILABLE and d.call is None
    assert sink.of(ArbiterUnavailable)[0].reason in ("auth", "rate_limited", "server_error")
    assert arb.availability().availability is Availability.DEGRADED
    for _ in range(2):
        await arb.choose(arbiter_view(), None, three())
    assert arb.availability().availability is Availability.UNAVAILABLE
    srv.responder = None
    assert (await arb.choose(arbiter_view(), None, three())).status is ArbiterStatus.OK
    assert arb.availability().availability is Availability.UNTESTED


async def test_never_at_the_motor_base():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    d = await arb.choose(arbiter_view(), None, option_set(offer("motor.look", 2.0), offer("reflex.extinguish", 1.0)))
    assert d.status is ArbiterStatus.UNAVAILABLE and "motor-base" in d.rationale and not srv.requests
    assert arb.stats().unavailable_reasons == {"motor_base_refused": 1}
    d = await arb.choose(arbiter_view(), None, option_set(offer("motor.look", 2.0), offer("overworld.mine_iron", 1.0), offer("overworld.chop_tree", 0.5)))
    crit = srv.bodies[0]["questions"]["action"]["criteria"]
    assert all("motor.look" not in v for v in crit.values()) and len(crit) == 2


async def test_forced_and_single_options_skip_the_model():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    d = await arb.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron", 3.0), offer("survival.bank_or_retrieve", 100.0)))
    assert d.chosen == "survival.bank_or_retrieve" and "forced" in d.rationale
    d = await arb.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron", 3.0)))
    assert d.chosen == "overworld.mine_iron" and "single" in d.rationale
    assert not srv.requests and arb.model_calls == 0


async def test_max_options_keeps_the_best_scored():
    srv = MockDecisionServer(choice="a1")
    arb = make_jev(srv, config=DecisionModelConfig(max_options=2))
    os_ = option_set(offer("overworld.a", 1.0), offer("overworld.b", 3.0), offer("overworld.c", 2.0))
    d = await arb.choose(arbiter_view(), None, os_)
    assert len(srv.bodies[0]["questions"]["action"]["criteria"]) == 2 and d.chosen == "overworld.c"


async def test_flip_damping_keeps_previous_choice_on_near_ties():
    srv = MockDecisionServer(choice="a0", probabilities=[0.6, 0.4])
    arb = make_jev(srv)
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0))
    assert (await arb.choose(arbiter_view(seq=1), None, os_)).chosen == "overworld.mine_iron"
    srv.choice, srv.probabilities = "a1", [0.48, 0.52]  # a flip on a near tie
    d = await arb.choose(arbiter_view(seq=2), None, os_)
    assert d.chosen == "overworld.mine_iron" and "kept previous" in d.rationale
    srv.probabilities = [0.2, 0.8]  # a real preference change
    assert (await arb.choose(arbiter_view(seq=3), None, os_)).chosen == "overworld.chop_tree"
    plain = make_jev(MockDecisionServer(choice="a1", probabilities=[0.48, 0.52]), config=DecisionModelConfig(stickiness_margin=0.0))
    plain.recent.extend(arb.recent)
    assert (await plain.choose(arbiter_view(seq=4), None, os_)).chosen == "overworld.chop_tree"


async def test_directive_flags_reach_the_criteria_and_stale_directives_do_not():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    d = directive(stage_epoch=0, preferred=["overworld.chop_tree"])
    await arb.choose(arbiter_view(), d, three())
    crit = srv.bodies[0]["questions"]["action"]["criteria"]
    assert "preferred by the planner" in crit["a1"]
    stale = directive(stage_epoch=5, preferred=["overworld.chop_tree"])
    await arb.choose(arbiter_view(), stale, three())
    assert "preferred by the planner" not in srv.bodies[1]["questions"]["action"]["criteria"]["a1"]
    assert "## DIRECTIVE\nnone in force" in srv.bodies[1]["state"]


async def test_probe_round_trip():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    rep = await arb.probe()
    assert rep.availability in (Availability.AVAILABLE, Availability.DEGRADED) and "probe round trip" in rep.detail
    assert srv.bodies[0]["questions"]["action"]["criteria"] == {"a0": "first", "a1": "second"}
    bad = make_jev(MockDecisionServer(responder=lambda b: httpx.Response(503)))
    rep = await bad.probe()
    assert rep.availability is Availability.UNAVAILABLE


async def test_openjev_over_mocked_server():
    srv = MockDecisionServer(choice=1, probabilities=[0.1, 0.9], model=None)
    s = Settings()
    s.models.openjev_base_url = "http://127.0.0.1:8000"
    s.models.openjev_model = "diffusiongemma-26b-a4b"
    arb = OpenJevArbiter.from_settings(s, sim_ruleset(), transport=srv.transport())
    d = await arb.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0)))
    assert d.arbiter is ArbiterKind.OPENJEV and d.chosen == "overworld.chop_tree" and d.model_id == "diffusiongemma-26b-a4b"
    assert str(srv.requests[0].url) == "http://127.0.0.1:8000/api/evaluate" and "authorization" not in srv.requests[0].headers
    assert srv.bodies[0]["model"] == "diffusiongemma-26b-a4b"
    assert arb.latency_budget_ms == Settings().latency.get(Layer.ARBITER).target_ms
    await arb.aclose()


async def test_coded_safety_first_without_a_model_call():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0), offer("reflex.extinguish", 0.5))
    d = await arb.choose(arbiter_view(on_fire=True), None, os_)
    assert d.chosen == "reflex.extinguish" and d.rationale.startswith("tier=safety") and "model not consulted" in d.rationale
    assert not srv.requests and arb.model_calls == 0


async def test_low_health_fights_idle_and_cooled_options_never_reach_the_model():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    os_ = option_set(
        offer("nether.attack_piglin", 5.0, tags=("attack_piglin",)),
        offer("nether.loot_chest", 2.0),
        offer("nether.wait", 9.0),
        offer("nether.mine_gold", 1.0),
    )
    await arb.choose(arbiter_view(health=6.0), None, os_)
    crit = srv.bodies[-1]["questions"]["action"]["criteria"]
    texts = " ".join(crit.values())
    assert "nether.attack_piglin" not in texts and "nether.wait" not in texts and len(crit) == 2
    v = arbiter_view(igt_ticks=40)
    d = await arb.choose(v, None, os_)
    arb.record_outcome(Outcome.failed(d.call, "core.timeout"), v)
    await arb.choose(arbiter_view(igt_ticks=41), None, os_)
    assert d.chosen not in " ".join(srv.bodies[-1]["questions"]["action"]["criteria"].values())


async def test_safety_screen_can_be_ablated():
    srv = MockDecisionServer(choice="a1")
    arb = make_jev(srv, config=DecisionModelConfig(coded_safety_first=False))
    assert arb.guard is None
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0), offer("reflex.extinguish", 0.5))
    d = await arb.choose(arbiter_view(on_fire=True), None, os_)
    assert d.chosen == "overworld.chop_tree" and arb.model_calls == 1  # reflexes stay refused: the model never picks them


async def test_model_combat_pick_is_topped_up_first():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv)
    os_ = option_set(offer("nether.fight_blazes", 3.0, tags=("combat",)), offer("nether.loot_chest", 2.0), offer("survival.eat", 0.5))
    d = await arb.choose(arbiter_view(hunger=19), directive(risk=RiskPolicyUpdate(pre_fight_min_hunger=20)), os_)
    assert d.chosen == "survival.eat" and d.rationale.startswith("tier=pre_fight")


async def test_flip_damping_never_pulls_back_to_a_failed_choice():
    srv = MockDecisionServer(choice="a0", probabilities=[0.6, 0.4])
    arb = make_jev(srv, config=DecisionModelConfig(coded_safety_first=False))
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer("overworld.chop_tree", 2.0))
    v = arbiter_view(seq=1)
    first = await arb.choose(v, None, os_)
    assert first.chosen == "overworld.mine_iron"
    arb.record_outcome(Outcome.failed(first.call, "core.timeout"), v)
    srv.choice, srv.probabilities = "a1", [0.48, 0.52]
    d = await arb.choose(arbiter_view(seq=2), None, os_)
    assert d.chosen == "overworld.chop_tree" and "kept previous" not in d.rationale


async def test_options_section_matches_the_question_keys():
    srv = MockDecisionServer(choice="a0")
    arb = make_jev(srv, renderer=TextStateRenderer(TextStateConfig(include_options=True)))
    os_ = option_set(offer("motor.look", 9.0), offer("overworld.chop_tree", 1.0), offer("overworld.mine_iron", 3.0))
    await arb.choose(arbiter_view(), None, os_)
    body = srv.bodies[0]
    crit = body["questions"]["action"]["criteria"]
    section = body["state"].split("## OPTIONS\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert section == [f"{k}: {v}" for k, v in crit.items()] and "motor.look" not in body["state"].split("## OPTIONS", 1)[1].split("## RECENT", 1)[0]


def test_channel_is_checked_before_configuration_and_secrets():
    evaluator = Ruleset.for_mode(RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR, tier=TimingTier.PAUSE)
    with pytest.raises(PrivilegedChannelForbidden):
        JevArbiter.from_settings(jev_settings(endpoint=None), evaluator, env={})
    with pytest.raises(PrivilegedChannelForbidden):
        OpenJevArbiter.from_settings(Settings(), evaluator)


@pytest.mark.untested_integration
@pytest.mark.skipif(not (os.environ.get("RSG_LIVE_JEV") and os.environ.get("TYPESAFE_API_KEY")), reason="live Jev not enabled (set RSG_LIVE_JEV=<endpoint> and TYPESAFE_API_KEY)")
async def test_live_jev_round_trip():  # pragma: no cover - needs the hosted service
    arb = JevArbiter.from_settings(jev_settings(endpoint=os.environ["RSG_LIVE_JEV"]), sim_ruleset())
    rep = await arb.probe()
    assert rep.availability in (Availability.AVAILABLE, Availability.DEGRADED)
    d = await arb.choose(arbiter_view(), None, three())
    assert d.status in (ArbiterStatus.OK, ArbiterStatus.INVALID) and (d.chosen is None or three().contains(d.chosen))
    await arb.aclose()
