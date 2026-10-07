"""StepCompiler against the real skill registry: every op compiles, guards, feasibility ([R2], [R8])."""

import pytest

from rsg.commander.compile import FrameGeometry, StepCompiler
from rsg.commander.dsl import OPS, Step, parse_args, parse_guard
from rsg.commander.macros import install_commander_skills
from rsg.commander.memory import CommanderMemory, fingerprint
from rsg.core.predicates import default_registry
from rsg.core.units import Dimension, Facing, Vec3
from rsg.gates.testing import inventory
from rsg.supervisor.testing import sup_view

ARGS = {
    "goto": "target=xyz:100/64/-20 tol=2",
    "walk_bearing": "yaw_deg=90 blocks=16",
    "approach": "target=xyz:10/64/10 stop_within=3 expect_block=#logs",
    "look_around": "views=4",
    "gather": "item=#logs count=5",
    "mine_down": "target_y_min=55 target_y_max=62",
    "tunnel": "heading=0 n=8",
    "craft": "items=stone_pickaxe:1,stone_axe:1",
    "smelt": "item=iron_ingot n=3",
    "place": "block=cobblestone target=xyz:1/64/1",
    "bucket": "action=fill fluid=water",
    "loot": "structure=village",
    "find_structure": "want=bastion",
    "barter": "target_pearls=12",
    "pearls_endermen": "target_pearls=12",
    "blaze_rods": "target_rods=7",
    "craft_eyes": "target=12",
    "dig_to_stronghold": "x=100 z=200",
    "dragon": "mode=melee",
    "shelter": "mode=seal",
    "fight": "target_cls=zombie",
    "pillar": "n=3",
    "wait": "seconds=5",
    "reread": "fields=inventory,f3",
    "use_skill": "skill=overworld.loot_village",
}


@pytest.fixture(scope="module")
def registry():
    from rsg.runner.registry import build_skill_registry

    reg = build_skill_registry()
    install_commander_skills(reg)
    return reg


def view(**kw):
    base = dict(
        phase="overworld_kit",
        position=Vec3(0.5, 64.0, 0.5),
        dimension=Dimension.OVERWORLD,
        facing=Facing(0.0, 0.0),
        inventory_snapshot=inventory({"minecraft:stone_pickaxe": 1, "minecraft:flint_and_steel": 1, "minecraft:bucket": 1, "minecraft:oak_log": 2}),
    )
    base.update(kw)
    return sup_view(200, **base)


def compiler(registry, memory=None):
    return StepCompiler(registry, memory or CommanderMemory(), predicates=default_registry())


def test_every_op_compiles_against_the_real_registry(registry):
    c = compiler(registry)
    v = view()
    for op in OPS:
        step = Step(op=op, args=parse_args(op, ARGS.get(op, "")), budget_s=OPS[op].budget[0])
        plan, errs = c.compile_step(step, v)
        assert not errs and plan is not None, (op, errs)
        for call in plan.calls:
            assert call.skill in registry, (op, call.skill)
            assert not call.skill.startswith(("motor.", "reflex.")), (op, call.skill)


def test_gather_count_is_a_total_and_the_expect_follows(registry):
    plan, _ = compiler(registry).compile_step(Step(op="gather", args=parse_args("gather", "item=#logs count=5"), budget_s=60), view())
    assert plan.calls[0].params["count"] == 3  # 2 held, 5 wanted
    assert plan.calls[0].params["item"] == "minecraft:oak_log"  # keep the wood type already held
    assert plan.expects[0].clause() == "has_item(#logs,5)"


def test_guards_only_accepted_kinds_and_defaults_only_tightened(registry):
    c = compiler(registry)
    errs: list[str] = []
    step = Step(op="goto", args=parse_args("goto", "target=xyz:50/64/0"), budget_s=30, guards=(parse_guard("no_progress(30s,0.5b)"),))
    plan, errs = c.compile_step(step, view())
    g = next(g for g in plan.guards if g.guard == "no_progress")
    assert (g.seconds, g.blocks) == (8.0, 2.0)  # looser than the default: clamped to it
    step2 = step.model_copy(update={"guards": (parse_guard("no_progress(2s,9b)"),)})
    g2 = next(g for g in c.compile_step(step2, view())[0].guards if g.guard == "no_progress")
    assert (g2.seconds, g2.blocks) == (4.0, 4.0)  # tighter, but at most 2x
    bad = Step(op="craft", args=parse_args("craft", "items=stick:4"), budget_s=30, guards=(parse_guard("no_progress(6s,1b)"),))
    plan, errs = c.compile_step(bad, view())
    assert plan is None and "not accepted by craft" in errs[0]


