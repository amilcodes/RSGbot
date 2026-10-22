"""Runner parts: extras hub, perception pump, executive adapters, the scripted planner client."""

import asyncio

import pytest

from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock
from rsg.core.directive import RiskPolicy
from rsg.core.events import EventBus, MemorySink
from rsg.core.knowledge import load_phase_table
from rsg.core.observation import F3Readout, ObsChannel, Observation, Reading
from rsg.core.provenance import Provenance
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode
from rsg.core.stamp import Stamp
from rsg.core.strategist import TOP_LEVEL_GOAL, ContextSection, StrategistRequest, StrategistStatus, StrategistTrigger
from rsg.core.testing import ManualTickSource, RecordingActuator, ScriptedSource, make_composed_body, make_view, ok
from rsg.core.units import Dimension, Vec3
from rsg.knowledge.facts import load_fact_base
from rsg.llm.base import ContextBlock, LlmRequest
from rsg.runner.executive import RISK_POLICY_EXTRA, GoalCheckedStrategist
from rsg.runner.extras import ExtrasHub, build_skill_extras_hub
from rsg.runner.perception import PerceptionPump
from rsg.runner.sim_campaign import ScriptedPlannerClient
from rsg.skills.survival.events import ShelterBuilt
from rsg.strategist.parse import DIRECTIVE_OUTPUT_SCHEMA, ParseContext, parse_directive
from rsg.supervisor.testing import make_supervisor
from rsg.worldmodel import WorldModel


def f3_at(x: float, y: float, z: float, dim: Dimension = Dimension.OVERWORLD):
    def fn(frame, stamp):
        return Reading.ok(F3Readout(xyz=Vec3(x, y, z), dimension=dim), provenance=Provenance.SIM, stamp=stamp, source="test.f3")

    return fn


# --- extras -------------------------------------------------------------------------------------------------------


def test_hub_merges_provider_readings_and_counts_failures():
    hub = ExtrasHub()
    view = make_view()
    hub.add_keyed("test.alpha", lambda v: ok(1))
    hub.add_keyed("test.none", lambda v: None)

    def broken(v):
        raise RuntimeError("tracker bug")

    hub.add_keyed("test.broken", broken)
    out = hub.readings(view)
    assert set(out) == {"test.alpha"}
    assert hub.errors == {"test.broken": 1}
    st = Stamp(tick=0, wall=0.0)
    obs = Observation(frame_id=None, stamp=st, body_kind="sim", readings={}, extras={"test.alpha": ok(2)})
    merged = hub.merge_into(obs, view)
    assert merged.extras["test.alpha"].value == 2  # the body's own reading wins


def test_skill_trackers_publish_enclosure_extra():
    bus = EventBus()
    hub = build_skill_extras_hub(bus, load_fact_base())
    assert {"survival.enclosure", "survival.pillar", "portal.frame_cell", "endgame.dragon", "endgame.portal_frames"} <= set(hub.keys)
    bus.publish(
        ShelterBuilt(
            skill="survival.seal_in", dimension=Dimension.OVERWORLD.value, center=(0, 64, 0), interior_min=(-1, 64, -1), interior_max=(1, 65, 1),
            interior_width_blocks=3, interior_height_blocks=2, wall_thickness_blocks=1, roofed=True, walled_in=True, placed=20, broken=0, verified_tick=0,
        )
    )
    view = make_view(position=ok(Vec3(0.5, 64.0, 0.5)), dimension=ok(Dimension.OVERWORLD))
    r = hub.readings(view)
    assert r["survival.enclosure"].value["walled_in"] is True
    assert r["survival.enclosure"].provenance is Provenance.CALCULATED


def test_hub_attaches_only_registered_namespaces():
    hub = build_skill_extras_hub(EventBus(), load_fact_base(), registered=["survival.eat", "motor.walk_to"])
    assert hub.keys == ["survival.enclosure"] and not hub.multi


# --- perception pump ------------------------------------------------------------------------------------------------


def _pump_stack(cycle_ticks: int = 0):
    ruleset = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, run_id="pump")
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    body, act = make_composed_body(clock=clock, actuator=RecordingActuator(ticks=ticks), sources=[ScriptedSource(ObsChannel.F3, fn=f3_at(1.5, 64.0, 2.5))])
    bus = EventBus(run_id="pump")
    wm = WorldModel(ruleset, clock, bus, load_fact_base())
    lock = BodyLock(body)
    return body, act, wm, lock, ticks


