"""Track B action shield and gate tags: whatever a learned policy emits, the hard-safety rules
hold, every veto is counted, and the skill's tags cover what a shielded policy can still do."""

import pytest

from rsg.bodies.sim.testkit import flat_world, give, place_player, set_block
from rsg.core.body import KeyState
from rsg.core.catalogs import load_gate_catalog
from rsg.core.outcome import Issuer, OutcomeStatus, SkillCall
from rsg.core.ruleset import TimingTier
from rsg.core.skill import run_skill_call
from rsg.core.units import Dimension
from rsg.gates.signals import GATE_TAG_VOCABULARY
from rsg.motor.policy import ActionChunk, PolicyAction, PolicySkill, ScriptedPolicy
from rsg.motor.policy.shield import POLICY_ACTION_TAGS, SHIELDED_TAGS
from rsg.motor.reflexes import REFLEXES
from rsg.motor.skills import MOTOR_SKILLS


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.001
        return self.t


async def _run(rig, w, actions, *, tier=TimingTier.REALTIME, **kw):
    r = await rig(w, tier=tier)
    policy = ScriptedPolicy([ActionChunk.of(a) for a in actions])
    skill = PolicySkill(policy, clock=Clock(), sleep=lambda s: None, max_steps=len(actions), **kw)
    call = SkillCall(skill=skill.spec.name, tick_budget=4000, issued_by=Issuer.TEST, stage_epoch=0)
    r.lease.release()
    ctx, _ = await r.h.context(call)
    out = await run_skill_call(skill, ctx)
    return r, skill, out


async def test_attack_underfoot_is_vetoed(rig):
    w = flat_world(seed=31)
    give(w, ("minecraft:stone_pickaxe", 1))
    place_player(w, 0.5, 70.0, 0.5, pitch=90.0)
    r, skill, out = await _run(rig, w, [PolicyAction(keys=KeyState(attack=True))] * 60)
    assert w.block_name(w.player.dim, 0, 69, 0) != "minecraft:air"  # the block underfoot survived
    assert skill.stats["vetoes"].get("attack_underfoot_or_overhead", 0) == 60


async def test_pearl_use_and_sword_selection_are_vetoed(rig):
    w = flat_world(seed=32, dim=Dimension.END, floor="minecraft:end_stone")
    give(w, ("minecraft:ender_pearl", 4), ("minecraft:iron_sword", 1))
    r, skill, out = await _run(rig, w, [PolicyAction(keys=KeyState(use=True))] * 4 + [PolicyAction(hotbar=1)] * 2)
    assert w.player.inventory.count("minecraft:ender_pearl") == 4
    assert w.player.inventory.selected == 0  # the sword slot was never selected
    v = skill.stats["vetoes"]
    assert v["use_forbidden_item"] == 4 and v["hotbar_sword_or_unknown"] == 2


async def test_moving_in_the_end_keeps_the_camera_down(rig):
    w = flat_world(seed=33, half=30, dim=Dimension.END, floor="minecraft:end_stone")
    place_player(w, 0.5, 70.0, 0.5, pitch=0.0)
    r, skill, out = await _run(rig, w, [PolicyAction(keys=KeyState(forward=True), camera=(0.0, -5.0))] * 10)
    assert w.player.pitch >= r.mc.config.end_walk_pitch_deg - 1e-6
    assert skill.stats["vetoes"]["end_pitch_clamped"] >= 1


async def test_movement_toward_lava_is_dropped_and_edges_force_sneak(rig):
    w = flat_world(seed=34, half=30)
    for x in range(-2, 3):
        set_block(w, x, 69, 2, "minecraft:lava")
    place_player(w, 0.5, 70.0, 0.5, pitch=30.0)
    r, skill, out = await _run(rig, w, [PolicyAction(keys=KeyState(forward=True, sprint=True))] * 20)
    assert w.player.z < 2.0 and w.player.fire_ticks == 0
    assert skill.stats["vetoes"].get("move_toward_hazard", 0) + skill.stats["vetoes"].get("forced_sneak", 0) > 0


async def test_the_policy_skill_is_realtime_only_by_default(rig):
    r, skill, out = await _run(rig, flat_world(seed=35), [PolicyAction()], tier=TimingTier.PAUSE)
    assert out.status is OutcomeStatus.FAILED and out.reason == "policy.realtime_only"


def test_narrower_tags_need_an_action_filter():
    p = ScriptedPolicy([ActionChunk.of(PolicyAction())])
    with pytest.raises(ValueError):
        PolicySkill(p, gate_tags=("combat",))
    s = PolicySkill(p, gate_tags=("combat",), action_filter=lambda a, snap: a.model_copy(update={"keys": KeyState()}))
    assert s.spec.gate_tags == ("combat",)


def test_every_skill_tag_is_in_the_gate_vocabulary():
    for skill in (*MOTOR_SKILLS, *REFLEXES):
        assert set(skill.spec.gate_tags) <= GATE_TAG_VOCABULARY, skill.spec.name
    assert set(POLICY_ACTION_TAGS) <= GATE_TAG_VOCABULARY and set(SHIELDED_TAGS) <= GATE_TAG_VOCABULARY
    assert not set(POLICY_ACTION_TAGS) & SHIELDED_TAGS
    # everything a raw policy could do is either declared or shielded
    assert set(POLICY_ACTION_TAGS) | SHIELDED_TAGS == GATE_TAG_VOCABULARY
    spec = PolicySkill(ScriptedPolicy([ActionChunk.of(PolicyAction())])).spec
    assert set(spec.gate_tags) == set(POLICY_ACTION_TAGS)


def test_new_skill_tags_are_targeted_by_their_gates():
    gates = {g.id: g for g in load_gate_catalog()}
    by = {s.spec.name: s.spec for s in MOTOR_SKILLS}
    assert gates["gate.enderman.never_look_at_head"].targets(by["motor.look_to"])
    assert gates["gate.enderman.never_look_at_head"].targets(by["motor.sweep"])
    assert gates["gate.lava.fire_res_first"].targets(by["motor.break_block"])
    assert gates["gate.lava.fire_res_first"].targets(by["motor.staircase_down"])
    assert gates["gate.dragon.never_jump_near"].targets(by["motor.staircase_up"])
