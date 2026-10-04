"""The motor.* skills: registration, gate tags, params, and end-to-end runs through the executor."""

import pytest
from pydantic import ValidationError

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import flat_world, give, set_block
from rsg.core.catalogs import load_gate_catalog
from rsg.core.outcome import Issuer, OutcomeStatus, SkillCall
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode, TimingTier
from rsg.core.skill import SkillRegistry
from rsg.motor import MOTOR_SKILL_NAMES, MOTOR_SKILLS, register_motor_skills

# docs/MODULES.md "Gate tag vocabulary"
VOCABULARY = {
    "uses_bed", "melee_crystal", "attack_dragon", "hide", "enter_fountain", "shelter", "jump_near_dragon", "jump_attack",
    "stand_on_pillar", "climb_pillar", "pearl_throw", "leave_pillar_ring", "look_horizon_move", "look_at_enderman",
    "wear_pumpkin", "sword", "deflect_fireball", "approach_piglins", "barter", "enter_bastion", "loot_bastion",
    "enter_treasure_room", "open_chest", "break_chest", "break_gold_block", "mine_nether_gold", "attack_piglin",
    "melee_wither_skeleton", "fight_blaze_open", "attack_golem", "melee", "combat", "dig_down_1x1",
    "break_block_underfoot", "break_block_overhead", "unsneaked_move_near_edge", "sprint", "lava_adjacent",
    "cross_open_lava_unwalled", "tunnel_1x2_plain", "boat_drop", "place_flammable_near_lava", "place_lava_frame_cell",
    "shelter_1x1", "store_irreplaceables",
}


def by_name(name):
    return next(s for s in MOTOR_SKILLS if s.spec.name == name)


def test_registration_and_names():
    reg = SkillRegistry()
    names = register_motor_skills(reg)
    assert names == list(MOTOR_SKILL_NAMES) and len(set(names)) == len(names)
    assert all(n.startswith("motor.") for n in names)
    for n in ("motor.look_to", "motor.align_on_eye", "motor.break_block", "motor.place_block", "motor.walk_to", "motor.staircase_down", "motor.staircase_up", "motor.pillar_up", "motor.sneak_bridge", "motor.tunnel", "motor.select_item", "motor.use_item", "motor.eat", "motor.throw", "motor.read_full_inventory", "motor.craft", "motor.smelt", "motor.chest_put", "motor.chest_take", "motor.sweep", "motor.set_fov"):
        assert n in reg
    for spec in reg.specs():
        assert spec.realtime_safe_idle
        assert spec.default_tick_budget <= spec.max_tick_budget


def test_gate_tags_are_from_the_vocabulary_and_never_the_always_on_gates():
    always = {t for g in load_gate_catalog() if g.predicate == "core.always" and tuple(g.applies_in) == ("any",) for t in g.removes_tags}
    for s in MOTOR_SKILLS:
        assert set(s.spec.gate_tags) <= VOCABULARY, s.spec.name
        # a skill tagged with an everywhere-always-active gate's tag could never be offered
        assert not set(s.spec.gate_tags) & always, s.spec.name
    assert "tunnel_1x2_plain" in by_name("motor.tunnel_1x2").spec.gate_tags
    assert "tunnel_1x2_plain" not in by_name("motor.tunnel").spec.gate_tags
    assert {"climb_pillar", "stand_on_pillar"} <= set(by_name("motor.pillar_up").spec.gate_tags)
    assert "pearl_throw" in by_name("motor.throw").spec.gate_tags
    assert {"open_chest", "store_irreplaceables"} <= set(by_name("motor.chest_put").spec.gate_tags)


def test_gated_skills_are_removed_by_their_gates():
    gates = {g.id: g for g in load_gate_catalog()}
    assert gates["gate.nether.walled_crossings"].targets(by_name("motor.tunnel_1x2").spec)
    assert not gates["gate.nether.walled_crossings"].targets(by_name("motor.tunnel").spec)
    assert gates["gate.end.never_pearl_over_void"].targets(by_name("motor.throw").spec)
    assert gates["gate.dragon.never_on_pillar_while_flying"].targets(by_name("motor.pillar_up").spec)
    assert gates["gate.piglin.no_container_or_gold_near"].targets(by_name("motor.chest_take").spec)