async def test_every_capture_feeds_the_world_model():
    body, act, wm, lock, ticks = _pump_stack()
    seen = []
    pump = PerceptionPump(body, wm, mode="pull", checks=(seen.append,))
    pump.install()
    v0 = wm.latest().seq
    await body.capture()  # a skill capturing directly from the body
    assert wm.latest().seq == v0 + 1
    assert wm.latest().position.value == Vec3(1.5, 64.0, 2.5)
    lease = await lock.acquire("skill:test", priority=__import__("rsg.core.bodylock", fromlist=["Priority"]).Priority.SKILL)
    await lease.body.capture()  # through a lease too
    lease.release()
    assert wm.latest().seq == v0 + 2 and len(seen) == 2
    v = await pump.next_view(wm.latest().seq)
    assert v.seq == v0 + 3
    pump.uninstall()
    await body.capture()
    assert wm.latest().seq == v0 + 3  # the tap is gone


async def test_cycle_ticks_only_while_no_lease_is_held():
    from rsg.core.bodylock import Priority

    body, act, wm, lock, ticks = _pump_stack()
    pump = PerceptionPump(body, wm, mode="pull", cycle_ticks=5, idle=lambda: lock.current() is None)
    pump.install()
    await pump.next_view(-1)
    assert ticks.tick == 5 and pump.cycle_ticks_spent == 5
    lease = await lock.acquire("skill:x", Priority.SKILL)
    await pump.next_view(wm.latest().seq)
    assert ticks.tick == 5  # a skill is running: the monitor's views cost no ticks
    lease.release()


async def test_push_mode_captures_in_the_background():
    body, act, wm, lock, ticks = _pump_stack()
    pump = PerceptionPump(body, wm, mode="push", cadence_hz=200.0)
    pump.install()
    pump.start()
    v = await pump.next_view(wm.latest().seq, timeout_s=1.0)
    await asyncio.sleep(0.05)
    await pump.stop()
    assert v.seq >= 1 and pump.captures >= 2


async def test_push_mode_never_captures_back_to_back():
    """Live S1 2026-10-06: under CPU load captures took 300-900 ms and the old loop captured
    continuously, starving the skills' own snapshots. The pump now waits one period after any
    capture (its own or a skill's tapped one)."""
    import time

    body, act, wm, lock, ticks = _pump_stack()
    original = body.capture

    async def slow():
        time.sleep(0.03)  # a capture that costs longer than the 10 ms period
        return await original()

    body.capture = slow  # type: ignore[method-assign]
    pump = PerceptionPump(body, wm, mode="push", cadence_hz=100.0)
    pump.install()
    pump.start()
    await asyncio.sleep(0.4)
    await pump.stop()
    # back to back would be ~13 captures in 0.4 s; with a 10 ms gap after each, at most ~10
    assert 3 <= pump.captures <= 11


# --- executive adapters ----------------------------------------------------------------------------------------------


def _request(sup, *, epoch=None, milestone=None) -> StrategistRequest:
    nm = milestone or sup.next_milestone()
    return StrategistRequest(
        trigger=StrategistTrigger.PERIODIC,
        stage_epoch=sup.stage_epoch if epoch is None else epoch,
        view_seq=1,
        next_milestone=nm,
        sections={
            ContextSection.PROTOCOL: "protocol",
            ContextSection.GOAL: f"{TOP_LEVEL_GOAL}\nNext milestone: {nm}",
            ContextSection.STATE_DIGEST: "{}",
            ContextSection.OPTIONS: "- survival.eat: eat",
        },
    )


class _Inner:
    def __init__(self):
        self.calls = 0
        self.usage = "meter"

    async def consult_detailed(self, request, parse_context=None, *, digest=None):
        self.calls += 1
        return "passed"

    def availability(self):
        return "avail"


async def test_goal_checked_strategist_enforces_inv_g():
    sup, bus, sink = make_supervisor()
    inner = _Inner()
    gs = GoalCheckedStrategist(inner, sup)
    assert await gs.consult_detailed(_request(sup)) == "passed"
    out = await gs.consult_detailed(_request(sup, milestone="ow.nonsense"))
    assert out.result.status is StrategistStatus.UNAVAILABLE and "INV-G" in out.result.error
    out2 = await gs.consult_detailed(_request(sup, epoch=sup.stage_epoch + 3))
    assert out2.result.status is StrategistStatus.UNAVAILABLE
    assert inner.calls == 1 and gs.refused == 2
    assert gs.usage == "meter" and gs.availability() == "avail"


