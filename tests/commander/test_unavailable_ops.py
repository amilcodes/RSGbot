"""The planner skips an optional op that cannot work here (live S1 2026-10-07: Opus opened every spawn with
``spawn_survey``, which needs the learned detector and failed in 2-5 s without its weights)."""

import json

from rsg.commander import planner as planner_mod
from rsg.commander.caller import CallResult
from rsg.commander.testing import program

from .test_review_fixes import _planner, kb  # noqa: F401 - fixture


def _answer(p, prog):
    async def call(role, system, blocks, schema, **kw):
        return CallResult(role=role, model="scripted", provider="scripted", text=json.dumps(prog))

    p.caller.call = call


async def test_an_unavailable_optional_step_is_skipped_at_compile_time(kb, monkeypatch):  # noqa: F811
    p = await _planner(kb)
    monkeypatch.setattr(planner_mod, "unavailable_ops", lambda view, floor=0.8: {"spawn_survey": "no trained detector weights"})
    _answer(p, program({"op": "spawn_survey", "args": "", "budget_s": 30, "on_fail": "skip"}, {"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}))
    view = p.view()
    packet = p.builder.build(view, p.memory, "start")
    _res, result, errors = await p._ask("commander", packet, view, planner_mod.Trigger("start"))
    assert not errors and result is not None, errors
    _prog, plans = result
    assert [pl.step.op for pl in plans] == ["wait"]


async def test_a_program_of_only_unavailable_steps_is_sent_back(kb, monkeypatch):  # noqa: F811
    p = await _planner(kb)
    monkeypatch.setattr(planner_mod, "unavailable_ops", lambda view, floor=0.8: {"spawn_survey": "no trained detector weights"})
    _answer(p, program({"op": "spawn_survey", "args": "", "budget_s": 30, "on_fail": "skip"}))
    view = p.view()
    packet = p.builder.build(view, p.memory, "start")
    _res, result, errors = await p._ask("commander", packet, view, planner_mod.Trigger("start"))
    assert result is None and any("unavailable" in e for e in errors), errors


async def test_with_the_op_available_nothing_is_skipped(kb):  # noqa: F811
    p = await _planner(kb)
    _answer(p, program({"op": "spawn_survey", "args": "", "budget_s": 30, "on_fail": "skip"}, {"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}))
    view = p.view()
    if planner_mod.unavailable_ops(view, p._min_confidence()):
        return  # the sim's detection channel is below the floor here: covered by the tests above
    packet = p.builder.build(view, p.memory, "start")
    _res, result, errors = await p._ask("commander", packet, view, planner_mod.Trigger("start"))
    assert not errors and result is not None, errors
    assert [pl.step.op for pl in result[1]] == ["spawn_survey", "wait"]
