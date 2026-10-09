"""R2 on the planner side (``commander.resumable_skills``; docs/STUDY_EARLY_GAME.md section 4): the wiring installs the
request store, a YIELDED hand-back tells the model that re-issuing resumes (and what), the re-issue resumes the same
request, and death closes every open request. Flag off: the YIELDED text is today's (no "resumes")."""

from __future__ import annotations

from typing import Any

import pytest

from rsg.commander.config import CommanderConfig
from rsg.skills.request import RequestStore

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def _dans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}


async def _advisory_goto(kb: Any, **flags: bool) -> tuple[Any, Any]:
    from rsg.commander.simrun import run_sim_commander
    from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander

    go = _dans(("goto", "target=xyz:-60/64/60 tol=1"))
    sc = ScriptedCommander([go, go, _dans(("wait_ticks", "ticks=5"))])
    c = CommanderConfig(provider="scripted", granularity="step", control="advisory", advisory={"slice_s": 2.0}, **flags)
    s, k = kb
    cl = {"commander": sc, "escalation": sc, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=6, wall_timeout_s=120)
    return r, sc


def _trigger(req: Any) -> str:
    return next(b.text for b in req.blocks if b.name == "TRIGGER")


async def test_yielded_walk_says_it_resumes_and_the_reissue_resumes(kb: Any) -> None:
    r, sc = await _advisory_goto(kb, coded_results=True, resumable_skills=True)
    planner = r.handle.planner
    assert isinstance(planner.requests, RequestStore)
    trig = _trigger(sc.requests[1])
    assert trig.startswith("yielded") and "re-issue the same action to continue: it resumes (" in trig, trig
    hist = list(planner.history)
    assert hist[0].split(" -> ", 1)[1].startswith("[TIME_SLICE] yielded"), hist[0]
    events = [e for e in planner.requests.log if e.get("key", "").startswith("overworld.walk_to")]
    assert any(e["event"] == "handed_back" for e in events) and any(e["event"] == "resumed" and e["attempt"] == 2 for e in events), events
    assert "attempt 2 of request" in hist[1], hist[1]


async def test_flag_off_yield_text_is_unchanged(kb: Any) -> None:
    r, sc = await _advisory_goto(kb)
    trig = _trigger(sc.requests[1])
    assert "it is not a failure: re-issue it to continue, or change course" in trig and "resumes" not in trig
    assert r.handle.planner.requests is None and r.handle.planner.receipts is None


def test_death_and_respawn_close_open_requests() -> None:
    from rsg.commander.planner import CommanderPlanner
    from rsg.core.events import Death, Respawned

    p = CommanderPlanner.__new__(CommanderPlanner)  # only what _on_event's death branch reads
    p.requests = RequestStore()
    p.spatial = p.tree = p.progression = None
    p.view = lambda: None
    p._end_program = lambda why: None
    p.request_replan = lambda trig: None
    for ev in (Death(cause="lava", dimension=None, position=None, phase=None, recoverable=True), Respawned(dimension=None, position=None)):
        a = p.requests.open("overworld.gather", "k", pos=(0, 0, 0), igt=0.0, dim=None)
        p.requests.end(a, reason="core.timeout", handed_back=True, pos=(0, 0, 0), igt=1.0)
        assert len(p.requests) == 1
        CommanderPlanner._on_event(p, ev)
        assert len(p.requests) == 0