async def test_runner_executive_hands_motor_the_risk_policy_and_withholds_looping_calls():
    from pydantic import BaseModel

    from rsg.core.outcome import Outcome
    from rsg.runner.executive import RunnerExecutive
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig
    from rsg.supervisor.testing import ScriptedSkill, build_executive, make_spec, sup_view

    class P(BaseModel):
        mode: str = "auto"

    seen = []

    def fn(ctx):
        seen.append(ctx.extras.get(RISK_POLICY_EXTRA))
        return Outcome.failed(ctx.call, "core.verification_failed", "always fails")

    skill = ScriptedSkill(make_spec("overworld.look_around", params_model=P), fn)
    other = ScriptedSkill(make_spec("overworld.wander"))
    from rsg.gates.options import StaticPhaseGuide

    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005))
    rig = build_executive(skill, other, guide=StaticPhaseGuide({"overworld_kit": ["overworld.look_around", "overworld.wander"]}, {}), config=cfg)
    ex = rig.executive
    ex.__class__ = RunnerExecutive  # the runner's subclass over the same wiring
    picks = []
    for i in range(24):
        rig.set_view(sup_view(20 * (i + 1), phase="overworld_kit"))
        rep = await ex.step()
        picks.append(rep.call.skill if rep.call else None)
    assert isinstance(seen[0], RiskPolicy)
    # the looping call is withheld after K failures although the option's params are {} and
    # the call's validated params are {"mode": "auto"}
    assert picks.count("overworld.look_around") == 3  # the stock Executive re-picks it every 3 s (8 of 24)
    assert "overworld.wander" in picks
    assert any(r == ("overworld.look_around", "supervisor.loop_cooldown") for e in rig.events(__import__("rsg.supervisor", fromlist=["OptionsRestricted"]).OptionsRestricted) for r in map(tuple, e.removed))



async def test_runner_executive_never_withholds_looping_calls_under_advisory_control():
    """Advisory control: a loop cool-down is reported, never enforced by narrowing the options (the base Executive's
    rule; the runner's override had dropped it: live FULL 2026-10-09 attempt 024230, tunnel REFUSED loop_cooldown)."""
    from pydantic import BaseModel

    from rsg.core.outcome import Outcome
    from rsg.gates.options import StaticPhaseGuide
    from rsg.runner.executive import RunnerExecutive
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig
    from rsg.supervisor.testing import ScriptedSkill, build_executive, make_spec, sup_view

    class P(BaseModel):
        mode: str = "auto"

    skill = ScriptedSkill(make_spec("overworld.look_around", params_model=P), lambda ctx: Outcome.failed(ctx.call, "core.verification_failed", "always fails"))
    other = ScriptedSkill(make_spec("overworld.wander"))
    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005))
    rig = build_executive(skill, other, guide=StaticPhaseGuide({"overworld_kit": ["overworld.look_around", "overworld.wander"]}, {}), config=cfg)
    ex = rig.executive
    ex.__class__ = RunnerExecutive
    ex.advisory_control = True
    for i in range(24):
        rig.set_view(sup_view(20 * (i + 1), phase="overworld_kit"))
        await ex.step()
    from rsg.supervisor import OptionsRestricted

    assert not any("supervisor.loop_cooldown" in map(str, (r[1] for r in e.removed)) for e in rig.events(OptionsRestricted))

# --- the scripted planner ----------------------------------------------------------------------------------------------


async def test_scripted_planner_answers_a_valid_directive():
    client = ScriptedPlannerClient()
    options = "Offered now (3 skills; phase portal; option set os-1):\n- survival.eat: eat\n- portal.find_lava: find lava\n- portal.cast: cast"
    goal = f"{TOP_LEVEL_GOAL}\nNext milestone: portal.lava_found\nCurrent phase: portal"
    req = LlmRequest(system="protocol", blocks=(ContextBlock(name="GOAL", text=goal), ContextBlock(name="OPTIONS", text=options)), output_schema=DIRECTIVE_OUTPUT_SCHEMA)

    async def no_tools(call):
        raise AssertionError("no tools")

    resp = await client.complete(req, no_tools)
    ctx = ParseContext(model_id="scripted-planner", stage_epoch=2, offered_skills=frozenset({"survival.eat", "portal.find_lava", "portal.cast"}), phase_table=load_phase_table(), known_routes=frozenset())
    parsed = parse_directive(resp.text, ctx)
    assert parsed.directive is not None, parsed.rejection
    assert parsed.directive.stage == "portal" and parsed.directive.preferred_skills == ("portal.find_lava",)
    obj = parsed.directive.objectives[0]
    assert (obj.kind, obj.target, obj.priority) == ("milestone", "portal.lava_found", 8)
    assert parsed.directive.based_on_stage_epoch == 2
    bad = await client.complete(LlmRequest(system="p", blocks=(ContextBlock(name="OPTIONS", text="nothing"),), output_schema=DIRECTIVE_OUTPUT_SCHEMA), no_tools)
    assert parse_directive(bad.text, ctx).directive is None  # no phase: an empty answer, rejected


