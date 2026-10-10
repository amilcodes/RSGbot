"""Live 2026-10-09 (Fable full run): the operator pause froze the world at 18:54 and Direct v2 went on deciding for
8 minutes (19 calls, every action a core.timeout at 0.0 s IGT, the model diagnosing a "hung client"). While the
operator pause holds the run, the planner makes no model calls; the first cycle after the resume decides again."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from rsg.commander.config import CommanderConfig
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
from rsg.commander.wiring import _operator_paused
from rsg.supervisor.testing import sup_view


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


async def test_no_decisions_while_the_operator_pause_holds(kb: Any) -> None:
    p = await _planner(kb)
    paused = [True]
    p.d = dataclasses.replace(p.d, operator_paused=lambda: paused[0], executive=SimpleNamespace(halted=None), supervisor=SimpleNamespace(terminal=None))
    p.view = lambda: sup_view(2000, phase="overworld_kit")  # type: ignore[method-assign]
    p._tick = lambda view: None  # type: ignore[method-assign]
    p.issued_call_id, p.coded_left, p.coded_once, p.backoff_left, p.infra, p.mode = None, 0, False, 0, None, "commander"
    p.cur, p.replan = None, None
    p.queue.clear()
    calls: list[int] = []

    async def decide() -> None:
        calls.append(1)

    p._decide = decide  # type: ignore[method-assign]
    await p.process_due()
    await p.process_due()
    assert calls == []
    paused[0] = False
    await p.process_due()
    assert calls == [1]


def test_the_wiring_reads_the_bodys_operator_gate() -> None:
    gate = SimpleNamespace(flag=False, latched=None)
    gate.flag_paused = lambda: gate.flag
    fn = _operator_paused(SimpleNamespace(controller=SimpleNamespace(operator_gate=gate)))
    assert fn() is False
    gate.flag = True
    assert fn() is True
    gate.flag, gate.latched = False, "operator pause (user_input)"  # cleared, the coordinator still resuming
    assert fn() is True
    assert _operator_paused(SimpleNamespace())() is False  # a body without an operator gate (sim): never paused
