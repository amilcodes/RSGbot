"""FIX-4 (2026-10-08 [early-fixes]): a resumed gather re-checks its saved targets before it trusts them (R2,
``commander.resumable_skills``; rsg/skills/request.py ``RequestState.revalidate``).

The eval of R2 (docs/STUDY_EARLY_GAME_EVAL.md section 3): advisory control hands a stone gather back every 20 s; the
resumed attempt walked back up the staircase to targets the first attempt saw at the surface (seed 4 attempt 2 "moved
2.4b (dy +2.0) ... broke 0 target"), and 7 of 23 resumed stone slices broke nothing. Now a resumed attempt drops

* targets seen from a feet level >= 2 b above the feet now that are above the head and out of reach (the descent);
* targets seen more than ``target_max_age_s`` ago;
* stone cells a fresh probe ring from here would not find first (beyond the 8 columns round the feet);

re-scans when nothing is kept, and the receipt says ``resumed (n targets kept, m dropped: why)``. The staircase case
fails on the old code in the R4 collect loop (it walked back up to the surface: an unseen saved cell is kept as
"unknown is not gone"); today's gather loop already dropped those cells on their probe (not visible from below), so
there only the receipt line is new.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos, Vec3
from rsg.knowledge.facts import load_fact_base
from rsg.skills.overworld import GATHER
from rsg.skills.overworld import collect as CL
from rsg.skills.overworld import kit as K
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, Receipt, ReceiptSink
from rsg.skills.request import REQUESTS_EXTRAS_KEY, RequestState, RequestStore, ResumeSettings

COBBLE = "minecraft:cobblestone"
STONE = "minecraft:stone"
R2 = frozenset({"coded_results", "resumable_skills"})  # R2 alone: today's gather loop, its resumed-scan path
R2_R4 = R2 | {"progress_stop", "collect_loop"}  # R2 with the R4 collect loop (the eval's all-on stone path)
SURFACE = [(-2, 73, 0), (-2, 73, 1)]  # stone the first attempt saw from the surface (feet y 74)


# --- the rule ----------------------------------------------------------------------------------------------------


def _resumed(feet_then: float = 74.0, igt_then: float = 100.0) -> RequestState:
    r = RequestState("r1", "overworld.gather", "overworld.gather item=minecraft:cobblestone", attempt=2)
    r.remember_scan(SURFACE, igt_then, at=(0.5, feet_then, 0.5))
    return r


def test_targets_above_a_committed_descent_and_out_of_reach_are_dropped_and_the_attempt_rescans() -> None:
    r = _resumed()
    chk = r.revalidate((4.5, 70.0, 0.5), 110.0, reach=lambda t: False)
    assert chk.kept == 0 and chk.dropped == {"above the descent": 2} and chk.rescan
    assert r.scan_cells() == [] and r.known_targets() == [] and r.summary() == "from where it stopped"
    assert chk.text() == "0 targets kept, 2 dropped: 2 above the descent; re-scanned"


def test_what_is_still_in_reach_or_was_seen_from_the_same_level_is_kept() -> None:
    r = _resumed()
    r.targets.append((5, 69, 0))  # seen at the bottom (marked at the hand-back, feet y 70): below the head
    r.mark_unmarked(105.0, 70.0)
    chk = r.revalidate((4.5, 70.0, 0.5), 110.0, reach=lambda t: t == (-2, 73, 1))
    assert chk.kept == 2 and chk.dropped == {"above the descent": 1} and not chk.rescan
    assert sorted(set(r.known_targets()) | set(r.scan_cells())) == [(-2, 73, 1), (5, 69, 0)]
    assert chk.text() == "2 targets kept, 1 dropped: 1 above the descent"
    # no descent (the same feet level): nothing is dropped for height
    r2 = _resumed(feet_then=70.0)
    assert r2.revalidate((4.5, 70.0, 0.5), 110.0, reach=lambda t: False).dropped == {}


def test_saved_targets_have_a_short_life_and_a_stone_cell_beyond_the_first_probe_ring_is_not_worth_a_walk() -> None:
    s = ResumeSettings(target_max_age_s=45.0)
    r = _resumed(feet_then=70.0, igt_then=100.0)
    chk = r.revalidate((0.5, 70.0, 0.5), 146.0, reach=lambda t: False, settings=s)  # 46 s later
    assert chk.dropped == {"stale": 2} and chk.rescan
    # FIX-4 A/B seed 5: a saved stone cell 2 b away at the feet level, behind another block, cost a whole slice; the
    # fresh ring finds the stone round the feet first (and that cell again only when there is none)
    r = RequestState("r1", "overworld.gather", "k", attempt=2)
    r.remember_scan([(-13, 63, 8), (-12, 64, 9), (-11, 62, 8), (-11, 61, 8)], 100.0, at=(0.5, 63.0, 0.5))
    chk = r.revalidate((-10.5, 63.0, 8.7), 110.0, reach=lambda t: True, near=K.stone_ring_near(Vec3(-10.5, 63.0, 8.7)))
    assert chk.dropped == {"beyond a fresh scan": 2} and r.scan_cells() == [(-12, 64, 9), (-11, 62, 8)]
    # logs (a camera sweep): no distance limit
    r = RequestState("r1", "overworld.gather", "k", attempt=2)
    r.remember_scan([(19, 70, 0)], 100.0, at=(0.5, 70.0, 0.5))
    assert r.revalidate((0.5, 70.0, 0.5), 110.0, reach=lambda t: False).kept == 1
    # a cell the request already broke is not a saved target; nothing saved at all says so
    r.remember_scan([(19, 70, 0)], 105.0, at=(0.5, 70.0, 0.5))
    assert r.revalidate((0.5, 70.0, 0.5), 110.0, done={(19, 70, 0)}).text() == "no saved targets"


def test_attempt_one_checks_nothing_and_a_fresh_sighting_resets_the_age() -> None:
    r = RequestState("r1", "overworld.gather", "k")
    r.remember_scan(SURFACE, 0.0, at=(0.5, 74.0, 0.5))
    assert r.revalidate((4.5, 60.0, 0.5), 500.0).kept == 0 and r.scan_cells() == SURFACE  # attempt 1: untouched
    r.attempt = 2
    r.mark(SURFACE[:1], 490.0, 60.0)  # seen again, from down here
    chk = r.revalidate((4.5, 60.0, 0.5), 500.0, reach=lambda t: False)
    assert chk.kept == 1 and chk.dropped == {"stale": 1}


def test_the_receipt_says_how_the_attempt_resumed() -> None:
    rc = Receipt("c1", "overworld.gather", "yielded", "TIME_SLICE", "core.timeout", request_id="r2", attempt=2, resumed="0 targets kept, 2 dropped: 2 above the descent; re-scanned", resume="1 known target")
    assert "attempt 2 of request r2, resumed (0 targets kept, 2 dropped: 2 above the descent; re-scanned) (resumes: 1 known target)" in rc.text()
    assert Receipt.from_row(rc.row()).resumed == rc.resumed


# --- on the SimBody: the eval's staircase case ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


def staircase_world() -> Any:
    """A stone plateau (feet y 74 on top) with a staircase dug east from (0, 73, 0) down to the feet at (4, 70, 0)."""
    w = flat_world(seed=11)
    fill(w, -12, 70, -12, 12, 73, 12, STONE)
    for i in range(5):
        fill(w, i, 74 - i, 0, i, 78, 0, "minecraft:air")  # step i: the feet at y 74 - i, open above
    w.player.y = 74.0
    give(w, ("minecraft:wooden_pickaxe", 1))
    return w


async def _sliced_at_the_surface_then_resumed_below(facts: Any, monkeypatch: Any, flags: frozenset[str]) -> tuple[Any, Receipt, list[tuple[int, int, int]], list[float]]:
    """Attempt 1 sees ``SURFACE`` from the top of the staircase and is handed back before its first route; the player
    is then at the bottom of the staircase (as when attempt 1 dug it). Attempt 2 is the re-issue."""
    w = staircase_world()
    h = await SimHarness.create(w, inventory_mode="observed")
    h.facts = facts
    sink, store = ReceiptSink(), RequestStore()
    h.extras.update({STUDY_FLAGS_EXTRAS_KEY: flags, RECEIPTS_EXTRAS_KEY: sink, REQUESTS_EXTRAS_KEY: store})
    await h.views.refresh()
    real_sources, real_reach, real_stance = K._sources_near, K.reach_cell, CL.take_stance
    phase = {"attempt": 1}
    routes: list[tuple[int, int, int]] = []

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        if phase["attempt"] == 1:
            return [BlockPos(*c) for c in SURFACE]
        return await real_sources(run, blocks, explored=explored)

    def cut(run: Any) -> None:
        if phase["attempt"] == 1:
            run.ctx.cancel.cancel("core.cancelled")  # handed back (a time slice, an advisory) before the first route

    async def reach(run: Any, cell: BlockPos, tries: int = 4) -> Any:
        routes.append((cell.x, cell.y, cell.z))
        cut(run)
        return await real_reach(run, cell, tries=tries)

    async def stance(run: Any, cell: BlockPos, **kw: Any) -> Any:
        routes.append((cell.x, cell.y, cell.z))
        cut(run)
        return await real_stance(run, cell, **kw)

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "reach_cell", reach)
    monkeypatch.setattr(CL, "take_stance", stance)
    o1 = await h.run_skill(GATHER, {"item": COBBLE, "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    assert o1.status is OutcomeStatus.CANCELLED and len(store) == 1, o1
    sink.take(o1.call_id)
    phase["attempt"] = 2
    routes.clear()
    w.player.x, w.player.y, w.player.z = 4.5, 70.0, 0.5  # the bottom of the staircase
    ys: list[float] = []
    w.tick_hooks.append(lambda _w: ys.append(_w.player.y))
    o2 = await h.run_skill(GATHER, {"item": COBBLE, "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    assert o2.status is OutcomeStatus.SUCCEEDED, o2.detail
    r2 = sink.take(o2.call_id)
    assert r2.attempt == 2, r2.text()
    return o2, r2, routes, ys


@pytest.mark.parametrize("flags", [R2, R2_R4], ids=["r2_gather_loop", "r2_collect_loop"])
async def test_a_resumed_stone_gather_never_climbs_back_to_targets_seen_before_the_descent(facts: Any, monkeypatch: Any, flags: frozenset[str]) -> None:
    _, r2, routes, ys = await _sliced_at_the_surface_then_resumed_below(facts, monkeypatch, flags)
    assert not set(routes) & set(SURFACE), f"the resumed attempt went for a target seen from the surface: {routes}"
    # never back at the surface (feet y 74; the old code climbed to 74.25 in the collect loop). R4's own stance search
    # may still try a stance on a step of the staircase (y 72) for a target at the feet: DEBT 2026-10-08 [early-fixes]
    assert max(ys) < 73.0, f"the resumed attempt climbed back up the staircase (feet y up to {max(ys):.1f})"
    assert "resumed (0 targets kept, 2 dropped: 2 above the descent; re-scanned)" in r2.text(), r2.text()


# --- the first scan of a resumed attempt that stands elsewhere is a full one --------------------------------------


@pytest.mark.parametrize("flags", [R2, R2_R4], ids=["r2_gather_loop", "r2_collect_loop"])
async def test_a_resumed_gather_at_the_end_of_an_explore_leg_scans_in_full_first(facts: Any, monkeypatch: Any, flags: frozenset[str]) -> None:
    """FIX-4 A/B seed 5 (Direct v2 @ advisory, R2 alone): the slice ended at the end of an explore leg; the resumed
    attempt carried the leg count, so its first scan there was the cheaper after-a-leg one and missed the trunk that the
    restart's full scan found 1.4 b away. Now a resumed attempt whose last scan was taken elsewhere scans in full."""
    from rsg.bodies.sim.testkit import set_block

    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 12, y, 2, "minecraft:oak_log")
    h = await SimHarness.create(w, inventory_mode="observed")
    h.facts = facts
    sink, store = ReceiptSink(), RequestStore()
    h.extras.update({STUDY_FLAGS_EXTRAS_KEY: flags, RECEIPTS_EXTRAS_KEY: sink, REQUESTS_EXTRAS_KEY: store})
    await h.views.refresh()
    scans: list[tuple[int, bool]] = []
    attempt = {"n": 1}

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        scans.append((attempt["n"], explored))
        return [] if attempt["n"] == 1 else [BlockPos(12, 70, 2)]

    async def leg(run: Any, n: int, *, purpose: Any = None) -> bool:
        w.player.x = 10.5  # walked 10 b east
        run.ctx.cancel.cancel("core.cancelled")  # the slice ends at the end of the leg
        await run.mc.wait(2)  # the next motor step sees it
        return True

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "explore_leg", leg)
    o1 = await h.run_skill(GATHER, {"item": "minecraft:oak_log", "count": 1}, tick_budget=GATHER.spec.max_tick_budget)
    assert o1.status is OutcomeStatus.CANCELLED and len(store) == 1, o1
    attempt["n"] = 2
    o2 = await h.run_skill(GATHER, {"item": "minecraft:oak_log", "count": 1}, tick_budget=GATHER.spec.max_tick_budget)
    assert o2.status is OutcomeStatus.SUCCEEDED, o2.detail
    assert sink.take(o2.call_id).attempt == 2
    assert [e for n, e in scans if n == 2][:1] == [False], f"the resumed attempt's first scan was the after-a-leg one: {scans}"
