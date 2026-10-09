"""Safety cuts 2026-10-09, item 5: a step whose postconditions hold is a success even when its budget ran out, and the
craft / place budgets fit live play. Live S1: overworld.craft_kit timed out at its 800-tick (40 s) budget after making
the table, planks and sticks (11x), commander.place at 100 ticks (5 s) while aiming (6x); Direct v1 / v2 called the
step FAILED without checking its result (the Commander already verifies postconditions on any outcome)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rsg.commander.config import CommanderConfig
from rsg.commander.dsl import OPS, Step
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.supervisor.testing import inventory, sup_view


def test_craft_and_place_budgets_fit_live_play():
    assert OPS["craft"].budget[0] >= 120.0  # was 40 s: 11 live timeouts after the work was done
    assert OPS["place"].budget[0] >= 15.0  # was 5 s: 6 live timeouts while aiming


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


async def _timed_out_craft(p: Any, held: dict[str, int]) -> str:
    from rsg.commander.direct import Item

    view = sup_view(2000, inventory_snapshot=inventory(held), phase="overworld_kit")
    plan, errs = p.compiler.compile_step(Step(op="craft", args={"items": (("minecraft:wooden_pickaxe", 1),)}, budget_s=40), view)
    assert plan is not None, errs
    p.cur = Item(kind="skill", actions=[SimpleNamespace(do="craft", text=lambda: "craft items=wooden_pickaxe:1")], plan=plan, decision=p.decisions)
    p.step_started = True
    p.call_idx = 0
    p.ticks_used = 0
    p.monitor.begin_step(plan, view)
    call = SkillCall(skill=plan.calls[0].skill, tick_budget=800, issued_by=Issuer.ARBITER, stage_epoch=0)
    p.issued_call_id = call.call_id
    p.view = lambda: view  # type: ignore[method-assign]
    p.on_outcome(Outcome.failed(call, "core.timeout", "budget spent"), view)
    return p.history[-1]


async def test_a_timed_out_craft_whose_item_is_held_is_ok(kb: Any) -> None:
    p = await _planner(kb)
    line = await _timed_out_craft(p, {"minecraft:wooden_pickaxe": 1, "minecraft:crafting_table": 1})
    assert "-> OK" in line and "timeout" not in line, line


async def test_a_timed_out_craft_without_the_item_still_fails(kb: Any) -> None:
    p = await _planner(kb)
    line = await _timed_out_craft(p, {"minecraft:oak_planks": 4})
    assert "-> FAILED (core.timeout)" in line, line
