"""2026-10-09 [portal-pure]: the step mechanics the portal path needs, one at a time (no model, no CLI).

* find_lava cave=true expects the record find_lava writes for cave lava (``cave_lava``), not ``lava_pool``;
* a build_portal whose prepare_pool stopped short (PARTIAL, e.g. ``portal.no_water``) ends with that reason: the cast
  is not run into the water gate, and the model reads the coded reason, not ``verify:milestone``;
* enter_portal with no target walks into the lit portal light_portal recorded (it held 10 s wherever the player stood).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rsg.commander.config import CommanderConfig
from rsg.commander.dsl import Step
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus, SkillCall
from rsg.supervisor.testing import evidence, inventory, sup_view

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def test_cave_find_lava_expects_the_cave_lava_record():
    from rsg.commander.compile import StepCompiler
    from rsg.commander.memory import CommanderMemory

    c = StepCompiler(None, CommanderMemory())
    cave = c.default_expects(Step(op="find_lava", args={"cave": True}, budget_s=60), None, None)
    surface = c.default_expects(Step(op="find_lava", args={}, budget_s=60), None, None)
    assert [(e.expect, e.kind) for e in cave] == [("landmark_recorded", "cave_lava")]
    assert [(e.expect, e.kind) for e in surface] == [("landmark_recorded", "lava_pool")]


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _planner(kb: Any) -> Any:
    from rsg.commander.simrun import run_sim_commander

    step = ScriptedCommander([{"observation": "sim", "plan": "t", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    cl = {"commander": step, "escalation": step, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    s, k = kb
    r = await run_sim_commander(1, CommanderConfig(provider="scripted", granularity="step"), cl, settings=s, knowledge=k, max_steps=2, wall_timeout_s=120)
    return r.handle.planner


async def test_a_prepare_pool_that_stopped_short_ends_build_portal_with_its_reason(kb: Any) -> None:
    from rsg.commander.direct import Item

    p = await _planner(kb)
    view = sup_view(2000, inventory_snapshot=inventory({"minecraft:bucket": 1, "minecraft:flint_and_steel": 1}), phase="overworld_kit")
    plan, errs = p.compiler.compile_step(Step(op="build_portal", args={}, budget_s=180), view)
    assert plan is not None and [c.skill for c in plan.calls] == ["portal.prepare_pool", "portal.cast"], errs
    p.cur = Item(kind="skill", actions=[SimpleNamespace(do="build_portal", text=lambda: "build_portal")], plan=plan, decision=p.decisions)
    p.step_started, p.call_idx, p.ticks_used = True, 0, 0
    p.monitor.begin_step(plan, view)
    call = SkillCall(skill="portal.prepare_pool", tick_budget=3600, issued_by=Issuer.ARBITER, stage_epoch=0)
    p.issued_call_id = call.call_id
    p.view = lambda: view  # type: ignore[method-assign]
    out = Outcome(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.PARTIAL, reason="portal.no_water", detail="no water bucket to stage beside the first frame cell", evidence=(evidence(),))
    p.on_outcome(out, view)
    line = p.history[-1]
    assert "-> FAILED (portal.no_water)" in line and "portal.cast not run" in line, line
    assert p.cur is None and p.call_idx == 0  # the cast was never issued


async def test_enter_portal_without_a_target_walks_into_the_recorded_lit_portal() -> None:
    from rsg.bodies.sim import SimHarness
    from rsg.bodies.sim.testkit import fill, flat_world
    from rsg.commander.macros import install_commander_skills
    from rsg.core.ledger import CoordKind
    from rsg.core.units import Dimension
    from rsg.knowledge.facts import load_fact_base
    from rsg.runner.registry import build_skill_registry
    from rsg.skills.overworld.testing import record_structure

    w = flat_world(seed=41, floor_y=70)
    # a lit 2x3 portal 4 blocks south-east, its bottom row set into the floor (interior at walking level)
    fill(w, 3, 69, 4, 6, 73, 4, "minecraft:obsidian")
    fill(w, 4, 70, 4, 5, 72, 4, "minecraft:air")
    assert w.try_light_portal(Dimension.OVERWORLD, 4, 70, 4) is not None
    h = await SimHarness.create(w)
    h.facts = load_fact_base(include_overlays=False)
    record_structure(h.coords, h.writer, CoordKind.OW_PORTAL, (4.5, 70.0, 4.5), attrs={"lit": True})
    reg = build_skill_registry()
    install_commander_skills(reg)
    await h.views.refresh()
    out = await h.run_skill(reg.get("commander.enter_portal"), {}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.dim is Dimension.NETHER
    assert "through the lit portal recorded at (4.5, 70, 4.5)" in out.detail


async def test_enter_portal_with_nothing_recorded_says_what_to_do() -> None:
    from rsg.bodies.sim import SimHarness
    from rsg.bodies.sim.testkit import flat_world
    from rsg.commander.macros import install_commander_skills
    from rsg.knowledge.facts import load_fact_base
    from rsg.runner.registry import build_skill_registry

    h = await SimHarness.create(flat_world(seed=42, floor_y=70))
    h.facts = load_fact_base(include_overlays=False)
    reg = build_skill_registry()
    install_commander_skills(reg)
    await h.views.refresh()
    out = await h.run_skill(reg.get("commander.enter_portal"), {"hold_s": 1.0}, tick_budget=400)
    assert out.status is OutcomeStatus.FAILED and out.reason == "commander.portal_not_entered"
    assert "no lit portal recorded" in out.detail and "enter_portal target=xyz" in out.detail