def test_feasibility_catches_missing_tools_and_repeated_failures(registry):
    mem = CommanderMemory()
    c = compiler(registry, mem)
    v = view(inventory_snapshot=inventory({"minecraft:oak_log": 3}))
    plan, _ = c.compile_step(Step(op="mine_down", args=parse_args("mine_down", ""), budget_s=60), v)
    errs = c.feasibility(plan, v)
    assert any("needs a pickaxe" in e for e in errs)
    # a pickaxe promised by an earlier step's expectation satisfies a later step
    assert not c.feasibility(plan, v, promised={"minecraft:wooden_pickaxe"}, first=False)
    # (skill, reason class, target cell) failed twice with the same state: infeasible until the cause changes
    v2 = view()
    plan2, _ = c.compile_step(Step(op="spawn_survey", args={}, budget_s=30), v2)
    fp = fingerprint(v2)
    for _ in range(2):
        mem.note_failure(plan2.failure_key("perception_unknown_x"), "overworld.perception_unknown", fp, 10.0)
    assert any(e.startswith("avoid:") for e in c.feasibility(plan2, v2))
    v3 = view(inventory_snapshot=inventory({"minecraft:iron_pickaxe": 1}))  # the state changed
    assert not any(e.startswith("avoid:") for e in c.feasibility(plan2, v3))


def test_perception_failures_do_not_count_against_the_plan(registry):
    mem = CommanderMemory()
    c = compiler(registry, mem)
    v = view()
    plan, _ = c.compile_step(Step(op="spawn_survey", args={}, budget_s=30), v)
    for _ in range(3):
        mem.note_failure(plan.failure_key("perception"), "verify.unknown", fingerprint(v), 1.0)
    assert not c.feasibility(plan, v)


def test_marks_and_cells_resolve_to_bearings(registry):
    geom = FrameGeometry(768, 432, yaw=0.0, pitch=0.0, hfov_deg=90.0, marks={"B": (768.0, 216.0, 10.0)})
    c = compiler(registry)
    v = view()
    plan, errs = c.compile_step(Step(op="approach", args=parse_args("approach", "target=mark:B stop_within=2"), budget_s=30), v, geom=geom)
    assert not errs
    # the right image edge at hfov 90 is 45 degrees clockwise of south (yaw 45 -> -X, +Z)
    assert plan.target.yaw == pytest.approx(45.0, abs=0.5)
    assert plan.target.x < 0 and plan.target.z > 0
    plan, errs = c.compile_step(Step(op="approach", args=parse_args("approach", "target=cell:a1"), budget_s=30), v, geom=geom)
    assert not errs and plan.target.yaw < 0
    _, errs = c.compile_step(Step(op="approach", args=parse_args("approach", "target=mark:H"), budget_s=30), v, geom=geom)
    assert "not on the frame" in errs[0]


def test_use_skill_never_reaches_the_motor_base(registry):
    _, errs = compiler(registry).compile_step(Step(op="use_skill", args=parse_args("use_skill", "skill=motor.walk_to x=1 z=2"), budget_s=30), view())
    assert errs and "RC-S11" in errs[0]


def test_risk_and_critic_model(registry):
    c = compiler(registry)
    p, _ = c.compile_step(Step(op="enter_portal", args={}, budget_s=15), view())
    assert p.risky and p.critic_model == "opus"  # the first Nether entry gets the Opus critic
    p, _ = c.compile_step(Step(op="enter_portal", args={}, budget_s=15), view(), firsts={"nether": True})
    assert p.critic_model == "sonnet"
    p, _ = c.compile_step(Step(op="pillar", args={"n": 2}, budget_s=10), view())
    assert not p.risky
    p, _ = c.compile_step(Step(op="bucket", args=parse_args("bucket", "action=pour fluid=lava"), budget_s=10), view())
    assert p.risky and p.critic_model == "opus"


def test_wide_goto_and_approach_tolerances_are_clamped_to_walk_to(registry):
    # live S1 2026-10-07: 'goto target=L2 tol=4' failed WalkParams (tol <= 3) and cost a repair call
    c = compiler(registry)
    plan, errs = c.compile_step(Step(op="goto", args=parse_args("goto", "target=xyz:50/64/0 tol=4"), budget_s=60), view())
    assert not errs and plan is not None, errs
    assert plan.calls[0].params["tol"] == 3.0
    assert plan.expects[0].blocks == 5.0  # the near() check keeps the wider tolerance
    plan, errs = c.compile_step(Step(op="approach", args=parse_args("approach", "target=xyz:50/64/0 stop_within=8"), budget_s=30), view())
    assert not errs and plan is not None, errs
    assert plan.calls[0].params["tol"] <= 3.0
