"""Track B runtime: the placeholder fails closed, chunks stay at 1-2 ticks, latency is recorded,
the 200 ms alarm falls back to safe idle, and the agent-side codec matches training's."""

import numpy as np
import pytest

from rsg.bodies.sim.testkit import flat_world
from rsg.core.availability import PLACEHOLDER_REGISTRY, Availability
from rsg.core.body import KeyState
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.outcome import Issuer, OutcomeStatus, SkillCall
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillRegistry, run_skill_call
from rsg.motor import register
from rsg.motor.policy import ActionChunk, ActionSpace, CameraQuantizer, PolicyAction, PolicySkill, ScriptedPolicy, VptPolicy, build_policy
from rsg.motor.policy import actions as motor_actions
from rsg.motor.policy.protocol import PolicyInput

FWD = PolicyAction(keys=KeyState(forward=True))


def test_vpt_policy_is_a_placeholder_that_fails_closed(tmp_path):
    assert any(q.endswith("policy.vpt.VptPolicy") for q in PLACEHOLDER_REGISTRY)
    p = build_policy(Settings())
    assert p.availability().availability is Availability.NOT_CONFIGURED
    with pytest.raises(NotConfigured) as ei:
        p.load()
    assert ei.value.config_key == "models.policy_weights_path"
    missing = VptPolicy(weights_path=tmp_path / "nope.pt")
    assert missing.availability().availability is Availability.NOT_CONFIGURED
    with pytest.raises(NotConfigured):
        missing.load()


async def test_vpt_policy_never_acts_unloaded():
    p = VptPolicy()
    with pytest.raises(NotConfigured):
        await p.reset("x")
    with pytest.raises(NotConfigured):
        await p.act(None)  # type: ignore[arg-type]


def test_vpt_policy_without_torch(tmp_path):
    w = tmp_path / "policy.pt"
    w.write_bytes(b"not a model")
    p = VptPolicy(weights_path=w)
    assert p.availability().availability is Availability.UNTESTED
    try:
        import torch  # noqa: F401
    except ImportError:
        with pytest.raises(NotConfigured):
            p.load()


def test_chunks_are_one_or_two_ticks():
    ActionChunk.of(FWD)
    ActionChunk.of(FWD, FWD)
    with pytest.raises(ValueError):
        ActionChunk.of(FWD, FWD, FWD)


def test_codec_matches_training():
    from rsg.training import actions as training_actions

    assert motor_actions.BUTTONS == training_actions.BUTTONS
    assert motor_actions.MOVEMENT_KEYS == training_actions.MOVEMENT_KEYS
    mq, tq = CameraQuantizer(), training_actions.CameraQuantizer()
    grid = np.linspace(-15, 15, 301)
    assert np.array_equal(mq.encode(grid), tq.encode(grid))
    assert np.allclose(mq.bin_centres(), tq.bin_centres())
    ms, ts = ActionSpace(), training_actions.ActionSpace()
    for keys in (KeyState(), KeyState(forward=True, jump=True), KeyState(attack=True, sneak=True)):
        for cam in ((0.0, 0.0), (3.3, -7.9), (-12.0, 1.0)):
            for hot in (None, 4):
                a = PolicyAction(keys=keys, camera=cam, hotbar=hot)
                ta = training_actions.PolicyAction(keys=keys, camera=cam, hotbar=hot)
                assert ms.encode(a).buttons == ts.encode(ta).buttons
                assert ms.encode(a).camera == ts.encode(ta).camera
                e = ms.encode(a)
                assert ms.decode(e.buttons, e.camera).model_dump() == ts.decode(e.buttons, e.camera).model_dump()


class FakeClock:
    """Monotonic clock advanced by a fixed step per read, with optional slow inference."""

    def __init__(self, step=0.001):
        self.t = 0.0
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t


