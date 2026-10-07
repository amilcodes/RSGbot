"""build_arbiter: kinds, defaults, fail-closed construction, the motor-base guard, the registry hook."""

import pytest

from rsg.arbiter import CodedScheduler, JevArbiter, RandomArbiter, arbiter_availability, arbiter_kind, build_arbiter, seed_from_run_id
from rsg.arbiter.testing import MockDecisionServer, arbiter_view, offer, option_set
from rsg.core.arbiter import Arbiter, ArbiterKind
from rsg.core.availability import Availability
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation, NotConfigured, PrivilegedChannelForbidden
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode
from rsg.arbiter import ArbiterUnavailable
from rsg.core.events import EventBus, MemorySink, NotConfiguredEncountered
from rsg.core.latency import Layer
from rsg.core.registry import ARBITER_FACTORY, load_factory
from rsg.core.testing import sim_ruleset


def test_kind_aliases():
    assert arbiter_kind("jev") is ArbiterKind.JEV_HOSTED and arbiter_kind("JEV_HOSTED") is ArbiterKind.JEV_HOSTED
    assert arbiter_kind(ArbiterKind.OPENJEV) is ArbiterKind.OPENJEV and arbiter_kind("coded") is ArbiterKind.CODED
    with pytest.raises(ValueError):
        arbiter_kind("gpt")


def test_registry_factory_resolves_and_defaults_to_the_llm_picker():
    """The default arbiter is the Claude skill picker (models.arbiter: llm over claude_code). Without
    a Claude Code login (the test conftest) it fails closed with NotConfigured, after publishing it;
    the runner then keeps the coded scheduler. "coded" stays buildable as the explicit comparison arm."""
    factory = load_factory(ARBITER_FACTORY)
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    with pytest.raises(NotConfigured):
        factory(None, Settings(), sim_ruleset(), bus)
    assert [e.component for e in sink.of(NotConfiguredEncountered)] == ["strategist.claude_code"]
    arb = factory("coded", Settings(), sim_ruleset(), EventBus("t"))
    assert isinstance(arb, CodedScheduler) and isinstance(arb, Arbiter)


def test_random_seed_from_run_id_or_explicit():
    rs = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST, run_id="run-42")
    a = build_arbiter("random", Settings(), rs, None)
    assert isinstance(a, RandomArbiter) and a.seed == seed_from_run_id("run-42")
    assert build_arbiter("random", Settings(), sim_ruleset(), None, seed=7).seed == 7


def test_random_without_run_id_or_seed_is_not_configured():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    assert sim_ruleset().run_id == "unassigned"
    with pytest.raises(NotConfigured) as ei:
        build_arbiter("random", Settings(), sim_ruleset(), bus)
    assert ei.value.component == "arbiter.random"
    assert sink.of(NotConfiguredEncountered)[0].component == "arbiter.random"


@pytest.mark.parametrize("kind", ["jev", "openjev"])
def test_forbidden_llm_channel_is_typed_and_logged(kind):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    evaluator = Ruleset.for_mode(RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR)
    s = Settings()
    s.models.jev_endpoint = "https://openrouter.ai"
    s.models.openjev_base_url = "http://127.0.0.1:8000"
    with pytest.raises(PrivilegedChannelForbidden):
        build_arbiter(kind, s, evaluator, bus, env={"TYPESAFE_API_KEY": "k"})
    ev = sink.of(ArbiterUnavailable)
    assert ev and ev[0].reason == "channel_forbidden" and ev[0].arbiter == arbiter_kind(kind).value
    rep = arbiter_availability(kind, s, env={"TYPESAFE_API_KEY": "k"}, ruleset=evaluator)
    assert rep.availability is Availability.UNAVAILABLE and "llm_api channel not granted" in rep.detail
    assert arbiter_availability(kind, s, env={"TYPESAFE_API_KEY": "k"}, ruleset=sim_ruleset()).availability is Availability.UNTESTED


@pytest.mark.parametrize("kind", ["jev", "openjev"])
def test_unconfigured_models_raise_and_are_logged(kind):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    with pytest.raises(NotConfigured):
        build_arbiter(kind, Settings(), sim_ruleset(), bus, env={})
    ev = sink.of(NotConfiguredEncountered)
    assert ev and ev[0].component == f"arbiter.{kind}"


@pytest.mark.parametrize("slot", [Layer.MOTOR_E2E, Layer.MOTOR_INFERENCE, Layer.SUPERVISOR])
@pytest.mark.parametrize("kind", ["coded", "jev", "openjev", "random"])
def test_never_built_outside_the_arbiter_slot(kind, slot):
    with pytest.raises(ContractViolation, match="motor base"):
        build_arbiter(kind, Settings(), sim_ruleset(), None, slot=slot)


async def test_configured_jev_through_the_factory():
    s = Settings()
    s.models.jev_endpoint = "https://openrouter.ai"
    srv = MockDecisionServer(choice="a1")
    arb = build_arbiter("jev", s, sim_ruleset(), EventBus("t"), env={"TYPESAFE_API_KEY": "k"}, transport=srv.transport())
    assert isinstance(arb, JevArbiter) and arb.client.model == "typesafe/jev-1.13"
    d = await arb.choose(arbiter_view(), None, option_set(offer("overworld.a", 2.0), offer("overworld.b", 1.0)))
    assert d.chosen == "overworld.b"


def test_availability_without_building():
    assert arbiter_availability("coded", Settings()).availability is Availability.AVAILABLE
    assert arbiter_availability("jev", Settings(), env={}).availability is Availability.NOT_CONFIGURED
    assert arbiter_availability("openjev", Settings()).availability is Availability.NOT_CONFIGURED
    s = Settings()
    s.models.jev_endpoint = "https://openrouter.ai"
    assert arbiter_availability("jev", s, env={"TYPESAFE_API_KEY": "k"}).availability is Availability.UNTESTED
    s.models.openjev_base_url = "http://127.0.0.1:8000"
    assert arbiter_availability("openjev", s).availability is Availability.UNTESTED
