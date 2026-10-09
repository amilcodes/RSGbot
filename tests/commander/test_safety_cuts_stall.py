"""Safety cuts 2026-10-09, item 2: stall / loop / no-option replans.

* Guarded control: a stall or loop replan never cancels a running call that made measured progress (a block broken,
  an item gained, >= 3 b moved) in the last ``stall_spare_progress_s`` (20 s); it reaches the policy when the call
  ends, and a stall one is dropped if ledger progress cleared the stall meanwhile. The supervisor's position-loop
  cancel is withheld the same way.
* Advisory control (verified): the same events are advisories; nothing is cut for them except a severe advisory's
  hand-back (a yield), and the executive's own NO_OPTION replans reach no one.

Live evidence: 24 S1 attempts (2026-10-07..09) had 85 forced replans (stall 23, loop 13, no option 26) and 31 stall
detections that cut running gathers, staircases and crafts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rsg.commander.config import CheckinConfig, CommanderConfig
from rsg.commander.monitor import CommanderMonitor
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
from rsg.core.events import LoopDetected, ReplanForced, StallDetected
from rsg.core.outcome import Issuer, SkillCall
from rsg.core.skill import CancellationToken
from rsg.core.units import Vec3
from rsg.supervisor.events import CancelWithheld
from rsg.supervisor.supervisor import SupervisorReport
from rsg.supervisor.testing import ScriptedSkill, build_executive, inventory, make_spec, sup_view

T = 20  # ticks per second


def view(t_s: float, pos: tuple[float, float, float], inv: dict[str, int] | None = None, seq: int = 1) -> Any:
    return sup_view(int(t_s * T), seq=seq, position=Vec3(*pos), inventory_snapshot=inventory(inv or {"minecraft:dirt": 1}), phase="overworld_kit")


def plan(uid: str = "u1", op: str = "approach") -> Any:
    return SimpleNamespace(uid=uid, step=SimpleNamespace(op=op, args={}, short=lambda: op), calls=[], target=None)


# --- the measure ------------------------------------------------------------------------------------------------------


def test_recent_progress_counts_moves_gains_and_nothing_else() -> None:
    m = CommanderMonitor(CheckinConfig())
    m.begin_step(plan(), view(100, (0, 64, 0)))
    m.observe(view(101, (0, 64, 0), seq=2))
    m.observe(view(110, (5, 64, 0), seq=3))
    assert m.recent_progress(view(111, (5, 64, 0), seq=4), 20.0) == "moved 5.0 b"
    # 20 s later standing still: nothing
    m.observe(view(131, (5, 64, 0), seq=5))
    assert m.recent_progress(view(135, (5, 64, 0), seq=6), 20.0) is None
    # an item gained in the window counts (the ledger), wherever the player stands
    m.observe(view(136, (5, 64, 0), {"minecraft:dirt": 1}, seq=7))
    assert m.recent_progress(view(140, (5.2, 64, 0), {"minecraft:dirt": 1, "minecraft:oak_log": 1}, seq=8), 20.0) == "gained oak_log"
    # going down a staircase counts (3D)
    m.observe(view(160, (5, 64, 0), {"minecraft:dirt": 1, "minecraft:oak_log": 1}, seq=9))
    assert m.recent_progress(view(182, (6, 61, 1), {"minecraft:dirt": 1, "minecraft:oak_log": 1}, seq=10), 20.0) == "moved 3.3 b"
    assert m.recent_progress(view(170, (6, 61, 1), seq=11), 0.0) is None  # window 0: off


def test_recent_progress_counts_a_broken_block() -> None:
    m = CommanderMonitor(CheckinConfig())
    m.begin_step(plan(op="mine_at"), view(100, (0, 64, 0)))
    sw = m.steps["u1"]
    sw.last_break_s = 112.0
    assert m.recent_progress(view(120, (0, 64, 0), seq=2), 20.0) == "broke a block 8s ago"
    assert m.recent_progress(view(140, (0, 64, 0), seq=3), 20.0) is None


# --- the planner (guarded) --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def ans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "plan": "test", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}


async def planner(kb: Any, **kw: Any) -> Any:
    from rsg.commander.simrun import run_sim_commander

    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    cl = {"commander": step, "escalation": step, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    s, k = kb
    r = await run_sim_commander(1, CommanderConfig(provider="scripted", granularity="step", **kw), cl, settings=s, knowledge=k, max_steps=3, wall_timeout_s=120)
    return r.handle.planner


def running(p: Any, views: list[Any]) -> Any:
    """Make ``p`` look like it has a call in flight on a step the monitor watched over ``views``."""
    pl = plan()
    p.monitor.begin_step(pl, views[0])
    for v in views[1:]:
        p.monitor.observe(v)
    p.cur = SimpleNamespace(plan=pl, kind="skill", actions=[], decision=p.decisions, label="approach", before={}, receipt=None)
    p.issued_call_id = "call-1"
    p.replan = None
    p.view = lambda: views[-1]  # type: ignore[method-assign]
    return p.monitor.steps[pl.uid]


STALL = StallDetected(phase="overworld_kit", seconds_without_progress=121.0, level=1)


async def test_guarded_stall_keeps_a_call_that_is_moving(kb: Any) -> None:
    p = await planner(kb)
    sw = running(p, [view(100, (0, 64, 0)), view(105, (2, 64, 0), seq=2), view(110, (6, 64, 0), seq=3)])
    p._on_event(STALL)
    p._on_event(ReplanForced(reason="stall level 1: no ledger progress for 121 s in overworld_kit", count=1))
    assert sw.interrupt is None and p.replan is None  # the running call is not cut
    assert p.deferred_interrupt is not None and p.stats["stall_spared"]["stall"] == 2


async def test_guarded_stall_still_interrupts_a_call_that_is_not_working(kb: Any) -> None:
    p = await planner(kb)
    sw = running(p, [view(100, (0, 64, 0)), view(130, (0.5, 64, 0), seq=2), view(140, (0.5, 64, 0), seq=3)])
    p._on_event(STALL)
    assert sw.interrupt == "replan:supervisor_interrupt" and p.replan is not None and p.deferred_interrupt is None


async def test_guarded_alarms_and_deadline_replans_still_interrupt_at_once(kb: Any) -> None:
    p = await planner(kb)
    sw = running(p, [view(100, (0, 64, 0)), view(110, (6, 64, 0), seq=2)])
    p._on_event(ReplanForced(reason="alarm alarm.low_air: air 3 < 4", count=1))
    assert sw.interrupt == "replan:supervisor_interrupt"


async def test_a_spared_stall_reaches_the_policy_when_the_call_ends_if_it_still_stands(kb: Any) -> None:
    p = await planner(kb)
    running(p, [view(100, (0, 64, 0)), view(110, (6, 64, 0), seq=2)])
    p._on_event(LoopDetected(skill="overworld.walk_to", failures=0, detail="moved 1.0 blocks in 60 s"))
    p._on_event(STALL)
    assert p.deferred_interrupt is not None and p.deferred_interrupt[1] is False  # a loop is applied unconditionally
    p.issued_call_id = None  # the call ended
    p.d.supervisor.stall.expiries = 0  # ledger progress cleared the stall meanwhile: still applied (the loop part)
    p._cycle_view()
    assert p.replan is not None and p.deferred_interrupt is None
    # a stall alone is dropped once ledger progress cleared it
    running(p, [view(100, (0, 64, 0)), view(110, (6, 64, 0), seq=2)])
    p._on_event(STALL)
    p.issued_call_id = None
    p.d.supervisor.stall.expiries = 0
    p._cycle_view()
    assert p.replan is None and p.deferred_interrupt is None
    # ... and applied while it stands
    running(p, [view(100, (0, 64, 0)), view(110, (6, 64, 0), seq=2)])
    p._on_event(STALL)
    p.issued_call_id = None
    p.d.supervisor.stall.expiries = 1
    p._cycle_view()
    assert p.replan is not None and "stall_detected" in p.replan.detail


async def test_window_zero_is_the_old_rule(kb: Any) -> None:
    p = await planner(kb, stall_spare_progress_s=0.0)
    sw = running(p, [view(100, (0, 64, 0)), view(110, (6, 64, 0), seq=2)])
    p._on_event(STALL)
    assert sw.interrupt == "replan:supervisor_interrupt"


# --- advisory control (verification) ---------------------------------------------------------------------------------


async def test_advisory_stall_loop_and_no_option_are_advisories_not_supervisor_interrupts(kb: Any) -> None:
    p = await planner(kb, control="advisory")
    sw = running(p, [view(100, (0, 64, 0)), view(130, (0, 64, 0), seq=2)])  # not moving: guarded would cut it
    p._on_event(ReplanForced(reason="no option to run: no option offered", count=1))
    assert sw.interrupt is None and p.replan is None
    p._on_event(StallDetected(phase="overworld_kit", seconds_without_progress=121.0, level=1))
    assert sw.interrupt is None and p.replan is None  # info: reported only
    p._on_event(LoopDetected(skill="overworld.walk_to", failures=3, detail="walk_to failed 3 times"))
    keys = {a.key for a in p.advisor.active()}
    assert {"stall", "loop"} <= keys
    # 2026-10-09 (live 005111: a smelting wait cut after 8.5 s, a mine interrupted): no advisory stops a running call,
    # whatever its severity; it is in the block at the next decision
    from rsg.commander.advisory import Advisory

    p.advise(Advisory("stuck:L1", "stuck:L1", "warn", "STEP_STALLED: wait_ticks ran 8.5s IGT, past its expected 4.0s"))
    p.advise(Advisory("sentinel", "sentinel:lava_in", "critical", "DANGER lava_in"))
    assert p.replan is None and sw.interrupt is None
    assert p.advisor.stats["yields"] == 0


# --- the executive's position-loop cancel ----------------------------------------------------------------------------


def _with_running_call(rig: Any) -> Any:
    from rsg.supervisor.executive import _Running

    call = SkillCall(skill="overworld.walk_to", tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=0)
    tok = CancellationToken()
    rig.executive._running = _Running(call=call, token=tok, lease=SimpleNamespace(active=False), action=None)
    return tok


def test_executive_withholds_a_loop_cancel_while_the_call_makes_progress() -> None:
    rig = build_executive(ScriptedSkill(make_spec("overworld.walk_to"), None))
    tok = _with_running_call(rig)
    rig.executive.progress_probe = lambda call_id: "broke a block 3s ago"
    rig.executive._apply_report(SupervisorReport(cancel_running="supervisor.loop"))
    assert not tok.cancelled
    w = rig.events(CancelWithheld)
    assert len(w) == 1 and w[0].reason == "supervisor.loop" and w[0].skill == "overworld.walk_to"


def test_executive_cancels_a_loop_without_progress_and_never_withholds_other_cancels() -> None:
    rig = build_executive(ScriptedSkill(make_spec("overworld.walk_to"), None))
    tok = _with_running_call(rig)
    rig.executive.progress_probe = lambda call_id: None
    rig.executive._apply_report(SupervisorReport(cancel_running="supervisor.loop"))
    assert tok.cancelled
    tok = _with_running_call(rig)
    rig.executive.progress_probe = lambda call_id: "moved 9.0 b"
    rig.executive._apply_report(SupervisorReport(cancel_running="core.death"))
    assert tok.cancelled  # deaths, terminals and preemptions are not stall cancels
