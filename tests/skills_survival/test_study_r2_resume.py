"""R2 resumable skills on the SimBody (``commander.resumable_skills``; docs/STUDY_EARLY_GAME.md sections 4 and 10.2).

* the request store: freshness (hand-back only, same dimension, moved <= 16 b, <= 120 s, attempts), re-verification
  marks, the baseline rebase, close on the skill's own decision and on death;
* a sliced attempt resumes with its state and does not repeat its scan; a preempted attempt's reissue resumes; a
  stale request (moved 20 b, 130 s later, another dimension) restarts and the receipt says why; a coded failure closes;
* ``overworld.walk_to`` adopts it (detours alternate across attempts) and, flags off, walks exactly as before (golden).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world
from rsg.core.outcome import OutcomeStatus
from rsg.knowledge.facts import load_fact_base
from rsg.skills.overworld.base import FieldRun, FieldSkill, field_spec
from rsg.skills.overworld.walk import WALK_TO
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, ReceiptSink
from rsg.skills.request import REQUESTS_EXTRAS_KEY, RequestState, RequestStore, ResumeSettings, handed_back, request_key
from rsg.skills.survival.base import SkillFailure

GOLDEN = Path(__file__).parents[1] / "commander" / "data" / "study_flags_off" / "walk.json"
ON = frozenset({"coded_results", "resumable_skills"})


# --- the store ---------------------------------------------------------------------------------------------------


def test_key_ignores_amounts_and_rounds_goals() -> None:
    assert request_key("overworld.gather", {"item": "minecraft:oak_log", "count": 3}) == request_key("overworld.gather", {"item": "minecraft:oak_log", "count": 1}) == "overworld.gather item=minecraft:oak_log"
    assert request_key("overworld.walk_to", {"x": 12.4, "z": -40.2, "tol": 0.6}) == "overworld.walk_to x=12 z=-40"
    assert request_key("overworld.gather", {"item": "minecraft:stone"}) != request_key("overworld.gather", {"item": "minecraft:oak_log"})


def test_fresh_rule_and_what_a_restart_says() -> None:
    st = RequestStore(ResumeSettings())
    k = "overworld.gather item=minecraft:oak_log"
    r = st.open("overworld.gather", k, pos=(0, 64, 0), igt=10.0, dim="minecraft:overworld")
    r.targets.append((3, 65, 3))
    st.end(r, reason="core.timeout", handed_back=True, pos=(1, 64, 1), igt=30.0)
    r2 = st.open("overworld.gather", k, pos=(4, 64, 1), igt=60.0, dim="minecraft:overworld")
    assert r2 is r and r2.attempt == 2 and r2.interruptions == ["time slice"] and r2.known_targets() == [(3, 65, 3)]
    assert r2.reverify == {"moved"}  # 3 b from the checkpoint: a stance / route is recomputed, targets re-probed
    for pos, igt, dim, why in (((24, 64, 1), 70.0, "minecraft:overworld", "moved 20 b"), ((4, 64, 1), 200.0, "minecraft:overworld", "130 s IGT later"), ((4, 64, 1), 70.0, "minecraft:the_nether", "dimension"), (None, 70.0, "minecraft:overworld", "position unknown")):
        st.end(r2, reason="core.preempted", handed_back=True, pos=(4, 64, 1), igt=70.0)
        n = st.open("overworld.gather", k, pos=pos, igt=igt, dim=dim)
        assert n is not r2 and n.attempt == 1 and why in st.last_restart[k], (why, st.last_restart)
        st.close(n, "test")
        r2 = st.open("overworld.gather", k, pos=(4, 64, 1), igt=70.0, dim="minecraft:overworld")
    # attempts are bounded
    st2 = RequestStore(ResumeSettings(max_attempts=2))
    a = st2.open("s", "s", pos=(0, 0, 0), igt=0.0, dim=None)
    st2.end(a, reason="core.timeout", handed_back=True, pos=(0, 0, 0), igt=1.0)
    assert st2.open("s", "s", pos=(0, 0, 0), igt=2.0, dim=None) is a
    st2.end(a, reason="core.timeout", handed_back=True, pos=(0, 0, 0), igt=3.0)
    assert st2.open("s", "s", pos=(0, 0, 0), igt=4.0, dim=None) is not a


def test_the_skill_decision_and_the_loop_detector_close_and_death_closes_all() -> None:
    st = RequestStore()
    a = st.open("s", "a", pos=(0, 0, 0), igt=0.0, dim=None)
    st.end(a, reason="core.ok", handed_back=False, pos=(0, 0, 0), igt=1.0)
    assert st.get("a") is None and not a.open
    b = st.open("s", "b", pos=(0, 0, 0), igt=0.0, dim=None)
    st.end(b, reason="supervisor.loop", handed_back=True, pos=(0, 0, 0), igt=1.0)
    assert st.get("b") is None
    assert handed_back("core.timeout") and handed_back("supervisor.alarm") and not handed_back("supervisor.loop") and not handed_back("overworld.no_source")
    c = st.open("s", "c", pos=(0, 0, 0), igt=0.0, dim=None)
    st.end(c, reason="core.preempted", handed_back=True, pos=(0, 0, 0), igt=1.0)
    assert len(st) == 1 and st.close_all("death") == 1 and len(st) == 0


def test_rebase_keeps_the_gain_when_the_inventory_changed_in_between() -> None:
    r = RequestState("r1", "overworld.gather", "k")
    r.set_baseline({"minecraft:oak_log": 2})
    assert r.gained({"minecraft:oak_log": 5}) == 3
    r.checkpoint((0, 0, 0), 10.0, counts={"minecraft:oak_log": 5})
    # between attempts the model crafted 4 logs into planks: the gain so far (3) is kept, not -1
    assert r.rebase({"minecraft:oak_log": 1}) == 3 and "inventory" in r.reverify and r.baseline == {"minecraft:oak_log": -2}
    r.reverify.clear()
    assert r.rebase({"minecraft:oak_log": 1}) == 3 and not r.reverify
    r.remember_scan([(1, 2, 3), (4, 5, 6)], 12.0, (90.0, 10.0))
    r.blacklist.add((4, 5, 6))
    r.targets.append((7, 8, 9))
    r.state["gather.legs"] = 2
    assert r.scan_cells() == [(1, 2, 3)] and r.summary() == "2 known targets, 1 blacklisted, 2 legs walked"


# --- on the SimBody --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


async def harness(world: Any, facts: Any, flags: frozenset[str] = ON) -> tuple[SimHarness, ReceiptSink, RequestStore]:
    h = await SimHarness.create(world, inventory_mode="observed")
    h.facts = facts
    sink, store = ReceiptSink(), RequestStore()
    if flags:
        h.extras.update({STUDY_FLAGS_EXTRAS_KEY: flags, RECEIPTS_EXTRAS_KEY: sink, REQUESTS_EXTRAS_KEY: store})
    return h, sink, store


SCANS: list[int] = []


class LongParams(BaseModel):
    item: str = "minecraft:oak_log"
    count: int = 3
    preempt: bool = False
    fail: bool = False


async def _long(run: FieldRun, p: LongParams) -> Any:
    """A gather-shaped long skill: a scan (expensive) only when its request knows no targets, then slow work."""
    import asyncio

    req = await run.open_request(item=p.item)
    assert req is not None
    if not req.known_targets():
        SCANS.append(run.ctx.call.call_id)
        req.targets.extend([(3, 70, 3), (5, 70, 1)])
        req.remember_scan(list(req.targets), run.now_tick() / 20.0)
    req.state["work"] = req.state.get("work", 0) + 1
    if p.fail:
        raise SkillFailure("overworld.no_source", "nothing left", partial=False)
    if p.preempt and req.attempt == 1:
        run.ctx.cancel.cancel("core.preempted")
    for _ in range(20000):
        await run.mc.wait(5)
        await asyncio.sleep(0.002)
    return run.succeeded("never")


LONG = FieldSkill(field_spec("test.long_gather", "a long resumable gather", LongParams, 40, 40000), _long)


async def test_a_sliced_attempt_resumes_without_a_second_scan(facts: Any) -> None:
    SCANS.clear()
    h, sink, store = await harness(flat_world(seed=7), facts)
    await h.views.refresh()
    o1 = await h.run_skill(LONG, {}, tick_budget=40)  # the time slice
    assert o1.reason == "core.timeout"
    r1 = sink.take(o1.call_id)
    assert r1 is not None and r1.request_id == "r1" and r1.attempt == 1 and r1.resume == "2 known targets"
    o2 = await h.run_skill(LONG, {"count": 2}, tick_budget=40)  # the re-issue (count = what is still missing)
    r2 = sink.take(o2.call_id)
    assert len(SCANS) == 1, "the resumed attempt used the request's targets, not a new scan"
    assert r2 is not None and r2.request_id == "r1" and r2.attempt == 2 and r2.interruptions == ("time slice",)
    assert store.get("test.long_gather item=minecraft:oak_log").state["work"] == 2
    assert "attempt 2 of request r1 (resumes: 2 known targets)" in r2.with_status("yielded", code="TIME_SLICE").text()


async def test_a_preempted_attempt_reissued_resumes(facts: Any) -> None:
    SCANS.clear()
    h, sink, store = await harness(flat_world(seed=7), facts)
    await h.views.refresh()
    o1 = await h.run_skill(LONG, {"preempt": True}, tick_budget=4000)
    assert o1.status is OutcomeStatus.CANCELLED and o1.reason == "core.preempted"
    o2 = await h.run_skill(LONG, {"preempt": True}, tick_budget=40)  # the planner's one automatic reissue
    r2 = sink.take(o2.call_id)
    assert len(SCANS) == 1 and r2 is not None and r2.attempt == 2 and r2.interruptions == ("preempted",)


async def test_stale_requests_restart_and_say_why(facts: Any) -> None:
    SCANS.clear()
    w = flat_world(seed=7)
    h, sink, store = await harness(w, facts)
    await h.views.refresh()
    await h.run_skill(LONG, {}, tick_budget=40)
    w.player.x += 20.0  # moved 20 b between the attempts
    o2 = await h.run_skill(LONG, {}, tick_budget=40)
    r2 = sink.take(o2.call_id)
    assert len(SCANS) == 2 and r2.attempt == 1 and r2.request_id == "r2"
    assert any("not resumed (moved 20 b)" in e for e in r2.evidence), r2.evidence
    store.get("test.long_gather item=minecraft:oak_log").igt_s -= 130.0  # as if 130 s IGT passed
    o3 = await h.run_skill(LONG, {}, tick_budget=40)
    assert len(SCANS) == 3 and any("130 s IGT later" in e for e in sink.take(o3.call_id).evidence)


async def test_a_coded_failure_closes_the_request(facts: Any) -> None:
    SCANS.clear()
    h, sink, store = await harness(flat_world(seed=7), facts)
    await h.views.refresh()
    await h.run_skill(LONG, {}, tick_budget=40)
    o = await h.run_skill(LONG, {"fail": True}, tick_budget=400)  # resumes, then decides: no source
    assert o.reason == "overworld.no_source" and len(store) == 0
    r = sink.take(o.call_id)
    assert r.attempt == 2 and r.resume == "" and r.status == "failed"
    await h.run_skill(LONG, {}, tick_budget=40)
    assert len(SCANS) == 2  # the next request starts fresh


async def test_flag_off_no_request(facts: Any) -> None:
    from rsg.core.outcome import Issuer, SkillCall

    h, _, _ = await harness(flat_world(seed=7), facts, flags=frozenset({"coded_results"}))  # receipts on, R2 off
    await h.views.refresh()
    call = SkillCall(skill=LONG.spec.name, params={}, tick_budget=40, issued_by=Issuer.TEST, stage_epoch=0)
    ctx, lease = await h.context(call)
    try:
        run = FieldRun(ctx)
        assert await run.open_request(item="x") is None and run.request is None
    finally:
        lease.release()


# --- overworld.walk_to adopts it ---------------------------------------------------------------------------------


def _walk_world(long_wall: bool) -> Any:
    w = flat_world(seed=9, half=40, walk_inertia=True)
    if long_wall:
        fill(w, -20, 70, 3, 20, 71, 3, "minecraft:stone")
    else:
        fill(w, -1, 70, 3, 1, 71, 3, "minecraft:stone")
    return w


async def _walk(facts: Any, long_wall: bool, flags: frozenset[str]) -> tuple[Any, Any, Any]:
    w = _walk_world(long_wall)
    h, sink, store = await harness(w, facts, flags)
    await h.views.refresh()
    out = await h.run_skill(WALK_TO, {"x": 0.5, "z": 8.5, "tol": 0.6}, tick_budget=WALK_TO.spec.max_tick_budget)
    return out, w, sink


def _fp(out: Any, w: Any) -> list[Any]:
    return [out.status.value, out.reason, out.detail, out.ticks_used, round(w.player.x, 3), round(w.player.z, 3)]


async def test_walk_flags_off_equals_the_golden(facts: Any) -> None:
    got = {}
    for long_wall in (False, True):
        out, w, _ = await _walk(facts, long_wall, frozenset())
        got["long" if long_wall else "short"] = _fp(out, w)
    if os.environ.get("STUDY_REGEN") == "1":
        GOLDEN.write_text(json.dumps(got, indent=1) + "\n", encoding="utf-8")
        pytest.skip("golden rewritten")
    assert got == json.loads(GOLDEN.read_text(encoding="utf-8"))


async def test_walk_with_the_flags_walks_the_same_and_reports_its_route(facts: Any) -> None:
    gold = json.loads(GOLDEN.read_text(encoding="utf-8"))
    out, w, sink = await _walk(facts, False, ON)
    fp = _fp(out, w)
    assert fp[:2] == gold["short"][:2] and fp[4:] == gold["short"][4:]  # the same walk (one F3 read more at the start)
    r = sink.take(out.call_id)
    assert r is not None and r.routes and r.routes[0].ok and r.routes[0].start_d > r.routes[0].end_d and r.value("left_b") <= 0.7


async def test_a_blocked_walk_decides_and_closes_its_request(facts: Any) -> None:
    w = _walk_world(True)
    h, sink, store = await harness(w, facts)
    await h.views.refresh()
    o1 = await h.run_skill(WALK_TO, {"x": 0.5, "z": 8.5, "tol": 0.6}, tick_budget=WALK_TO.spec.max_tick_budget)
    assert o1.reason == "motor.blocked" and len(store) == 0  # the skill decided (blocked after its detours): closed
    r1 = sink.take(o1.call_id)
    assert r1.value("detours") == 2 and r1.routes and not r1.routes[0].ok


async def test_a_sliced_walk_resumes_and_alternates_its_detours(facts: Any) -> None:
    w = _walk_world(True)
    h, sink, store = await harness(w, facts)
    await h.views.refresh()
    params = {"x": 0.5, "z": 8.5, "tol": 0.6}
    o1 = await h.run_skill(WALK_TO, params, tick_budget=70)  # cut during its first detour
    assert o1.reason == "core.timeout", o1
    req = store.get("overworld.walk_to x=0 z=8")
    assert req is not None and req.interruptions == ["time slice"]
    tried = list(req.state.get("walk.detours", []))
    o2 = await h.run_skill(WALK_TO, params, tick_budget=WALK_TO.spec.max_tick_budget)
    r2 = sink.take(o2.call_id)
    assert r2.request_id == req.request_id and r2.attempt == 2 and r2.interruptions == ("time slice",)
    assert len(req.state["walk.detours"]) >= len(tried)