def test_params_are_validated():
    place = by_name("motor.place_block").spec
    with pytest.raises(ValidationError):
        place.validate_params({"x": 0, "y": 69, "z": 2, "face": "up", "item": "minecraft:white_bed"})
    with pytest.raises(ValidationError):
        place.validate_params({"x": 0, "y": 69, "z": 2, "face": "up", "item": "minecraft:iron_sword"})
    with pytest.raises(ValidationError):
        place.validate_params({"x": 0, "y": 69, "z": 2, "face": "sideways", "item": "minecraft:dirt"})
    with pytest.raises(ValidationError):
        by_name("motor.look_to").spec.validate_params({"yaw": 0, "pitch": 120})
    with pytest.raises(ValidationError):
        by_name("motor.pillar_up").spec.validate_params({"n": 100, "item": "minecraft:dirt"})
    with pytest.raises(ValueError):
        by_name("motor.read_full_inventory").spec.validate_params({"x": 1})
    ok = by_name("motor.craft").spec.validate_params({"item": "minecraft:bucket", "station": [0, 70, 2]})
    assert ok["station"] == [0, 70, 2]


async def test_end_to_end_runs_credit_only_in_the_offline_mode():
    w = flat_world(seed=3)
    give(w, ("minecraft:cobblestone", 8), ("minecraft:stone_pickaxe", 1), ("minecraft:oak_log", 2))
    set_block(w, 0, 70, 2, "minecraft:stone")
    h = await SimHarness.create(w, tier=TimingTier.PAUSE)
    out = await h.run_skill(by_name("motor.break_block"), {"x": 0, "y": 70, "z": 2, "tool": "minecraft:stone_pickaxe"})
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert all(e.provenance is Provenance.SIM for e in out.evidence)
    assert out.credited_in(RunMode.OFFLINE_SIM) and not out.credited_in(RunMode.RULESET_PAUSE)
    out = await h.run_skill(by_name("motor.place_block"), {"x": 0, "y": 69, "z": 2, "face": "up", "item": "minecraft:cobblestone"})
    assert out.status is OutcomeStatus.SUCCEEDED and out.ledger_deltas[0].delta == -1
    out = await h.run_skill(by_name("motor.walk_to"), {"x": 4.5, "z": -3.5})
    assert out.status is OutcomeStatus.SUCCEEDED
    out = await h.run_skill(by_name("motor.craft"), {"item": "minecraft:oak_planks", "n": 4})
    assert out.status is OutcomeStatus.SUCCEEDED and w.player.inventory.count("minecraft:oak_planks") == 4
    out = await h.run_skill(by_name("motor.read_full_inventory"))
    assert out.status is OutcomeStatus.SUCCEEDED
    out = await h.run_skill(by_name("motor.break_block"), {"x": 4, "y": 69, "z": -4})
    assert out.status is OutcomeStatus.FAILED and out.reason == "motor.refused_underfoot"
    assert not h.clock.paused


async def test_tick_budget_and_safe_idle():
    w = flat_world(seed=4, half=40)
    h = await SimHarness.create(w, tier=TimingTier.REALTIME)
    out = await h.run_skill(by_name("motor.walk_to"), {"x": 35.5, "z": 35.5}, tick_budget=20)
    assert out.status in (OutcomeStatus.FAILED, OutcomeStatus.CANCELLED) and out.reason == "core.timeout"
    assert w.player.keys.forward is False
    ctx, lease = await h.context(SkillCall(skill="motor.walk_to", params={"x": 1.0, "z": 1.0}, tick_budget=10, issued_by=Issuer.TEST, stage_epoch=0))
    await by_name("motor.walk_to").safe_idle(ctx)
    await ctx.body.wait_ticks(1)
    assert w.player.keys.sneak and not w.player.keys.forward
    lease.release()
