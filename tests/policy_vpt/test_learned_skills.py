"""The learned task skills on the simulator with a fake model: goal checks, the safety
wrapper, abort conditions, the three timing modes, settings, registration hooks."""

from types import SimpleNamespace

import numpy as np
import pytest

from rsg.bodies.sim.testkit import flat_world, give, place_player, set_block
from rsg.core.body import KeyState
from rsg.core.observation import Detection, ScreenType
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillRegistry
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor import MotorConfig, register
from rsg.motor.context import MotorContext
from rsg.motor.policy.actions import PolicyAction
from rsg.policy_vpt.policy import NativeVptPolicy
from rsg.policy_vpt.safety import AbortWatch, TaskActionFilter, TaskSafety, LOG_BLOCKS
from rsg.policy_vpt.skills import TASK_NAMES, TASKS, LearnedTaskSkill
from rsg.policy_vpt.testing import FakeVptModel, StaticFrameSource, fake_spec

FOV70 = {"motor_config": MotorConfig(fov_deg=70.0)}
ATTACK = PolicyAction(keys=KeyState(attack=True))
FWD = PolicyAction(keys=KeyState(forward=True))


def task(name):
    return next(t for t in TASKS if t.name == name)


def tree_world(block="minecraft:oak_log"):
    w = flat_world(seed=1, half=20)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    for dy in range(4):
        set_block(w, 0, 70 + dy, 2, block)
    return w


def policy_of(script, **kw):
    model = FakeVptModel(script, **kw)
    return NativeVptPolicy(fake_spec(), model=model), model


async def run(h, name, params=None, *, policy=None, budget=None, **extras):
    skill = LearnedTaskSkill(policy, task(name), sleep=lambda s: None)
    extras = {"frame_source": StaticFrameSource(), **FOV70, **extras}
    out = await h.run_skill(skill, params or {}, tick_budget=budget, **extras)
    return out, skill