# --- unavailable perception and stack configuration -------------------------------------------------------------


def test_all_unavailable_captures_end_the_run_not_configured():
    from rsg.core.events import NotConfiguredEncountered
    from rsg.runner.perception import UnavailablePerceptionWatch

    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    ended = []
    watch = UnavailablePerceptionWatch(bus, ended.append, after=3)
    st = Stamp(tick=0, wall=0.0)
    gone = Observation(frame_id=None, stamp=st, body_kind="pixel", readings={ObsChannel.F3: Reading.unavailable(provenance=Provenance.PIXEL_OVERLAY, stamp=st, source="t", detail="set paths.client_jar_path")})
    unknown = Observation(frame_id=None, stamp=st, body_kind="pixel", readings={ObsChannel.F3: Reading.unknown(provenance=Provenance.PIXEL_OVERLAY, stamp=st, source="t")})
    watch(gone)
    watch(gone)
    watch(unknown)  # an UNKNOWN reading is a working channel: the streak restarts
    watch(gone)
    watch(gone)
    assert not ended
    watch(gone)
    watch(gone)
    assert ended == ["set paths.client_jar_path"]
    assert [e.component for e in sink.of(NotConfiguredEncountered)] == ["perception"]


def test_a_long_render_stall_is_not_an_unconfigured_body():
    """Live 2026-10-22, the cloud machine: a render-distance boost stalled the software renderer for over a minute,
    20 captures found no frame and the attempt ended NOT_CONFIGURED with the player alive. The streak must also last."""
    from rsg.runner.perception import UnavailablePerceptionWatch

    clock = {"t": 0.0}
    ended = []
    watch = UnavailablePerceptionWatch(EventBus(), ended.append, after=3, min_s=120.0, wall=lambda: clock["t"])
    st = Stamp(tick=0, wall=0.0)
    gone = Observation(frame_id=None, stamp=st, body_kind="pixel", readings={ObsChannel.F3: Reading.unavailable(provenance=Provenance.PIXEL_OVERLAY, stamp=st, source="t", detail="no frame")})
    for _ in range(20):
        watch(gone)
        clock["t"] += 3.0  # one 3 s frame timeout per capture: 60 s
    assert not ended
    clock["t"] += 61.0
    watch(gone)
    assert ended == ["no frame"]


def _stack_parts():
    from rsg.core.clock import PauseController
    from rsg.core.config import Settings
    from rsg.core.latency import LatencyMonitor
    from rsg.knowledge import KnowledgeBase

    body, act, wm, lock, ticks = _pump_stack()
    rs = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, run_id="cfg")
    settings = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none"})
    kb = KnowledgeBase.load(settings)
    return dict(settings=settings, ruleset=rs, clock=body.clock, bus=EventBus(run_id="cfg"), body=body, pause=PauseController(rs, body.clock, body), lock=lock, knowledge=kb, latency=LatencyMonitor())


def test_large_static_kb_fails_closed():
    from rsg.core.errors import NotConfigured
    from rsg.runner.stack import StackConfig, build_upper_stack

    with pytest.raises(NotConfigured) as ei:
        build_upper_stack(**_stack_parts(), config=StackConfig(knowledge_mode="large_static_kb"))
    assert ei.value.component == "strategist.large_static_kb"


def test_stack_wires_the_configured_arbiter_with_the_coded_fallback():
    from rsg.arbiter import CodedScheduler, RandomArbiter
    from rsg.runner.stack import StackConfig, build_upper_stack

    st = build_upper_stack(**_stack_parts(), config=StackConfig(arbiter_kind="random", arbiter_seed=7, knowledge_mode="none"))
    assert isinstance(st.arbiter, RandomArbiter) and isinstance(st.coded, CodedScheduler)
    assert st.executive.fallback_arbiter is st.coded and st.strategist is None and st.scheduler is None
    assert st.context_extras["endgame_memory"] is not None
    assert st.integration.ok
    st2 = build_upper_stack(**_stack_parts(), config=StackConfig(knowledge_mode="phase_cards"))
    assert st2.scheduler is not None and st2.strategist.availability().availability.value == "not_configured"


