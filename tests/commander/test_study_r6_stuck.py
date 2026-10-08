"""R6 layered stuck detection (``commander.layered_stuck``; docs/STUDY_EARLY_GAME.md section 8).

Synthetic view / receipt / decision sequences trip each layer exactly once with its code; a productive gather (breaks
every few seconds, no move) trips nothing; in advisory control the old detectors' advisories merge into one line per
layer; in guarded control what the model sees equals the flags-off goldens; the census runs on a copied evidence
fixture (a trimmed events.jsonl of live attempt 20261007-162022)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rsg.commander.advisory import Advisory
from rsg.commander.config import CommanderConfig
from rsg.commander.stuck import DIG_ALLOWANCE_TICKS, Sample, StuckLayers, StuckReport, layer_of_advisory
from rsg.commander.stuck_census import census
from rsg.skills.receipt import Measure, Receipt, Route

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
DATA = Path(__file__).parent / "data"
GOLDEN = json.loads((DATA / "study_flags_off" / "goldens.json").read_text(encoding="utf-8"))
P0 = (0.5, 64.0, 0.5)
LOG = ((0, 65, 2), "minecraft:oak_log")


def layers() -> tuple[StuckLayers, list[StuckReport]]:
    got: list[StuckReport] = []
    return StuckLayers(None, emit=got.append), got


def s(t: float, pos: Any = P0, target: Any = None, logs: int = 0, yaw: float = 0.0) -> Sample:
    return Sample(t, pos, (yaw, 10.0), target, {"minecraft:oak_log": logs})


def rc(status: str = "failed", code: str = "UNREACHABLE", routes: tuple[Route, ...] = (), broke: int = 0) -> Receipt:
    ms = (Measure("broken.target", broke),) if broke else ()
    return Receipt(call_id="c", skill="overworld.gather", status=status, code=code, reason="overworld.unreachable", measures=ms, routes=routes)


def test_l1_step_stalled_once_per_episode() -> None:
    st, got = layers()
    st.step_started("move keys=forward ticks=20", s(0.0))
    for k in range(1, 30):
        st.observe(s(k * 0.05))
    assert [r.code for r in got] == ["STEP_STALLED"] and got[0].layer == "L1" and got[0].numbers["still_ticks"] >= 10
    st.observe(s(2.0, pos=(1.5, 64.0, 0.5)))  # it moved: re-armed
    for k in range(1, 30):
        st.observe(s(2.0 + k * 0.05, pos=(1.5, 64.0, 0.5)))
    assert [r.code for r in got] == ["STEP_STALLED", "STEP_STALLED"]


def test_l1_gives_a_dig_allowance_and_catches_an_overrun() -> None:
    st, got = layers()
    st.step_started("mine_at target=crosshair", s(0.0, target=LOG))
    for k in range(1, int((10 + DIG_ALLOWANCE_TICKS) / 2)):
        st.observe(s(k * 0.1, target=LOG))  # breaking a block for 8 s: not stalled
    assert not got
    st.observe(s(9.0, target=LOG))
    assert [r.code for r in got] == ["STEP_STALLED"]
    st2, got2 = layers()
    st2.step_started("wait_ticks ticks=20", s(0.0), expected_ticks=20)
    for k in range(1, 80):
        st2.observe(s(k * 0.1, yaw=float(k)))  # turning: not still, but far past its expected 1 s
    assert [r.code for r in got2] == ["STEP_STALLED"] and "past its expected" in got2[0].what


def test_l2_no_nearer_after_three_routes() -> None:
    st, got = layers()
    far = Route((10.5, 64.5, 10.5), 6.0, 6.2, False, "motor.blocked")
    st.on_receipt(rc(routes=(far,)), op="gather", igt_s=1.0)
    st.on_receipt(rc(routes=(far,)), op="gather", igt_s=2.0)
    assert not [r for r in got if r.layer == "L2"]
    st.on_receipt(rc(routes=(Route((10.5, 64.5, 10.5), 6.0, 5.5, False),)), op="gather", igt_s=3.0)  # 0.5 b: within the slack
    assert [r.code for r in got if r.layer == "L2"] == ["NO_NEARER"]
    st.on_receipt(rc(routes=(far,)), op="gather", igt_s=4.0)
    assert len([r for r in got if r.layer == "L2"]) == 1  # once per episode


def test_l3_repeated_failure_and_repeated_target() -> None:
    st, got = layers()
    rt = (Route((3.5, 65.5, 3.5), 5.0, 5.0, False),)
    st.on_receipt(rc(routes=rt), op="gather", igt_s=1.0)
    st.on_receipt(rc(routes=rt), op="gather", igt_s=2.0)
    l3 = [r for r in got if r.layer == "L3"]
    assert [r.code for r in l3] == ["REPEATED_FAILURE"] and l3[0].numbers["times"] == 2 and "(3, 65, 3)" in l3[0].what
    st2, got2 = layers()
    st2.on_receipt(rc(routes=rt), op="mine_at", igt_s=1.0)
    st2.step_started("mine_at target=xyz:3/65/3", s(2.0), target=(3, 65, 3), op="mine_at")
    assert [r.code for r in got2] == ["REPEATED_TARGET"]


def test_l4_anchor_stall_and_l5_milestone() -> None:
    st, got = layers()
    for k in range(0, 26):
        st.observe(s(float(k)))
    assert [r.code for r in got] == ["ANCHOR_STALL"]
    st.on_progress(30.0)
    for k in range(30, 160, 5):
        st.observe(s(float(k), pos=(0.5 + k, 64.0, 0.5)))  # walking all the time: no anchor stall
    assert [r.code for r in got] == ["ANCHOR_STALL", "NO_MILESTONE"] and got[1].layer == "L5"


def test_l5_no_effect_decisions() -> None:
    st, got = layers()
    for ch in (False, False, True, False, False):
        st.on_decision(ch)
    assert not got
    st.on_decision(False)
    assert [r.code for r in got] == ["NO_EFFECT_DECISIONS"]


def test_a_productive_gather_trips_nothing() -> None:
    """Standing at a trunk for 60 s, a log every 3 s (the crosshair on the next log, the count rising)."""
    st, got = layers()
    st.on_progress(0.0)
    st.step_started("gather item=oak_log count=20", s(0.0, target=LOG))
    logs = 0
    for k in range(0, 1200):
        t = k * 0.05
        if k and k % 60 == 0:
            logs += 1
            st.on_receipt(None, igt_s=t)
        tgt = ((0, 65 + logs % 4, 2), "minecraft:oak_log")
        st.observe(s(t, target=tgt, logs=logs))
    assert got == [], [r.text() for r in got]


def test_old_detector_advisories_map_to_their_layer() -> None:
    assert layer_of_advisory("watchdog", "watchdog") == "L5" and layer_of_advisory("loop_breaker", "loop_breaker") == "L5"
    assert layer_of_advisory("supervisor.stall", "stall") == "L4" and layer_of_advisory("supervisor.loop", "loop") == "L3"
    assert layer_of_advisory("failure_index", "failure:gather") == "L3"
    assert layer_of_advisory("spatial", "spatial:loop", "stuck in one area") == "L4" and layer_of_advisory("spatial", "spatial:loop", "oscillating") == "L2"
    assert layer_of_advisory("alarm", "alarm:lava") is None


def _planner(**kw: Any) -> Any:
    from types import SimpleNamespace

    from rsg.commander.caller import ModelCaller
    from rsg.commander.meter import CommanderMeter
    from rsg.commander.planner import CommanderPlanner, PlannerDeps
    from rsg.commander.providers import RoleClients
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
    from rsg.core.predicates import default_registry
    from rsg.runner.registry import build_skill_registry

    c = CommanderConfig(provider="scripted", **kw)
    cl = {"commander": ScriptedCommander([]), "escalation": ScriptedCommander([]), "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    caller = ModelCaller(RoleClients(c, None, None, clients=cl), CommanderMeter(c))
    sup = SimpleNamespace(policy_in_force=SimpleNamespace(retreat_health_hp=10.0), directive=lambda: None, predicates=default_registry())
    deps = PlannerDeps(registry=build_skill_registry(), supervisor=sup, world_model=None, executive=None, pause=None, clock=None, bus=None, coded=None, predicates=sup.predicates, f3_source=lambda: None, frame_source=lambda: (None, None), spotter=lambda: None)
    p = CommanderPlanner(c, deps, caller)
    p.view = lambda: None  # type: ignore[method-assign]
    return p


def test_advisory_control_shows_one_line_per_layer() -> None:
    p = _planner(control="advisory", layered_stuck=True)
    p.advise(Advisory("watchdog", "watchdog", "warn", "no milestone / exit-gate progress for 120s IGT"))
    p.advise(Advisory("supervisor.stall", "stall", "info", "level 1: no ledger progress for 120s"))
    p._on_stuck(StuckReport("L5", "NO_MILESTONE", "no milestone for 121s IGT", {"seconds": 121}, options=("change the approach",)))
    p._on_stuck(StuckReport("L4", "ANCHOR_STALL", "20s IGT within 1 b", {"seconds": 20}))
    act = p.advisor.active()
    keys = sorted(a.key for a in act)
    assert keys == ["stuck:L4", "stuck:L5"], keys
    l5 = next(a for a in act if a.key == "stuck:L5")
    assert l5.count == 2 and "NO_MILESTONE" in l5.what
    block = p.advisor.block_text()
    lines = [ln for ln in block.splitlines() if ln.startswith("[")]
    assert len(lines) == 2 and sum("stuck:L5" in ln for ln in lines) == 1 and sum("stuck:L4" in ln for ln in lines) == 1, block
    # without the flag the old keys stay separate
    q = _planner(control="advisory")
    q.advise(Advisory("watchdog", "watchdog", "warn", "x"))
    q.advise(Advisory("loop_breaker", "loop_breaker", "warn", "y"))
    assert sorted(a.key for a in q.advisor.active()) == ["loop_breaker", "watchdog"] and q.stuck is None


def test_progress_resolves_the_watchdog_advisory_under_its_layer_key() -> None:
    """Review 2026-10-08 (finding 6): with layered_stuck the watchdog advisory lives under stuck:L5; the milestone that
    resolves 'watchdog' must clear it (it used to stay live and be shown until it expired)."""
    p = _planner(control="advisory", layered_stuck=True)
    p.advise(Advisory("watchdog", "watchdog", "warn", "no milestone / exit-gate progress for 120s IGT"))
    p.advise(Advisory("supervisor.stall", "stall", "info", "level 1: no ledger progress for 120s"))
    assert sorted(a.key for a in p.advisor.active()) == ["stuck:L4", "stuck:L5"]
    p.resolve_advice("watchdog")
    assert [a.key for a in p.advisor.active()] == ["stuck:L4"]  # only L5 (the layer of the watchdog) is cleared
    q = _planner(control="advisory")
    q.advise(Advisory("watchdog", "watchdog", "warn", "x"))
    q.resolve_advice("watchdog")
    assert q.advisor.active() == []


def test_guarded_reports_ride_on_the_receipt_and_never_act() -> None:
    from rsg.core.outcome import Outcome, OutcomeStatus

    p = _planner(layered_stuck=True, coded_results=True)
    assert p.advisor is None and p.monitor.stuck is p.stuck
    p._on_stuck(StuckReport("L1", "STEP_STALLED", "nothing changed for 0.6s"))
    out = Outcome(call_id="c9", skill="overworld.gather", status=OutcomeStatus.FAILED, reason="core.timeout", ticks_used=100)
    r = p._take_receipt(out)
    assert r.stuck == ("STEP_STALLED",) and "stuck STEP_STALLED" in r.text()
    assert p.coded_left == 0 and p.replan is not None and p.replan.kind == "start"  # nothing acted (the only replan is the start)


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    st = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return st, KnowledgeBase.load(st)


async def test_guarded_with_the_flag_the_model_sees_the_goldens(kb: Any) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("study_flags_off", Path(__file__).with_name("test_study_flags_off.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    assert await mod.commander_steps(kb, layered_stuck=True) == GOLDEN["commander_steps"]
    assert await mod.direct_history(kb, layered_stuck=True) == GOLDEN["direct_history"]
    assert await mod.direct2_effects(kb, layered_stuck=True) == GOLDEN["direct2_effects"]


def test_census_on_a_copied_evidence_fixture(tmp_path: Path) -> None:
    from rsg.commander.stuck_census import main

    out = census(DATA / "study_r6_census")
    assert out["attempts"] == 1 and out["first_fired"] == {"step_guard.no_progress": 1}
    assert out["counts"] == {"supervisor.stall": 4, "step_guard.no_progress": 3, "motor.no_progress": 3, "commander.watchdog": 2, "supervisor.loop": 2}
    assert out["by_layer"] == {"L1": 6, "L3": 2, "L4": 4, "L5": 2}
    assert out["after"]["step_guard.no_progress"] == {"changed": 3, "repeated": 0, "none": 0}
    assert main([str(DATA / "study_r6_census"), "--out", str(tmp_path / "c.json")]) == 0 and json.loads((tmp_path / "c.json").read_text())["attempts"] == 1


async def test_all_build_a_flags_run_together_in_advisory_control(kb: Any, tmp_path: Path) -> None:
    """Smoke: R1 + R2 + R3 + R6 on, Direct v1 in advisory control on the SimBody: no handler error, receipts and
    request events logged, the stuck rows (if any) carry a layer and a code."""
    from rsg.commander.simrun import run_sim_commander
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
    from rsg.supervisor.events import ExecutiveError

    def a(*acts: tuple[str, str]) -> dict[str, Any]:
        return {"observation": "sim", "plan": "p", "actions": [{"do": d, "args": x, "why": "t"} for d, x in acts], "notes": None, "escalate": False}

    sc = ScriptedCommander([a(("goto", "target=xyz:-60/64/60 tol=1")), a(("gather", "item=#logs count=1")), a(("wait_ticks", "ticks=5"))])
    c = CommanderConfig(provider="scripted", granularity="step", control="advisory", advisory={"slice_s": 2.0}, coded_results=True, resumable_skills=True, progress_stop=True, layered_stuck=True)
    st, k = kb
    cl = {"commander": sc, "escalation": sc, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run_sim_commander(1, c, cl, settings=st, knowledge=k, max_steps=8, wall_timeout_s=120, out_dir=tmp_path)
    assert not [e for e in r.events if isinstance(e, ExecutiveError)], [e for e in r.events if isinstance(e, ExecutiveError)][:3]
    rows = [json.loads(x) for x in (tmp_path / "commander.jsonl").read_text().splitlines()]
    assert any(x["kind"] == "receipt" for x in rows)
    assert all(x["layer"] in ("L1", "L2", "L3", "L4", "L5") and x["code"] for x in rows if x["kind"] == "stuck")
    assert r.handle.planner.requests.log  # the walk opened (and handed back / resumed) its request


def test_time_slices_and_gaining_partials_are_not_repeated_failures() -> None:
    """Review 2026-10-08 (finding 7): an advisory time slice ends FAILED core.timeout and is fed to L3 before the
    Direct planner relabels it 'yielded'; two slices of a productive gather must not read as the same failure twice."""
    from rsg.core.outcome import Outcome, OutcomeStatus

    seen: list[StuckReport] = []
    layers = StuckLayers(CommanderConfig().stuck, emit=seen.append)
    for i in range(3):
        o = Outcome(call_id=f"c{i}", skill="overworld.gather", status=OutcomeStatus.FAILED, reason="core.timeout", ticks_used=400)
        layers.on_receipt(Receipt.from_outcome(o), op="gather", igt_s=20.0 * (i + 1))
    gaining = Receipt(call_id="p", skill="overworld.gather", status="partial", code="FRUITLESS_ROUTES", reason="core.partial_progress", measures=(Measure("gained.oak_log", 2, "items"),))
    for i in range(2):
        layers.on_receipt(gaining, op="gather", igt_s=80.0 + i)
    assert not seen, [r.text() for r in seen]
    # a real repeated failure still fires
    failed = Receipt(call_id="f", skill="overworld.gather", status="failed", code="NO_SOURCE", reason="overworld.no_source")
    layers.on_receipt(failed, op="gather", igt_s=90.0)
    layers.on_receipt(failed, op="gather", igt_s=91.0)
    assert [r.code for r in seen] == ["REPEATED_FAILURE"]


def test_the_monitor_gives_movement_steps_a_deadline_from_a_real_step_plan() -> None:
    """Review 2026-10-08 (finding 9): StepPlan has no expected_ticks, so L1's step deadline never ran in production.
    The monitor now derives it for movement steps (distance / the measured live speed) and the overrun fires."""
    from rsg.commander.compile import StepCompiler
    from rsg.commander.config import CheckinConfig
    from rsg.commander.dsl import Step, parse_args
    from rsg.commander.macros import install_commander_skills
    from rsg.commander.memory import CommanderMemory
    from rsg.commander.monitor import CommanderMonitor, expected_step_ticks
    from rsg.core.predicates import default_registry
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp
    from rsg.core.units import Dimension, Vec3
    from rsg.core.observation import Reading
    from rsg.runner.registry import build_skill_registry
    from rsg.supervisor.testing import sup_view

    def v(tick: int, x: float) -> Any:
        pos = Reading.ok(Vec3(x, 64.0, 0.0), provenance=Provenance.SIM, stamp=Stamp(tick=tick, wall=tick / 20), source="t", confidence=1.0)
        return sup_view(tick, seq=tick, phase="overworld_kit", position=pos, dimension=Dimension.OVERWORLD)

    reg = build_skill_registry()
    install_commander_skills(reg)
    preds = default_registry()
    mon = CommanderMonitor(CheckinConfig(expected_speed_bps=1.5))
    mon.register(preds)
    got: list[StuckReport] = []
    mon.stuck = StuckLayers(CommanderConfig().stuck, emit=got.append)
    comp = StepCompiler(reg, CommanderMemory(), predicates=preds)
    plan, errs = comp.compile_step(Step(op="goto", args=parse_args("goto", "target=xyz:32/64/0 tol=2"), budget_s=120), v(0, 0.0))
    assert not errs and not hasattr(plan, "expected_ticks")
    exp = expected_step_ticks(plan, (0.0, 64.0, 0.0), 1.5)
    assert exp is not None and 380 <= exp <= 420  # ~30 b at 1.5 b/s
    mon.begin_step(plan, v(0, 0.0))
    assert mon.stuck.step["expected"] == exp
    t = 0
    while t <= exp + 100:
        t += 10
        mon.observe(v(t, t / 40.0))  # 0.5 b/s, a third of the expected speed (never still): only the deadline fires
    assert [r.code for r in got] == ["STEP_STALLED"] and "past its expected" in got[0].what
    # a gather has no clock: progress decides (R3)
    gplan, errs = comp.compile_step(Step(op="gather", args=parse_args("gather", "item=minecraft:oak_log count=3"), budget_s=120), v(0, 0.0))
    assert not errs and expected_step_ticks(gplan, (0.0, 64.0, 0.0), 1.5) is None
