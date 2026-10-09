"""R3 on the Commander side (``commander.progress_stop``; docs/STUDY_EARLY_GAME.md section 5): gather / mine_down lose
the 20 s count guard and keep a 60 s hang net; Direct v2's gather default budget is the op's maximum; the prompts say
so only with the flag. Flag off: guards, parse and prompts equal the goldens (test_study_flags_off.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rsg.commander.compile import PROGRESS_STOP_OPS, StepCompiler, progress_default_guards
from rsg.commander.config import CommanderConfig
from rsg.commander.dsl import OPS, Step, parse_args, parse_guard
from rsg.commander.memory import CommanderMemory

GOLDEN = json.loads((Path(__file__).parent / "data" / "study_flags_off" / "goldens.json").read_text(encoding="utf-8"))


def guards(progress_stop: bool, step_guards: tuple[str, ...] = ()) -> dict[str, list[str]]:
    comp = StepCompiler(None, CommanderMemory())
    comp.progress_stop = progress_stop
    out = {}
    for name, spec in OPS.items():
        errs: list[str] = []
        gs = comp.final_guards(spec, Step(op=name, args={}, why="", budget_s=float(spec.budget[0]), guards=tuple(parse_guard(g) for g in step_guards if g.split("(")[0] in spec.guards)), errs)
        out[name] = [g.clause() for g in gs]
    return out


def test_gather_and_mine_down_keep_only_a_hang_net_with_the_flag() -> None:
    on, off = guards(True), guards(False)
    assert off == GOLDEN["guards"]
    assert on["gather"] == ["no_progress(60s,1b)"] and on["mine_down"] == ["no_progress(60s,1b)"]
    assert {k: v for k, v in on.items() if k not in PROGRESS_STOP_OPS} == {k: v for k, v in off.items() if k not in PROGRESS_STOP_OPS}
    # the model may tighten the hang net only within 2x (as before): 10 s asks become 30 s, never the old 20 s cut
    assert guards(True, ("no_progress(10s,1b)",))["gather"] == ["no_progress(30s,1b)"]
    assert progress_default_guards(OPS["goto"], True) == OPS["goto"].default_guards
    assert progress_default_guards(OPS["gather"], True, 90.0) == ("no_progress(90s,1b)",)


def test_slow_harvest_is_not_cut_at_20s_with_the_flag() -> None:
    """Stone with a wooden pickaxe: the crosshair on the block, nothing counted, no move, for 40 s (DEBT.md:112)."""
    from rsg.commander.config import CheckinConfig
    from rsg.commander.macros import install_commander_skills
    from rsg.commander.monitor import CommanderMonitor
    from rsg.core.observation import F3Readout, Reading
    from rsg.core.predicates import default_registry
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp
    from rsg.core.units import BlockPos, Dimension, Facing, Vec3
    from rsg.gates.testing import inventory
    from rsg.runner.registry import build_skill_registry
    from rsg.supervisor.testing import sup_view

    sreg = build_skill_registry()
    install_commander_skills(sreg)

    def view(tick: int) -> Any:
        st = Stamp(tick=tick, wall=tick / 20)
        pos = Reading.ok(Vec3(0.5, 64.0, 0.5), provenance=Provenance.SIM, stamp=st, source="t")
        f3 = F3Readout(targeted_block=BlockPos(0, 64, 2), targeted_block_id="minecraft:stone")
        kw = dict(phase="overworld_kit", position=pos, dimension=Dimension.OVERWORLD, facing=Facing(0.0, 30.0), inventory_snapshot=inventory({"minecraft:cobblestone": 0}))
        return sup_view(tick, seq=tick, **kw).evolve(f3=Reading.ok(f3, provenance=Provenance.SIM, stamp=st, source="t"))

    def first_trip(progress_stop: bool) -> int | None:
        reg = default_registry()
        mon = CommanderMonitor(CheckinConfig(progress_check_s=2.0, expected_speed_bps=1.5), on_glance=None)
        mon.register(reg)
        comp = StepCompiler(sreg, CommanderMemory(), predicates=reg)
        comp.progress_stop = progress_stop
        plan, errs = comp.compile_step(Step(op="gather", args=parse_args("gather", "item=cobblestone count=3"), budget_s=300), view(0))
        assert not errs
        mon.begin_step(plan, view(0))
        specs = mon.specs_for(plan)
        np_spec = next(s for s in specs if s.name == "commander.no_progress")
        for t in range(0, 20 * 80, 20):
            v = view(t)
            mon.observe(v)
            reg.evaluate(specs[0], v)
            if reg.evaluate(np_spec, v).effective:
                return t
        return None

    off = first_trip(False)
    assert off is not None and off <= 20 * 31, off  # today: the 20 s window plus one 10 s grace
    on = first_trip(True)
    assert on is None or on >= 20 * 60, on  # the hang net: never before 60 s


def test_direct2_parse_default_budget_is_the_op_max_with_the_flag() -> None:
    from rsg.commander.direct2_actions import parse_direct2

    ans = {"observation": "o", "reasoning": "r", "plan": "p", "actions": [{"do": "gather", "args": "item=oak_log count=3", "why": "w"}], "notes": None, "summary": None}
    assert parse_direct2(ans, gather_budget_s=float(OPS["gather"].budget[1])).actions[0].step.budget_s == OPS["gather"].budget[1]
    asked = dict(ans, actions=[{"do": "gather", "args": "item=oak_log count=3 budget_s=45", "why": "w"}])
    assert parse_direct2(asked, gather_budget_s=300.0).actions[0].step.budget_s == 45.0  # the model's own budget stays


def _planner(c: CommanderConfig) -> Any:
    """Build the planner through the wiring without running (the factory's build on minimal parts)."""
    from types import SimpleNamespace

    from rsg.commander.caller import ModelCaller
    from rsg.commander.meter import CommanderMeter
    from rsg.commander.planner import PlannerDeps
    from rsg.commander.providers import RoleClients
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
    from rsg.core.predicates import default_registry
    from rsg.runner.registry import build_skill_registry

    cl = {"commander": ScriptedCommander([]), "escalation": ScriptedCommander([]), "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    meter = CommanderMeter(c)
    caller = ModelCaller(RoleClients(c, None, None, clients=cl), meter)
    sup = SimpleNamespace(policy_in_force=SimpleNamespace(retreat_health_hp=10.0), directive=lambda: None, predicates=default_registry())
    deps = PlannerDeps(registry=build_skill_registry(), supervisor=sup, world_model=None, executive=None, pause=None, clock=None, bus=None, coded=None, predicates=sup.predicates, f3_source=lambda: None, frame_source=lambda: (None, None), spotter=lambda: None)
    if c.granularity == "direct2":
        from rsg.commander.direct2 import Direct2Planner, direct2_config

        return Direct2Planner(direct2_config(c), deps, caller)
    from rsg.commander.planner import CommanderPlanner

    return CommanderPlanner(c, deps, caller)


def test_prompts_name_the_hang_net_and_the_budget_only_with_the_flag() -> None:
    base = _planner(CommanderConfig(provider="scripted"))
    on = _planner(CommanderConfig(provider="scripted", progress_stop=True))
    assert "default guards no_progress(20s,1b)" in base.system and "no_progress(20s,1b)" not in on.system
    assert on.system.count("no_progress(60s,1b) (a hang net only") == 2 and on.compiler.progress_stop and not base.compiler.progress_stop
    d_off = _planner(CommanderConfig(provider="scripted", granularity="direct2"))
    d_on = _planner(CommanderConfig(provider="scripted", granularity="direct2", progress_stop=True))
    assert d_off._gather_budget_s() == 20.0 and d_on._gather_budget_s() == 300.0
    assert "gather's default budget here is 20 s" in d_off.system and "gather's default budget here is its maximum (300 s)" in d_on.system