# --- think pauses serialised with the decision cycle --------------------------------------------------------------


def _long_skill_rig():
    from rsg.core.outcome import Outcome
    from rsg.gates.options import StaticPhaseGuide
    from rsg.runner.executive import RunnerExecutive
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig
    from rsg.supervisor.testing import ScriptedSkill, build_executive, evidence, make_spec

    async def slow(ctx):
        for _ in range(12):  # a skill mid-primitive for a while (world time, wall time)
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.01)
        return Outcome.succeeded(ctx.call, [evidence(Provenance.SIM, "walked")])

    skill = ScriptedSkill(make_spec("overworld.wander"), slow)
    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005, pause_for_decisions="never"))
    rig = build_executive(skill, guide=StaticPhaseGuide({"overworld_kit": ["overworld.wander"]}, {}), config=cfg)
    rig.executive.__class__ = RunnerExecutive
    return rig


async def test_strategist_think_pause_waits_for_the_running_skill():
    from rsg.core.events import PauseStarted
    from rsg.core.outcome import OutcomeStatus
    from rsg.core.clock import PauseReason
    from rsg.supervisor.testing import sup_view

    rig = _long_skill_rig()
    h, ex = rig.harness, rig.executive
    paused_while_leased = []
    h.bus.subscribe(lambda ev: paused_while_leased.append(h.lock.current()) if h.lock.current() is not None else None, PauseStarted)
    rig.set_view(sup_view(20, phase="overworld_kit"))
    step = asyncio.create_task(ex.step())
    while h.lock.current() is None:  # the skill holds its lease
        await asyncio.sleep(0.001)
    seen = {}

    async def think():
        async with ex.think_between_cycles(PauseReason.THINK_STRATEGIST):
            seen["lease"] = h.lock.current()
            seen["paused"] = h.clock.paused
            seen["step_done"] = step.done()

    await asyncio.gather(step, think())
    rep = step.result()
    assert rep.outcome is not None and rep.outcome.status is OutcomeStatus.SUCCEEDED, rep.outcome
    assert seen == {"lease": None, "paused": True, "step_done": True}
    assert paused_while_leased == [] and not h.clock.paused
    assert [e.reason for e in h.sink.of(PauseStarted)] == [PauseReason.THINK_STRATEGIST.value]


async def test_a_raw_think_pause_during_a_skill_breaks_it():
    """Control: what the gate prevents (the stock wiring paused the world under a running skill)."""
    from rsg.core.clock import PauseReason
    from rsg.core.outcome import OutcomeStatus
    from rsg.supervisor.testing import sup_view

    rig = _long_skill_rig()
    h, ex = rig.harness, rig.executive
    rig.set_view(sup_view(20, phase="overworld_kit"))
    step = asyncio.create_task(ex.step())
    while h.lock.current() is None:
        await asyncio.sleep(0.001)

    async def raw():
        async with h.pause.think(PauseReason.THINK_STRATEGIST):
            await asyncio.sleep(0.05)

    await asyncio.gather(step, raw())
    assert step.result().outcome.status is not OutcomeStatus.SUCCEEDED


async def test_pause_tier_scheduler_think_hook_takes_the_cycle_gate():
    from rsg.runner.stack import StackConfig, build_upper_stack

    st = build_upper_stack(**_stack_parts(), config=StackConfig(knowledge_mode="phase_cards"))
    assert st.ruleset.timing_tier.value == "pause" and st.scheduler is not None
    cm = st.scheduler._think()  # the hook the scheduler enters before every pause-tier call
    async with cm:
        assert st.executive.cycle_gate.locked() and st.clock.paused
    assert not st.executive.cycle_gate.locked() and not st.clock.paused


# --- LLM arbiter usage, Track B policy ------------------------------------------------------------------------------


