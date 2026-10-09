"""The motor safety switch reaches the skills: advisory-pure (control advisory, advisory.interlocks false) runs the
motor at ``MotorConfig.safety == "minimal"``; every other arm keeps ``standard``."""

from __future__ import annotations

from typing import Any

import pytest

from rsg.commander.config import CommanderConfig
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _extras(kb: Any, **kw: Any) -> dict[str, Any]:
    from rsg.commander.simrun import run_sim_commander

    step = ScriptedCommander([{"observation": "sim", "plan": "t", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    cl = {"commander": step, "escalation": step, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    s, k = kb
    r = await run_sim_commander(1, CommanderConfig(provider="scripted", granularity="step", **kw), cl, settings=s, knowledge=k, max_steps=2, wall_timeout_s=120)
    return r.handle.planner.d.executive.context_extras


async def test_advisory_pure_runs_the_motor_minimal(kb: Any) -> None:
    ex = await _extras(kb, control="advisory", advisory={"interlocks": False})
    assert ex["motor_config"].safety == "minimal"


async def test_guarded_and_advisory_with_interlocks_stay_standard(kb: Any) -> None:
    for kw in ({}, {"control": "advisory"}):
        ex = await _extras(kb, **kw)
        mc = ex.get("motor_config")
        assert mc is None or mc.safety == "standard"
