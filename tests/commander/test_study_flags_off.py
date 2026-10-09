"""Flags-off proof for the early-game study (docs/STUDY_EARLY_GAME.md section 13, BUILD-A).

The goldens in ``tests/commander/data/study_flags_off/goldens.json`` were recorded from main ``adbe2ed`` before any
study behaviour landed. With every study flag OFF these must stay byte-identical:

* the system prompts of the Commander, Direct v1 and Direct v2 (sha256);
* the compiled default guards of every Commander op;
* the Direct v2 action parse of a fixed answer set (gather's default budget included);
* scripted SimBody runs: the Commander's StepRecord lines, Direct v1's history lines and Direct v2's EFFECTS lines.

``STUDY_REGEN=1`` rewrites the goldens (only ever on unchanged code).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from rsg.commander.config import STUDY_FLAGS, CommanderConfig
from rsg.commander.testing import FakeSessionScript, FixedCritic, FixedGlance, ScriptedCommander, fake_session_provider, program

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

GOLDEN = Path(__file__).parent / "data" / "study_flags_off" / "goldens.json"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prompts() -> dict[str, str]:
    from rsg.commander.direct2_actions import DIRECT2_SYSTEM
    from rsg.commander.direct_actions import DIRECT_SYSTEM
    from rsg.commander.prompts import COMMANDER_SYSTEM

    return {"commander": _sha(COMMANDER_SYSTEM), "direct": _sha(DIRECT_SYSTEM), "direct2": _sha(DIRECT2_SYSTEM)}


def compiled_guards(**flags: bool) -> dict[str, list[str]]:
    from rsg.commander.compile import StepCompiler
    from rsg.commander.dsl import OPS, Step
    from rsg.commander.memory import CommanderMemory

    comp = StepCompiler(None, CommanderMemory())
    for k, v in flags.items():
        setattr(comp, k, v)
    out: dict[str, list[str]] = {}
    for name, spec in OPS.items():
        errs: list[str] = []
        gs = comp.final_guards(spec, Step(op=name, args={}, why="", budget_s=float(spec.budget[0])), errs)
        out[name] = [g.clause() for g in gs]
    return out


V2_ANSWERS: list[list[tuple[str, str]]] = [
    [("gather", "item=oak_log count=3")],
    [("gather", "item=#logs count=2 budget_s=90")],
    [("mine_at", "target=crosshair expect=#logs"), ("clear_path_to", "target=bearing:30 expect=#logs")],
    [("look", "dyaw=40"), ("move", "keys=forward ticks=20"), ("scan", "views=4")],
    [("mine_down", "target_y_min=40 target_y_max=50")],
]


def v2_parse(gather_budget_s: float | None = 20.0) -> list[list[str]]:
    from rsg.commander.direct2_actions import parse_direct2

    out = []
    for acts in V2_ANSWERS:
        a = parse_direct2({"observation": "o", "reasoning": "r", "plan": "p", "actions": [{"do": d, "args": x, "why": "w"} for d, x in acts], "notes": None, "summary": None}, gather_budget_s=gather_budget_s)
        assert a.ok, a.errors
        out.append([f"{x.do}|{x.kind}|{x.step.budget_s if x.step is not None else ''}|{json.dumps(x.args if x.step is None else x.step.args, sort_keys=True, default=str)}" for x in a.actions])
    return out


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _run(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=120)


def _dans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}


def _d2ans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "reasoning": "r", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "summary": None}


def _clients(main: Any, **extra: Any) -> dict[str, Any]:
    return {"commander": main, "escalation": main, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance(), **extra}


async def commander_steps(kb: Any, **flags: bool) -> list[str]:
    p1 = program({"op": "wait", "args": "seconds=1", "budget_s": 3}, {"op": "gather", "args": "item=oak_log count=1", "budget_s": 40, "on_fail": "skip"})
    p2 = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"})
    r = await _run(kb, CommanderConfig(provider="scripted", escalation=None, **flags), _clients(ScriptedCommander([p1, p2])), 10)
    return [s.line() for s in r.handle.planner.memory.steps]


async def direct_history(kb: Any, **flags: bool) -> list[str]:
    sc = ScriptedCommander([_dans(("look", "dyaw=30 dpitch=10"), ("move", "keys=forward ticks=10")), _dans(("gather", "item=#logs count=1 budget_s=40")), _dans(("wait_ticks", "ticks=5"))])
    r = await _run(kb, CommanderConfig(provider="scripted", granularity="step", **flags), _clients(sc), 10)
    return list(r.handle.planner.history)


async def direct2_effects(kb: Any, **flags: bool) -> list[str]:
    import numpy as np

    from rsg.commander import direct2 as mod

    script = FakeSessionScript([_d2ans(("look", "dyaw=40"), ("move", "keys=forward ticks=20")), _d2ans(("gather", "item=oak_log count=1")), _d2ans(("wait_ticks", "ticks=3"))])
    v1 = ScriptedCommander([_dans(("wait_ticks", "ticks=2"))])
    px = np.random.default_rng(0).integers(0, 255, size=(720, 1280, 3), dtype=np.uint8)
    orig = mod.Direct2Planner.__init__
    seen: list[str] = []

    def init(self: Any, *a: Any, **k: Any) -> None:
        orig(self, *a, **k)
        self.builder.ctx.frame = lambda: (px, 0.0)
        rec = self._record

        def record(it: Any, *ra: Any, **rk: Any) -> None:
            rec(it, *ra, **rk)
            if self.effects_buf:
                seen.append(self.effects_buf[-1])

        self._record = record

    mod.Direct2Planner.__init__ = init  # type: ignore[method-assign]
    try:
        await _run(kb, CommanderConfig(provider="scripted", granularity="direct2", direct2={"api_retry_delay_s": 0.0}, **flags), _clients(v1, direct2=fake_session_provider(script)), 10)
    finally:
        mod.Direct2Planner.__init__ = orig  # type: ignore[method-assign]
    return seen


async def snapshot(kb: Any) -> dict[str, Any]:
    return {
        "prompts": prompts(),
        "guards": compiled_guards(),
        "v2_parse": v2_parse(),
        "commander_steps": await commander_steps(kb),
        "direct_history": await direct_history(kb),
        "direct2_effects": await direct2_effects(kb),
    }


def _golden() -> dict[str, Any]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_every_study_flag_is_off_by_default() -> None:
    c = CommanderConfig()
    assert not any(getattr(c, n) for n in STUDY_FLAGS)


def test_prompts_guards_and_v2_parse_equal_the_goldens() -> None:
    if os.environ.get("STUDY_REGEN") == "1":
        pytest.skip("regenerating")
    g = _golden()
    assert prompts() == g["prompts"]
    assert compiled_guards() == g["guards"]
    assert v2_parse() == g["v2_parse"]


async def test_scripted_sim_runs_equal_the_goldens(kb: Any) -> None:
    if os.environ.get("STUDY_REGEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(await snapshot(kb), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip("goldens rewritten")
    g = _golden()
    assert await commander_steps(kb) == g["commander_steps"]
    assert await direct_history(kb) == g["direct_history"]
    assert await direct2_effects(kb) == g["direct2_effects"]