async def test_llm_arbiter_usage_reaches_the_attempt_rows():
    from rsg.arbiter.testing import FakeLlmProvider
    from rsg.runner.stack import StackConfig, build_upper_stack
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig

    fake = FakeLlmProvider(answer={"choice": "nope", "rationale": "test"})
    cfg = StackConfig(
        arbiter_kind="llm",
        knowledge_mode="none",
        arbiter_llm_client=fake,
        supervisor=SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005)),
        record_lessons=False,
    )
    st = build_upper_stack(**_stack_parts(), config=cfg)
    assert st.arbiter is not st.coded and st.arbiter_usage is not None
    await st.run(max_steps=3)
    assert fake.calls >= 1
    rows = st.llm_usage()
    fake_rows = [r for r in rows if r.provider == "fake"]
    assert fake_rows and fake_rows[0].tokens_out > 0 and fake_rows[0].calls >= 1


def test_track_b_policy_is_built_from_config_and_fails_closed(tmp_path):
    from rsg.core.config import Settings
    from rsg.core.events import NotConfiguredEncountered
    from rsg.core.ruleset import TimingTier
    from rsg.runner.stack import build_motor_policy

    rt = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, tier=TimingTier.REALTIME, run_id="pol")
    pt = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, tier=TimingTier.PAUSE, run_id="pol")
    for env in ({}, {"RSG__MODELS__POLICY_WEIGHTS_PATH": str(tmp_path / "missing.pt")}):
        bus = EventBus()
        sink = MemorySink()
        bus.add_sink(sink)
        s = Settings.load(env=env)
        assert build_motor_policy(s, pt, bus) is None and not sink.of(NotConfiguredEncountered)  # pause tier: no Track B
        assert build_motor_policy(s, rt, bus) is None
        ev = sink.of(NotConfiguredEncountered)
        assert [e.component for e in ev] == ["motor.policy"]
        if env:
            assert "missing.pt" in ev[0].what_to_set


# --- Claude at the top level: the picker's frame / spotter / latch wiring, thinking between cycles --------------------


def test_the_llm_picker_is_wired_to_the_frame_keeper_the_spotter_and_the_shared_latch():
    from rsg.arbiter.testing import FakeLlmProvider
    from rsg.vision_advisor.frames import GameFrameKeeper
    from rsg.llm.limits import UsageLimitLatch
    from rsg.runner.stack import StackConfig, build_upper_stack

    st = build_upper_stack(**_stack_parts(), config=StackConfig(arbiter_kind="llm", knowledge_mode="phase_cards", arbiter_llm_client=FakeLlmProvider(), record_lessons=False))
    assert isinstance(st.limit_latch, UsageLimitLatch) and isinstance(st.frame_keeper, GameFrameKeeper)
    assert st.arbiter.limit_latch is st.limit_latch and st.scheduler.limit_latch is st.limit_latch
    assert st.context_extras["usage_limit"] is st.limit_latch and st.context_extras["vision"] is st.settings.vision
    assert st.frame_keeper in st.pump.checks and st.arbiter.frame_source == st.frame_keeper.latest
    spot = st.arbiter.spotter()  # the vision advisor the stack installs (disabled here: SimBody has no frames) ...
    assert spot is st.context_extras["vision_advisor"] and not spot.available and spot.latest_targets() == []
    marker = object()
    st.context_extras["vision_spotter"] = marker  # ... one installed later is seen at the next decision
    assert st.arbiter.spotter() is marker
    assert st.scheduler.config.every_n_decisions == 10 and st.scheduler.config.pause_tier_call_budget_s == 100.0
    assert st.scheduler.config.periodic_in_pause_tier is False and st.scheduler.config.alarm_cooldown_s == 60.0


async def test_due_strategist_calls_run_between_cycles_before_the_next_decision():
    from rsg.core.clock import PauseReason
    from rsg.supervisor.testing import sup_view

    rig = _long_skill_rig()
    h, ex = rig.harness, rig.executive
    order: list[str] = []

    async def before() -> None:
        assert not ex.cycle_gate.locked()  # outside the cycle: it may take the gate to pause the world
        async with ex.think_between_cycles(PauseReason.THINK_STRATEGIST):
            order.append(f"think paused={h.clock.paused}")

    ex.set_before_cycle(before)
    rig.set_view(sup_view(20, phase="overworld_kit"))
    rep = await ex.step()
    order.append("cycle")
    assert order == ["think paused=True", "cycle"] and rep.outcome is not None

    async def broken() -> None:
        raise RuntimeError("strategist bug")

    ex.set_before_cycle(broken)
    rep = await ex.step()  # a failing hook never costs the decision cycle
    assert rep.outcome is not None