class SlowPolicy(ScriptedPolicy):
    def __init__(self, clock, delay_s, **kw):
        super().__init__([ActionChunk.of(FWD)], loop=True, **kw)
        self.clock = clock
        self.delay_s = delay_s

    async def act(self, inp):
        self.clock.t += self.delay_s
        return await super().act(inp)


class LongChunk:
    name = "bad"
    needs_frames = False

    def availability(self):
        raise NotImplementedError

    async def reset(self, instruction):
        return None

    async def act(self, inp):
        class Out:
            chunk = type("C", (), {"actions": (FWD, FWD, FWD)})()
            done = False

        return Out()


async def _run(rig, policy, *, goal=None, clock=None, max_steps=40, extras=None):
    r = await rig(flat_world(seed=1, half=30), tier=TimingTier.REALTIME, **(extras or {}))
    skill = PolicySkill(policy, goal=goal, clock=clock or FakeClock(), max_steps=max_steps, sleep=lambda s: None)
    call = SkillCall(skill=skill.spec.name, tick_budget=2000, issued_by=Issuer.TEST, stage_epoch=0)
    r.lease.release()
    ctx, lease = await r.h.context(call)
    out = await run_skill_call(skill, ctx)
    return r, ctx, skill, out


async def test_policy_skill_streams_actions_and_records_latency(rig):
    policy = ScriptedPolicy([ActionChunk.of(FWD, FWD)] * 10)
    r, ctx, skill, out = await _run(rig, policy)
    assert out.status is OutcomeStatus.UNVERIFIED  # done, but no goal check: never claimed as success
    assert skill.stats["steps"] == 10 and skill.stats["ticks"] == 20 and skill.stats["done"]
    assert r.player.z > 3.0  # it walked forward for 20 ticks
    mon = ctx.extras["latency"]
    assert isinstance(mon, LatencyMonitor)
    assert mon.summary()["motor_inference"]["n"] == 10 and mon.summary()["motor_e2e"]["n"] == 10
    assert all(isinstance(c, PolicyInput) and c.frame is None for c in policy.calls)
    assert r.player.keys == KeyState()  # released at the end


async def test_policy_goal_check_gives_evidence(rig):
    policy = ScriptedPolicy([ActionChunk.of(FWD, FWD)] * 5)

    def goal(snap):
        pos = snap.position
        if pos is not None and pos.z > 1.5:
            return snap.f3_evidence(f"walked to z {pos.z:.2f}")
        return None

    r, ctx, skill, out = await _run(rig, policy, goal=goal)
    assert out.status is OutcomeStatus.SUCCEEDED and out.evidence


async def test_latency_alarm_runs_safe_idle_then_stops(rig):
    clock = FakeClock()
    policy = SlowPolicy(clock, delay_s=0.25)
    r, ctx, skill, out = await _run(rig, policy, clock=clock)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.latency_alarm"
    assert skill.stats["alarms"] == 3 and skill.stats["ticks"] == 0  # stale chunks were never applied
    mon = ctx.extras["latency"]
    assert mon.alarms[Layer.MOTOR_E2E] == 3


async def test_chunks_longer_than_two_ticks_are_refused(rig):
    r, ctx, skill, out = await _run(rig, LongChunk())
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.chunk_too_long"


async def test_a_pixel_policy_without_frames_is_unavailable(rig):
    policy = ScriptedPolicy([ActionChunk.of(FWD)], needs_frames=True)
    r, ctx, skill, out = await _run(rig, policy)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.not_configured"


async def test_unloaded_vpt_policy_skill_is_unavailable(rig):
    r, ctx, skill, out = await _run(rig, VptPolicy(), extras={"frame_source": object()})
    assert out.status is OutcomeStatus.UNAVAILABLE


def test_register_adds_the_policy_skill():
    reg = SkillRegistry()
    names = register(reg, policy=ScriptedPolicy([ActionChunk.of(FWD)]))
    assert "motor.policy_run" in names and "motor.policy_run" in reg
    spec = reg.get("motor.policy_run").spec
    assert spec.realtime_safe_idle and "sprint" in spec.gate_tags