# -- goal checks --------------------------------------------------------------------------------------------------
async def test_chop_tree_succeeds_only_when_the_hotbar_shows_a_log(harness):
    h = await harness(tree_world())
    pol, model = policy_of([ATTACK])
    out, skill = await run(h, "policy.chop_tree", {"logs": 1}, policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert out.evidence and "logs: 0 -> 1" in out.evidence[0].summary
    st = skill.stats
    assert st["mode"] == "realtime" and st["attack_ticks"] > 0 and st["breaks_seen"] >= 1
    assert st["progress"]["now"] == 1 and model.resets == 1 and model.firsts[0]
    assert h.world.player.keys == KeyState()  # released at the end


async def test_attack_on_a_block_the_task_does_not_allow_is_vetoed(harness):
    h = await harness(tree_world("minecraft:oak_planks"))
    pol, _ = policy_of([ATTACK])
    out, skill = await run(h, "policy.chop_tree", {"max_ticks": 60}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.budget_exhausted"
    assert skill.stats["vetoes"]["task.attack_block_not_allowed"] > 0 and skill.stats["attack_ticks"] == 0
    assert skill.stats["ticks"] == 60


async def test_explore_needs_f3_distance(harness):
    w = flat_world(seed=1, half=30)
    h = await harness(w)
    pol, _ = policy_of([FWD])
    out, skill = await run(h, "policy.explore", {"distance": 6}, policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED and "moved" in out.evidence[0].summary
    assert skill.stats["progress"]["best"] >= 6


async def test_mine_stone_needs_a_pickaxe(harness):
    h = await harness(flat_world(seed=1))
    pol, _ = policy_of([ATTACK])
    out, _ = await run(h, "policy.mine_stone", policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.missing_tool"


async def test_mine_stone_with_a_pickaxe_gets_cobblestone(harness):
    w = flat_world(seed=1, half=20)
    give(w, ("minecraft:wooden_pickaxe", 1))
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    for dy in range(3):
        set_block(w, 0, 70 + dy, 2, "minecraft:stone")
    h = await harness(w)
    pol, _ = policy_of([ATTACK])
    out, skill = await run(h, "policy.mine_stone", policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert skill.stats["tool"] == "minecraft:wooden_pickaxe"


# -- the safety wrapper -------------------------------------------------------------------------------------------
async def test_drop_use_and_inventory_never_reach_the_body(harness):
    w = flat_world(seed=1, half=20)
    give(w, ("minecraft:dirt", 5))
    h = await harness(w)
    bad = PolicyAction(keys=KeyState(use=True, sprint=True), drop=True, inventory=True, hotbar=4)
    pol, _ = policy_of([bad])
    out, skill = await run(h, "policy.explore", {"max_ticks": 40, "distance": 30}, policy=pol)
    v = skill.stats["vetoes"]
    assert v["task.drop"] == 40 and v["task.use"] == 40 and v["task.inventory"] == 40 and v["task.hotbar"] == 40
    snap_inv = [s for s in h.world.player.inventory.main if s is not None]
    assert sum(s.count for s in snap_inv if s.item == "minecraft:dirt") == 5  # nothing dropped or placed
    assert h.world.player.screen_special is None or not h.world.player.in_gui


def _snap(**kw):
    base = dict(f3=object(), targeted_block=BlockPos(0, 71, 2), targeted_block_id="minecraft:oak_log", detections=(), position=Vec3(0.5, 70.0, 0.5))
    base.update(kw)
    return SimpleNamespace(**base)


async def test_task_filter_rules(harness):
    h = await harness(flat_world(seed=1))
    ctx, lease = await h.context(SimpleNamespace(skill="t", params={}, tick_budget=10, call_id="x"))  # type: ignore[arg-type]
    mc = MotorContext(ctx)
    f = TaskActionFilter(mc, TaskSafety(attack_blocks=LOG_BLOCKS, allow_sprint=False))
    a = PolicyAction(keys=KeyState(attack=True, sprint=True, forward=True))
    out = f.apply(a, _snap())
    assert out.keys.attack and not out.keys.sprint and out.keys.forward
    assert not f.apply(a, _snap(targeted_block_id="minecraft:chest")).keys.attack
    assert not f.apply(a, _snap(targeted_block=None)).keys.attack
    assert not f.apply(a, _snap(targeted_block=BlockPos(0, 71, 9))).keys.attack  # F3 shows it, but out of reach
    assert not f.apply(a, _snap(position=None)).keys.attack  # reach unverifiable
    held = PolicyAction(keys=KeyState(attack=True))
    small = f.guard_chunk([held.model_copy(update={"camera": (1.6, 1.6)})] + [held] * 3)
    assert all(t.keys.attack for t in small)  # a one-bin nudge keeps the checked target
    big = f.guard_chunk([held.model_copy(update={"camera": (3.2, 0.0)})] + [held] * 3)
    assert not any(t.keys.attack for t in big)  # turned off the checked view: no blind attack
    rep = f.guard_chunk([held.model_copy(update={"camera": (1.6, 0.0)})] * 4)
    assert [t.keys.attack for t in rep] == [True, False, False, False]  # "repeat" accumulates
    zp = Detection(cls="entity.minecraft.zombified_piglin", yaw_offset_deg=2.0, pitch_offset_deg=1.0, distance_est=2.0, confidence=0.9)
    assert not f.apply(a, _snap(detections=(zp,))).keys.attack
    far = zp.model_copy(update={"distance_est": 30.0})
    assert f.apply(a, _snap(detections=(far,))).keys.attack
    ender = Detection(cls="entity.minecraft.enderman", yaw_offset_deg=12.0, pitch_offset_deg=0.0, distance_est=20.0, confidence=0.9)
    turn = PolicyAction(camera=(10.0, 0.0))
    assert f.apply(turn, _snap(detections=(ender,))).camera == (0.0, 0.0)
    assert f.apply(PolicyAction(camera=(-10.0, 0.0)), _snap(detections=(ender,))).camera == (-10.0, 0.0)
    assert {"task.attack_block_not_allowed", "task.attack_no_target_block", "task.attack_target_out_of_reach", "task.attack_view_moved", "task.attack_entity_near_crosshair", "task.camera_toward_enderman"} <= {f"task.{k}" for k in f.vetoes}
    lease.release()


def test_abort_watch_rules():
    safety = TaskSafety()
    start = SimpleNamespace(health=20.0, position=Vec3(0, 70, 0))

    def s(**kw):
        base = dict(dead=False, screen_type=ScreenType.IN_GAME, dimension=Dimension.OVERWORLD, health=20.0, position=Vec3(0, 70, 0), hazards=(), detections=())
        base.update(kw)
        return SimpleNamespace(**base)

    w = AbortWatch(start, safety)  # type: ignore[arg-type]
    assert w.check(s()) is None
    assert w.check(s(health=17.5))[0] == "policy.aborted_damage"
    assert AbortWatch(start, safety).check(s(screen_type=ScreenType.CHAT))[0] == "policy.aborted_screen"  # type: ignore[arg-type]
    assert AbortWatch(start, safety).check(s(dimension=Dimension.NETHER))[0] == "policy.wrong_dimension"  # type: ignore[arg-type]
    assert AbortWatch(start, safety).check(s(position=Vec3(0, 65, 0)))[0] == "policy.aborted_hazard"  # type: ignore[arg-type]
    z = Detection(cls="entity.minecraft.zombie", distance_est=5.0, confidence=0.9)
    assert AbortWatch(start, safety).check(s(detections=(z,)))[0] == "policy.aborted_hostile"  # type: ignore[arg-type]


async def test_damage_stops_the_skill_with_keys_released(harness):
    w = flat_world(seed=1, half=30)
    h = await harness(w)

    def script(img, step):
        if step == 5:
            w.player.health -= 4.0
        return FWD

    pol, _ = policy_of(script)
    out, skill = await run(h, "policy.explore", {"distance": 100}, policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.aborted_damage"
    assert w.player.keys == KeyState()


async def test_overworld_only(harness):
    w = flat_world(seed=1, dim=Dimension.NETHER)
    h = await harness(w)
    pol, _ = policy_of([FWD])
    out, _ = await run(h, "policy.explore", policy=pol)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.wrong_dimension"


async def test_fov_mismatch_is_refused_in_the_realtime_tier(harness):
    h = await harness(tree_world())
    pol, _ = policy_of([ATTACK])
    skill = LearnedTaskSkill(pol, task("policy.chop_tree"), sleep=lambda s: None)
    out = await h.run_skill(skill, {}, frame_source=StaticFrameSource(), motor_config=MotorConfig(fov_deg=110.0))
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.settings_mismatch"
    out = await h.run_skill(skill, {"settings": "ignore"}, frame_source=StaticFrameSource(), motor_config=MotorConfig(fov_deg=110.0))
    assert out.status is OutcomeStatus.SUCCEEDED and skill.stats["setup"]["fov"] == 110.0


async def test_frames_are_required(harness):
    h = await harness(tree_world())
    pol, _ = policy_of([ATTACK])
    skill = LearnedTaskSkill(pol, task("policy.chop_tree"), sleep=lambda s: None)
    out = await h.run_skill(skill, {}, **FOV70)
    assert out.status is OutcomeStatus.UNAVAILABLE


# -- timing modes --------------------------------------------------------------------------------------------------
async def test_pause_tier_thinks_while_paused_and_mines_without_pausing(harness):
    w = tree_world()
    h = await harness(w, tier=TimingTier.PAUSE)
    paused_at_decision = []

    def script(img, step):
        paused_at_decision.append(h.clock.paused)
        return FWD if step < 2 else ATTACK

    set_block(w, 0, 70, 4, "minecraft:oak_log")  # the first two decisions walk; then the log is in reach
    pol, _ = policy_of(script)
    out, skill = await run(h, "policy.chop_tree", policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    st = skill.stats
    assert st["mode"] == "pause_chunked" and st["chunk_ticks"] == 4
    assert paused_at_decision[:3] == [True, True, True]  # walking chunks: inference while paused (no IGT)
    assert any(not p for p in paused_at_decision[3:])  # mining: the attack is held through the next inference
    assert st["pauses"] >= 3 and st["unpaused_infer_ms"] >= 0.0
    assert not h.clock.paused  # the skill resumed its own pause


async def test_pause_tier_unpaused_inference_holds_only_the_attack(harness):
    w = tree_world()
    h = await harness(w, tier=TimingTier.PAUSE)
    seen = []

    def script(img, step):
        seen.append((h.clock.paused, h.world.player.attack_held, h.world.player.keys.forward))
        return PolicyAction(keys=KeyState(attack=True, forward=True))

    pol, _ = policy_of(script)
    out, _ = await run(h, "policy.chop_tree", policy=pol)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    running = [(att, fwd) for paused, att, fwd in seen if not paused]
    assert running and all(att and not fwd for att, fwd in running)


class FakeTicker:
    def __init__(self, body):
        self.body = body
        self.frozen = False
        self.steps = 0
        self.calls = []

    async def freeze(self):
        self.frozen = True
        self.calls.append("freeze")

    async def step(self, n):
        assert self.frozen
        self.steps += n
        await self.body.wait_ticks(n)

    async def unfreeze(self):
        self.frozen = False
        self.calls.append("unfreeze")


async def test_tick_stepped_mode(harness):
    h = await harness(tree_world())
    ticker = FakeTicker(h.body)
    pol, _ = policy_of([ATTACK])
    out, skill = await run(h, "policy.chop_tree", policy=pol, tick_stepper=ticker)
    assert out.status is OutcomeStatus.SUCCEEDED
    assert skill.stats["mode"] == "tick_stepped" and ticker.steps == skill.stats["ticks"] > 0
    assert ticker.calls == ["freeze", "unfreeze"]


async def test_slow_inference_trips_the_latency_alarm_in_realtime(harness):
    h = await harness(tree_world())

    class Clock:
        t = 0.0

        def __call__(self):
            self.t += 0.001
            return self.t

    clock = Clock()

    def script(img, step):
        clock.t += 0.3  # 300 ms per decision
        return ATTACK

    pol, _ = policy_of(script)
    skill = LearnedTaskSkill(pol, task("policy.chop_tree"), sleep=lambda s: None, clock=clock)
    out = await h.run_skill(skill, {}, frame_source=StaticFrameSource(), **FOV70)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.latency_alarm"
    assert skill.stats["alarms"] == 3 and skill.stats["ticks"] == 0


# -- registration hooks ------------------------------------------------------------------------------------------------
def test_motor_register_adds_the_task_skills():
    pol, _ = policy_of([FWD])
    reg = SkillRegistry()
    names = register(reg, policy=pol)
    assert set(TASK_NAMES) <= set(names) and "motor.policy_run" in names
    pol.task_skills_only = True
    reg2 = SkillRegistry()
    names2 = register(reg2, policy=pol)
    assert set(TASK_NAMES) <= set(names2) and "motor.policy_run" not in names2
    spec = reg.get("policy.mine_stone").spec
    assert spec.realtime_safe_idle and "lava_adjacent" in spec.gate_tags and spec.params_model is not None


def test_vpt_policy_delegates_native_checkpoints(tmp_path):
    from rsg.motor.policy.vpt import VptPolicy

    vpt = tmp_path / "vpt"
    vpt.mkdir()
    (vpt / "2x.model").write_bytes(b"x")
    w = vpt / "rl-from-early-game-2x.weights"
    w.write_bytes(b"x")
    p = VptPolicy(weights_path=w)
    assert p.native is not None and p.availability().availability.value == "untested"
    assert [s.spec.name for s in p.task_skills()] == list(TASK_NAMES)
    assert VptPolicy(weights_path=tmp_path / "x.pt").native is None


def test_runner_builds_the_native_backend_in_the_pause_tier(tmp_path, monkeypatch):
    from rsg.core.config import Settings
    from rsg.core.events import EventBus
    from rsg.core.ruleset import ProcessRole, RunMode, Ruleset
    from rsg.runner.stack import build_motor_policy

    vpt = tmp_path / "vpt"
    vpt.mkdir()
    (vpt / "2x.model").write_bytes(b"x")
    w = vpt / "rl-from-early-game-2x.weights"
    w.write_bytes(b"x")
    loaded = []
    monkeypatch.setattr(NativeVptPolicy, "load", lambda self: loaded.append(self.spec.label))
    s = Settings(models={"policy_weights_path": str(w)})
    pt = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST, tier=TimingTier.PAUSE)
    pol = build_motor_policy(s, pt, EventBus(run_id="t"))
    assert pol is not None and pol.task_skills_only and loaded
    assert build_motor_policy(Settings(), pt, EventBus(run_id="t")) is None
