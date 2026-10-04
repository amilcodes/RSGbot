import asyncio

import pytest
from pydantic import BaseModel, ValidationError

from rsg.core.bodylock import Priority
from rsg.core.body import KeyState
from rsg.core.errors import NotConfigured
from rsg.core.events import SkillFinished, SkillStarted
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.observation import HudState
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus, SkillCall, register_reason_codes
from rsg.core.predicates import OnUnknown, PredicateSpec, default_registry
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.skill import SkillRegistry, SkillSpec, run_skill_call
from rsg.core.stamp import Stamp
from rsg.core.testing import build_test_harness, make_view, ok, test_call


def pixel_ev(prov=Provenance.PIXEL_HUD):
    return Evidence(kind=EvidenceKind.HUD_CHANGE, provenance=prov, stamp=Stamp(tick=5), source="hud", summary="hunger 20")


def test_success_requires_observational_evidence():
    call = test_call("survival.eat")
    with pytest.raises(ValidationError):
        Outcome.succeeded(call, [])
    with pytest.raises(ValidationError):
        Outcome.succeeded(call, [pixel_ev(Provenance.ASSUMED)])
    out = Outcome.succeeded(call, [pixel_ev()])
    assert out.credited_in(RunMode.RULESET_PAUSE)
    sim = Outcome.succeeded(call, [pixel_ev(Provenance.SIM)])
    assert not sim.credited_in(RunMode.RULESET_PAUSE)  # sim evidence never counts in a ruleset run
    assert sim.credited_in(RunMode.OFFLINE_SIM)


def test_reason_codes_registered_and_unavailable_path():
    call = test_call("x.y")
    with pytest.raises(ValidationError):
        Outcome.failed(call, "made.up_reason")
    register_reason_codes("portal", {"cobble_result": "lava hit flowing water"})
    assert Outcome.failed(call, "portal.cobble_result").status is OutcomeStatus.FAILED
    un = Outcome.unavailable(call, NotConfigured("x", "set y"))
    assert un.status is OutcomeStatus.UNAVAILABLE and un.reason == "core.not_configured"
    with pytest.raises(ValidationError):
        Outcome(call_id="c", skill="x.y", status=OutcomeStatus.UNAVAILABLE, reason="core.timeout")
    assert not OutcomeStatus.UNVERIFIED.is_success


class EatParams(BaseModel):
    item: str = "minecraft:cooked_beef"


def test_skill_spec_and_registry():
    with pytest.raises(ValidationError):
        SkillSpec(name="Eat", summary="x", default_tick_budget=10, max_tick_budget=10)
    reg = SkillRegistry()

    class EatSkill:
        spec = SkillSpec(name="survival.eat", summary="eat", params_model=EatParams, default_tick_budget=60, max_tick_budget=200)

        async def run(self, ctx):
            raise NotImplementedError

        async def safe_idle(self, ctx):
            return None

    reg.register(EatSkill())
    call = reg.make_call("survival.eat", {"item": "minecraft:bread"}, issued_by=Issuer.ARBITER, stage_epoch=2)
    assert call.params == {"item": "minecraft:bread"} and call.tick_budget == 60 and call.stage_epoch == 2
    with pytest.raises(ValueError):
        reg.make_call("survival.eat", {}, issued_by=Issuer.ARBITER, stage_epoch=0, tick_budget=10_000)
    with pytest.raises(ValidationError):
        reg.make_call("survival.eat", {"item": 3}, issued_by=Issuer.ARBITER, stage_epoch=0)


class WalkSkill:
    spec = SkillSpec(name="test.walk", summary="walk", default_tick_budget=100, max_tick_budget=100)

    def __init__(self, behaviour="ok"):
        self.behaviour = behaviour

    async def run(self, ctx):
        if self.behaviour == "not_configured":
            raise NotConfigured("perception.detector", "set models.detector_weights_path")
        if self.behaviour == "fake_success":
            return Outcome(call_id=ctx.call.call_id, skill=ctx.call.skill, status=OutcomeStatus.SUCCEEDED, reason="core.ok")
        for _ in range(1000):
            await ctx.body.move(KeyState(forward=True), 5)
            await asyncio.sleep(0.001 if self.behaviour == "loop" else 0)
            if self.behaviour == "ok":
                return Outcome.succeeded(ctx.call, [pixel_ev(Provenance.SIM)])
        return Outcome.failed(ctx.call, "core.no_progress")

    async def safe_idle(self, ctx):
        return None


async def test_executor_success_and_events():
    h = build_test_harness()
    ctx, lease = await h.context(test_call("test.walk"))
    out = await run_skill_call(WalkSkill(), ctx)
    assert out.status is OutcomeStatus.SUCCEEDED and out.ticks_used == 5
    assert h.sink.of(SkillStarted) and h.sink.of(SkillFinished)
    assert h.actuator.names()[-1] == "release_all"


async def test_executor_tick_budget():
    h = build_test_harness()
    ctx, _ = await h.context(test_call("test.walk", tick_budget=20))
    out = await run_skill_call(WalkSkill("loop"), ctx, poll_interval_s=0.001)
    assert out.status is OutcomeStatus.FAILED and out.reason == "core.timeout"


async def test_executor_abort_condition():
    view = make_view(hud=ok(HudState(health=5.0)))
    h = build_test_harness(view=view)
    call = SkillCall(
        skill="test.walk",
        tick_budget=10_000,
        issued_by=Issuer.TEST,
        stage_epoch=0,
        abort_conditions=(PredicateSpec(name="core.health_below", args={"hp": 8}),),
    )
    ctx, _ = await h.context(call)
    out = await run_skill_call(WalkSkill("loop"), ctx, poll_interval_s=0.001)
    assert out.status is OutcomeStatus.CANCELLED and out.reason == "core.aborted"


async def test_executor_maps_not_configured_and_fake_success():
    h = build_test_harness()
    ctx, lease = await h.context(test_call("test.walk"))
    out = await run_skill_call(WalkSkill("not_configured"), ctx)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.not_configured"
    lease.release()
    ctx2, _ = await h.context(test_call("test.walk"))
    out2 = await run_skill_call(WalkSkill("fake_success"), ctx2)
    assert out2.status is OutcomeStatus.FAILED  # a success without evidence is refused


async def test_executor_preemption_by_reflex():
    h = build_test_harness()
    ctx, lease = await h.context(test_call("test.walk", tick_budget=100_000))

    async def preempt():
        await asyncio.sleep(0.005)
        await h.lock.acquire("reflex.retreat_and_eat", Priority.REFLEX)

    task = asyncio.create_task(preempt())
    out = await run_skill_call(WalkSkill("loop"), ctx, poll_interval_s=0.001)
    await task
    assert out.status is OutcomeStatus.CANCELLED and out.reason == "core.preempted"
    assert h.lock.current().owner == "reflex.retreat_and_eat"


def test_predicates_unknown_policy():
    reg = default_registry()
    view = make_view()  # everything unavailable
    spec = PredicateSpec(name="core.health_below", args={"hp": 10})
    assert reg.evaluate(spec, view).value is None and reg.evaluate(spec, view).effective is False
    spec_true = PredicateSpec(name="core.health_below", args={"hp": 10}, on_unknown=OnUnknown.TRUE)
    assert reg.evaluate(spec_true, view).effective is True
    with pytest.raises(KeyError):
        reg.evaluate(PredicateSpec(name="nope.x"), view)
