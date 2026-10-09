"""R3 wired into today's gather loop (``commander.progress_stop``; docs/STUDY_EARLY_GAME.md sections 5 and 10.3).

With the flag the old ``gather_item`` loop stops on progress (``run.progress``), never on its iteration bound:

* count met -> ``[COUNT_MET]``, every route on the receipt;
* 5 fruitless routes in a row -> ``[FRUITLESS_ROUTES]``; each failing target is blacklisted (not the nearest one);
* count + 4 wanted breaks without the count arriving (drops lost) -> ``[BREAK_BUDGET]``;
* R2 (``resumable_skills``): a preempted gather resumes its request: no second camera scan, the blacklist kept.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.knowledge.facts import load_fact_base
from rsg.skills.overworld import GATHER
from rsg.skills.overworld import kit as K
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, ReceiptSink
from rsg.skills.request import REQUESTS_EXTRAS_KEY, RequestStore

OAK = "minecraft:oak_log"
R3 = frozenset({"coded_results", "progress_stop"})


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


async def harness(w: Any, facts: Any, flags: frozenset[str] = R3) -> tuple[SimHarness, ReceiptSink, RequestStore]:
    h = await SimHarness.create(w, inventory_mode="observed")
    h.facts = facts
    sink, store = ReceiptSink(), RequestStore()
    h.extras.update({STUDY_FLAGS_EXTRAS_KEY: flags, RECEIPTS_EXTRAS_KEY: sink, REQUESTS_EXTRAS_KEY: store})
    await h.views.refresh()
    return h, sink, store


async def test_count_met_is_coded_and_every_route_recorded(facts: Any) -> None:
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 4, y, 2, OAK)
    h, sink, _ = await harness(w, facts)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    r = sink.take(out.call_id)
    assert r.code == "COUNT_MET" and r.status == "succeeded" and r.value("gained.oak_log") >= 2
    assert r.value("routes") >= 2 and r.value("broken.target") >= 2 and all(rt.ok for rt in r.routes)
    assert r.text().startswith("[COUNT_MET] succeeded: gained oak_log ")


def walled_logs(w: Any, xs: list[int]) -> list[BlockPos]:
    out = []
    for x in xs:
        fill(w, x - 1, 70, 5, x + 1, 72, 7, "minecraft:obsidian")
        set_block(w, x, 71, 6, OAK)
        out.append(BlockPos(x, 71, 6))
    return out


async def test_five_fruitless_routes_stop_and_blacklist_the_failing_targets(facts: Any, monkeypatch: Any) -> None:
    w = flat_world(seed=5)
    cells = walled_logs(w, [-12, -8, -4, 4, 8, 12])
    h, sink, _ = await harness(w, facts)
    tried: list[BlockPos] = []

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        return list(cells)  # the same scan every time: only the blacklist keeps a failed target from coming back

    async def reach(run: Any, cell: BlockPos, blocks: Any, tries: int = 4) -> BlockPos:
        tried.append(cell)
        raise K.SkillFailure("overworld.unreachable", f"no stand targets {cell}")

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "reach_trunk", reach)
    monkeypatch.setattr(K, "TRUNK_APPROACH_MAX", 99)  # the old per-trunk rule out of the way: R3 alone decides
    out = await h.run_skill(GATHER, {"item": OAK, "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.reason == "overworld.no_source", out
    r = sink.take(out.call_id)
    assert r.code == "FRUITLESS_ROUTES" and r.value("routes.fruitless") == 5 and r.value("blacklisted") == 5, r.text()
    assert tried == cells[:5]  # each failing target once, in turn; the sixth never reached
    assert r.owes == "2 more oak_log" and not any(rt.ok for rt in r.routes)


async def test_flags_off_the_old_bound_decides(facts: Any, monkeypatch: Any) -> None:
    """The same world without the flag: today's loop (skip set, one approach per trunk, explore legs, the iteration bound)."""
    w = flat_world(seed=5)
    cells = walled_logs(w, [-12, -8, -4, 4, 8, 12])
    h, sink, _ = await harness(w, facts, frozenset({"coded_results"}))
    tried: list[BlockPos] = []

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        return [c for c in cells]

    async def reach(run: Any, cell: BlockPos, blocks: Any, tries: int = 4) -> BlockPos:
        tried.append(cell)
        raise K.SkillFailure("overworld.unreachable", f"no stand targets {cell}")

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "reach_trunk", reach)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    r = sink.take(out.call_id)
    assert out.reason == "overworld.no_source" and r.code == "NO_SOURCE"  # no loop code without R3
    assert tried == cells  # every walled target in turn (then the explore legs): nothing stops it after 5 fruitless routes


