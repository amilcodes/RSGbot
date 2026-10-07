"""Regressions for the adversarial review of 2026-10-07 (no model, no game)."""

import json

import pytest

from rsg.commander.config import CommanderConfig, load_config
from rsg.commander.dsl import Expect, Step, parse_args, parse_program
from rsg.commander.meter import CommanderMeter
from rsg.commander.simrun import run_sim_commander
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander, program
from rsg.llm.base import TokenUsage

from .test_monitor import registry, setup, v  # noqa: F401 - fixtures / helpers


def test_an_ended_steps_call_is_cancelled_by_its_interrupt(registry):  # noqa: F811
    reg, mon, plan, _ = setup(registry, op="wait", args="seconds=10", guards=())
    mon.begin_step(plan, v(0))
    spec = mon.specs_for(plan)[0]
    assert not reg.evaluate(spec, v(1)).effective
    mon.end_step(plan.uid)  # the program ended (phase change / death) while the call ran
    assert reg.evaluate(spec, v(2)).effective
    other = spec.model_copy(update={"args": {"step": "never-begun"}})
    assert not reg.evaluate(other, v(3)).effective


def test_opus_critic_calls_count_against_the_critic_cap():
    m = CommanderMeter(CommanderConfig(provider="scripted", budget={"calls_per_hour": {"critic": 4}, "min_calls": 1, "scale_by_igt": False}))
    for _ in range(4):
        assert m.allow("critic_opus")[0]
        m.record("critic_opus", "scripted", "claude-opus-5-5", TokenUsage(input_tokens=10, output_tokens=10), 0.1, "ok")
    assert not m.allow("critic_opus")[0] and not m.allow("critic")[0]


def test_api_provider_only_turns_on_from_the_environment(tmp_path):
    y = tmp_path / "c.yaml"
    y.write_text("api_enabled: true\n")
    assert not load_config(y, env={}).api_enabled
    assert not load_config(tmp_path / "x.yaml", env={}, overrides={"api_enabled": True}).api_enabled
    assert not load_config(tmp_path / "x.yaml", env={"RSG__COMMANDER__JSON": '{"api_enabled": true}'}).api_enabled
    assert load_config(y, env={"RSG__COMMANDER__API_ENABLED": "1"}).api_enabled
    # CLI overrides still beat the environment for everything else
    assert load_config(tmp_path / "x.yaml", env={"RSG__COMMANDER__PROVIDER": "anthropic"}, overrides={"provider": "scripted"}).provider == "scripted"


def test_wrappers_keep_the_primitives_whole_spec(registry):  # noqa: F811
    for name, inner in (("commander.tunnel_1x2", "motor.tunnel_1x2"), ("commander.pillar", "motor.pillar_up")):
        if name not in registry:
            continue
        a, b = registry.get(name).spec, registry.get(inner).spec
        for f in ("params_model", "default_tick_budget", "max_tick_budget", "required_capabilities", "preconditions", "gate_tags", "risk", "phases", "milestones", "realtime_safe_idle"):
            assert getattr(a, f) == getattr(b, f), (name, f)


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _planner(kb):
    s, k = kb
    idle = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"})
    cl = {"commander": ScriptedCommander([idle]), "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run_sim_commander(1, CommanderConfig(provider="scripted", escalation=None), cl, settings=s, knowledge=k, max_steps=3, wall_timeout_s=60)
    return r.handle.planner


async def test_a_spent_step_budget_fails_the_step_instead_of_coding_forever(kb):
    p = await _planner(kb)
    view = p.view()
    step = Step(op="approach", args=parse_args("approach", "target=xyz:20/64/20"), budget_s=30)
    plan, errs = p.compiler.compile_step(step, view)
    assert plan is not None and len(plan.calls) == 2, errs
    p.program = parse_program(json.dumps(program({"op": "approach", "args": "target=xyz:20/64/20", "budget_s": 30}))).program
    p.plans, p.idx, p.step_started, p.call_idx, p.ticks_used = [plan], 0, True, 1, plan.budget_ticks
    p.replan, p.coded_left, p.coded_once, p.mode, p.issued_call_id = None, 0, False, "commander", None
    p.monitor.begin_step(plan, view)
    assert p.want() == "replanning"
    assert p.program is None and p.replan is not None and p.replan.kind == "step_failed" and "budget" in p.replan.detail


async def test_y_between_accepts_zero_bounds(kb):
    p = await _planner(kb)
    view = p.view()
    y = view.position.value.y
    plan, _ = p.compiler.compile_step(Step(op="wait", args=parse_args("wait", "seconds=1"), budget_s=3), view)
    assert p._verify(Expect(expect="y_between", lo=0, hi=0), view, plan).status == ("VERIFIED" if y == 0 else "FAILED")
    assert p._verify(Expect(expect="y_between", lo=y - 1, hi=y + 1), view, plan).status == "VERIFIED"