async def test_lost_drops_end_on_the_break_budget(facts: Any, monkeypatch: Any) -> None:
    w = flat_world(seed=7)
    for y in range(70, 80):
        set_block(w, 4, y, 2, OAK)
    h, sink, _ = await harness(w, facts)

    async def never(run: Any, items: Any) -> int:
        return 0  # every drop lost (it fell somewhere the HUD never saw)

    monkeypatch.setattr(K, "count_items", never)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 1}, tick_budget=GATHER.spec.max_tick_budget)
    r = sink.take(out.call_id)
    assert r.code == "BREAK_BUDGET" and r.value("broken.target") == 5, r.text()  # count 1 + slack 4
    assert sum(1 for e in w.truth if e.kind == "block_removed" and e.data.get("block") == OAK) == 5


async def test_a_preempted_gather_resumes_without_a_second_scan_and_keeps_its_blacklist(facts: Any, monkeypatch: Any) -> None:
    w = flat_world(seed=5)
    walled = walled_logs(w, [8])[0]
    for y in range(70, 74):
        set_block(w, -4, y, 0, OAK)
    h, sink, store = await harness(w, facts, R3 | {"resumable_skills"})
    scans: list[int] = []
    tried: list[BlockPos] = []
    real = K.reach_trunk

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        scans.append(run.now_tick())
        return [walled, BlockPos(-4, 71, 0)]

    async def reach(run: Any, cell: BlockPos, blocks: Any, tries: int = 4) -> BlockPos:
        tried.append(cell)
        if cell == walled:
            raise K.SkillFailure("overworld.unreachable", "walled in")
        if len(tried) == 2:
            run.ctx.cancel.cancel("core.preempted")  # a reflex takes the body right after the blacklist was learned
        return await real(run, cell, blocks, tries=tries)

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "reach_trunk", reach)
    o1 = await h.run_skill(GATHER, {"item": OAK, "count": 3}, tick_budget=GATHER.spec.max_tick_budget)
    assert o1.status is OutcomeStatus.CANCELLED and o1.reason == "core.preempted", o1
    r1 = sink.take(o1.call_id)
    assert r1.request_id == "r1" and "1 blacklisted" in r1.resume
    n_scans = len(scans)  # today's loop scans again after each failed target; the resumed attempt must not scan at all
    o2 = await h.run_skill(GATHER, {"item": OAK, "count": 3}, tick_budget=GATHER.spec.max_tick_budget)
    assert o2.status is OutcomeStatus.SUCCEEDED, o2.detail
    r2 = sink.take(o2.call_id)
    assert len(scans) == n_scans, "the resumed attempt probed its last scan's cells instead of a new camera scan"
    assert tried.count(walled) == 1 and r2.attempt == 2 and r2.interruptions == ("preempted",)
    assert len(store) == 0  # the skill's own decision (count met) closed the request


async def test_a_sliced_gather_re_issued_for_the_remainder_is_not_stopped_by_the_earlier_breaks(facts: Any, monkeypatch: Any) -> None:
    """Review 2026-10-08 (finding 1): the break budget is measured per attempt, like ``want`` and ``have``. Attempt 1
    asks for 5, breaks 5 logs, gains 4 (one drop lost) and is cut by a time slice; the re-issue for the 1 it owes
    resumes the request and must not stop on BREAK_BUDGET before it tries anything (5 earlier breaks >= 1 + 4)."""
    w = flat_world(seed=7)
    for y in range(70, 82):
        set_block(w, 4, y, 2, OAK)
    h, sink, store = await harness(w, facts, R3 | {"resumable_skills"})
    real_count, real_break = K.count_items, K.break_block
    breaks: list[BlockPos] = []

    async def one_lost(run: Any, items: Any) -> int:
        return max(0, await real_count(run, items) - 1)  # one drop never arrived (one log fewer than broken)

    async def brk(run: Any, cell: BlockPos, bid: str) -> Any:
        r = await real_break(run, cell, bid)
        breaks.append(cell)
        if len(breaks) == 5:
            run.ctx.cancel.cancel("core.cancelled")  # handed back right after the 5th break (as a time slice is)
        return r

    monkeypatch.setattr(K, "count_items", one_lost)
    monkeypatch.setattr(K, "break_block", brk)
    o1 = await h.run_skill(GATHER, {"item": OAK, "count": 5}, tick_budget=GATHER.spec.max_tick_budget)
    r1 = sink.take(o1.call_id)
    assert o1.status is OutcomeStatus.CANCELLED and len(breaks) == 5 and len(store) == 1, (o1, r1.text())
    o2 = await h.run_skill(GATHER, {"item": OAK, "count": 1}, tick_budget=GATHER.spec.max_tick_budget)
    r2 = sink.take(o2.call_id)
    assert r2.attempt == 2 and r2.code != "BREAK_BUDGET", r2.text()
    assert o2.status is OutcomeStatus.SUCCEEDED and len(breaks) >= 6, (o2, r2.text())
