"""R4: the any-stance collect loop on the SimBody (``commander.collect_loop``; docs/STUDY_EARLY_GAME.md section 6).

* an oak with logs up to feet + 5 under leaves at head height: every log gathered, every break from a stance whose eye
  is within 4.5 of the block (the 1.16 reach) and at least one from beyond the old 3.2 b horizontal stand limit, leaves
  broken as ordinary soft breaks, ``reach_trunk`` / ``trunk_base`` never called, no pillar;
* a log at feet + 6 uses one pillar block;
* a stance four blocks down is never chosen (pure geometry, and in the sim: no stance, no fall);
* stone through the same loop; the 2026-10-07 leaf-blocked tree; drops on a ledge and down a hillside with R5;
* a pointed seed (``at``) is the first target;
* flags off: the existing tree tests are untouched and the gather goldens hold (test_study_flags_off_gather.py).
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos, Vec3
from rsg.knowledge.facts import load_fact_base
from rsg.motor import primitives as P
from rsg.motor.geometry import distance_to_block
from rsg.skills.overworld import GATHER
from rsg.skills.overworld import collect as CL
from rsg.skills.overworld import common as C
from rsg.skills.overworld import kit as K
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, ReceiptSink

OAK = "minecraft:oak_log"
LEAVES = "minecraft:oak_leaves"
R4 = frozenset({"coded_results", "collect_loop"})
R45 = R4 | {"pending_drops"}


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


async def harness(w: Any, facts: Any, flags: frozenset[str] = R4) -> tuple[SimHarness, ReceiptSink]:
    h = await SimHarness.create(w, inventory_mode="observed")
    h.facts = facts
    sink = ReceiptSink()
    h.extras.update({STUDY_FLAGS_EXTRAS_KEY: flags, RECEIPTS_EXTRAS_KEY: sink})
    await h.views.refresh()
    return h, sink


@pytest.fixture
def no_tree_code(monkeypatch: Any) -> None:
    async def forbidden(*a: Any, **kw: Any) -> Any:
        raise AssertionError("tree-specific code called by the collect loop")

    for mod in (K, C):
        monkeypatch.setattr(mod, "reach_trunk", forbidden)
    monkeypatch.setattr(K, "trunk_base", forbidden)


@pytest.fixture
def breaks(monkeypatch: Any) -> list[dict[str, Any]]:
    """Every target break of the collect loop: the cell, the feet, the eye-to-box distance, the horizontal gap."""
    out: list[dict[str, Any]] = []
    real = CL.break_block

    async def brk(run: Any, cell: BlockPos, bid: Any = None) -> Any:
        s = await run.snap()
        feet = s.position
        out.append({"cell": (cell.x, cell.y, cell.z), "feet": feet, "eye_d": distance_to_block(run.mc.eye(feet), cell), "h": math.hypot(cell.x + 0.5 - feet.x, cell.z + 0.5 - feet.z)})
        return await real(run, cell, bid)

    monkeypatch.setattr(CL, "break_block", brk)
    return out


@pytest.fixture
def pillars(monkeypatch: Any) -> list[Any]:
    out: list[Any] = []
    real = P.MovePrimitives.pillar_up

    async def pil(self: Any, n: int, item: str, **kw: Any) -> Any:
        out.append((n, item))
        return await real(self, n, item, **kw)

    monkeypatch.setattr(P.MovePrimitives, "pillar_up", pil)
    return out


def canopy_oak(w: Any, *, top: int = 75) -> None:
    """A trunk at (6, 70..top, 0); leaves from head height (y 71) round it, the lowest hanging at y 71."""
    for y in range(71, 74):
        fill(w, 4, y, -2, 8, y, 2, LEAVES)
    fill(w, 5, 74, -1, 7, top + 1, 1, LEAVES)
    for y in range(70, top + 1):
        set_block(w, 6, y, 0, OAK)


async def test_logs_up_to_feet_plus_5_under_a_low_canopy_from_any_stance_in_reach(facts: Any, no_tree_code: Any, breaks: list[dict[str, Any]], pillars: list[Any]) -> None:
    w = flat_world(seed=3)
    canopy_oak(w, top=75)
    w.player.x = 2.5  # four blocks from the trunk: beyond the old 3.2 b stand limit, within the 1.16 reach of its base
    h, sink = await harness(w, facts)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 6}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count(OAK) >= 6
    assert sorted(b["cell"][1] for b in breaks) == [70, 71, 72, 73, 74, 75]  # feet .. feet + 5, bottom first
    assert all(b["eye_d"] <= 4.5 for b in breaks), breaks
    assert any(b["h"] > 3.2 for b in breaks), breaks  # broken from beyond the old horizontal stand limit
    assert not pillars  # feet + 5 is within reach from the ground beside the trunk
    r = sink.take(out.call_id)
    assert r.code == "COUNT_MET" and r.value("broken.target") == 6 and r.value("broken.soft") >= 1, r.text()  # leaves: ordinary breaks


async def test_a_log_at_feet_plus_6_uses_one_pillar_block(facts: Any, no_tree_code: Any, breaks: list[dict[str, Any]], pillars: list[Any]) -> None:
    w = flat_world(seed=3)
    for y in range(70, 77):
        set_block(w, 6, y, 0, OAK)
    give(w, ("minecraft:dirt", 4))
    h, sink = await harness(w, facts, R45)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 7}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert pillars == [(1, "minecraft:dirt")] and w.player.inventory.count("minecraft:dirt") == 3
    top = [b for b in breaks if b["cell"][1] == 76]
    assert top and top[0]["feet"].y >= 71.0 and top[0]["eye_d"] <= 4.5


def test_a_stance_four_blocks_down_is_never_offered() -> None:
    here = Vec3(0.5, 74.0, 0.5)
    for cell in (BlockPos(3, 70, 0), BlockPos(4, 69, 0), BlockPos(2, 72, 3)):
        st = C.reach_stances(cell, here, reach=4.5, eye_height=1.62)
        assert st and min(s.feet.y for s in st) >= 71
        assert all(distance_to_block(Vec3(s.feet.x + 0.5, s.feet.y + s.pillar + 1.62, s.feet.z + 0.5), cell) <= 4.0 for s in st)
        assert all((s.feet.x, s.feet.z) != (cell.x, cell.z) or cell.y - s.feet.y >= 3 for s in st)  # in its column only 3+ below it
    # tiers: the feet level first, then one up / down (probed floor), then a pillar
    st = C.reach_stances(BlockPos(6, 76, 0), Vec3(2.5, 70.0, 0.5), reach=4.5, eye_height=1.62)
    assert st[0].feet.y == 71 and st[0].pillar == 0 and st[-1].pillar == 1 and not any(s.feet.y == 70 and s.pillar == 0 for s in st)


async def test_in_the_sim_a_target_reachable_only_from_four_blocks_down_has_no_stance(facts: Any, monkeypatch: Any) -> None:
    w = flat_world(seed=3)
    fill(w, -12, 70, -12, 12, 73, 12, "minecraft:stone")  # a plateau: the feet at y 74
    fill(w, 3, 70, -3, 9, 73, 3, "minecraft:air")  # a pit four blocks deep east of the player
    set_block(w, 6, 70, 0, OAK)
    w.player.y = 74.0
    h, sink = await harness(w, facts)

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        return [BlockPos(6, 70, 0)]

    async def no_leg(*a: Any, **kw: Any) -> bool:
        return False

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "explore_leg", no_leg)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 1}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.reason == "overworld.no_source"
    r = sink.take(out.call_id)
    assert r.code == "NO_STANCE_IN_REACH" and r.value("blacklisted") == 1, r.text()
    assert w.player.y >= 74.0 and not any(e.kind == "player_damaged" for e in w.truth)


async def test_stone_through_the_same_loop(facts: Any) -> None:
    w = flat_world(seed=11)
    give(w, ("minecraft:wooden_pickaxe", 1))
    h, sink = await harness(w, facts)
    out = await h.run_skill(GATHER, {"item": "minecraft:cobblestone", "count": 3}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:cobblestone") >= 3
    assert sink.take(out.call_id).code == "COUNT_MET"


async def test_a_pointed_seed_is_the_first_target(facts: Any, breaks: list[dict[str, Any]], monkeypatch: Any) -> None:
    w = flat_world(seed=7)
    for y in range(70, 73):
        set_block(w, 4, y, 2, OAK)
    set_block(w, -5, 70, -3, OAK)
    scans: list[int] = []
    real = K._sources_near

    async def sources(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        scans.append(1)
        return await real(run, blocks, explored=explored)

    monkeypatch.setattr(K, "_sources_near", sources)
    h, sink = await harness(w, facts)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 1, "at": [-5, 70, -3]}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert breaks[0]["cell"] == (-5, 70, -3) and not scans  # the seed, probed once; no camera scan


async def test_the_flag_off_gather_rejects_nothing_new_but_ignores_no_seed(facts: Any) -> None:
    """``at`` is accepted with the flag off and ignored (the old loop has no seed)."""
    w = flat_world(seed=7)
    for y in range(70, 73):
        set_block(w, 4, y, 2, OAK)
    h, _ = await harness(w, facts, frozenset())
    out = await h.run_skill(GATHER, {"item": OAK, "count": 1, "at": [4, 70, 2]}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail


def low_canopy_tree() -> Any:
    """The scene of test_study_flags_off_gather.py (its golden: 887 ticks for 3 logs flags off)."""
    w = flat_world(seed=3)
    for y in range(71, 74):
        fill(w, 4, y, -2, 8, y, 2, LEAVES)
    fill(w, 5, 74, -1, 7, 74, 1, LEAVES)
    for y in range(70, 75):
        set_block(w, 6, y, 0, OAK)
    return w


def tree_on_a_bank() -> Any:
    """The scene of test_study_flags_off_gather.py (its golden: 354 ticks for 3 logs flags off)."""
    w = flat_world(seed=5)
    fill(w, 3, 70, -3, 9, 70, 3, "minecraft:dirt")
    for y in range(71, 76):
        set_block(w, 6, y, 0, OAK)
    return w


@pytest.mark.parametrize("flags", [R4, R45])
async def test_the_low_canopy_and_the_bank_tree_with_the_loop(facts: Any, flags: frozenset[str], no_tree_code: Any) -> None:
    for build, n in ((low_canopy_tree, 3), (tree_on_a_bank, 3)):
        w = build()
        h, sink = await harness(w, facts, flags)
        out = await h.run_skill(GATHER, {"item": OAK, "count": n}, tick_budget=GATHER.spec.max_tick_budget)
        assert out.status is OutcomeStatus.SUCCEEDED, (build.__name__, out.detail)
        r = sink.take(out.call_id)
        assert r.code == "COUNT_MET" and r.value("routes.fruitless") == 0, (build.__name__, r.text())


def test_a_column_above_an_opened_cell_is_dug_from_inside_it_and_an_unknown_overhead_line_costs_more() -> None:
    """Under a canopy every slanted line to a log three up runs through the leaf right above the head (never broken):
    such stances cost OVERHEAD_LINE_PRICE more; standing in the opened column below the log is offered."""
    cell = BlockPos(4, 78, -2)
    here = Vec3(3.7, 75.0, -1.2)
    opened = {(4, 75, -2), (4, 76, -2), (4, 77, -2)}
    st = C.reach_stances(cell, here, reach=4.5, eye_height=1.62, open_cells=opened)
    inside = [s for s in st if (s.feet.x, s.feet.y, s.feet.z) == (4, 75, -2)]
    assert inside and st.index(inside[0]) < 3, st[:4]
    adjacent = next(s for s in st if (s.feet.x, s.feet.y, s.feet.z) == (3, 75, -2))
    assert adjacent.price >= C.OVERHEAD_LINE_PRICE
    assert not any((s.feet.x, s.feet.z) == (4, -2) and s.feet.y > 75 for s in st)  # never within 3 below it


async def test_the_2026_10_07_leaf_blocked_tree_fixture(facts: Any, no_tree_code: Any) -> None:
    """F1's leaf_blocked_tree_loop (synthetic stand-in terrain): 5 logs within the live call's 1200-tick budget."""
    from rsg.bodies.sim.incident import world_from_fixture

    w = world_from_fixture("rsg/live/data/incidents/leaf_blocked_tree_loop.yaml", 0)
    h, sink = await harness(w, facts, R45)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 5}, tick_budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    r = sink.take(out.call_id)
    assert r.code == "COUNT_MET" and r.value("drops.confirmed") == 5 and r.value("routes.fruitless") == 0, r.text()


async def test_no_explore_leg_after_digging_down_met_the_stone_count(facts: Any, monkeypatch: Any) -> None:
    """Review 2026-10-08 (finding 8): with no exposed stone in view the loop digs down; once that meets the count the
    loop ends on COUNT_MET and never walks an exploration leg (the old loop's ``got < n`` guard)."""
    w = flat_world(seed=7)
    give(w, ("minecraft:wooden_pickaxe", 1))
    h, sink = await harness(w, facts)
    legs: list[int] = []

    async def none_in_view(run: Any, blocks: Any, explored: bool = False) -> list[BlockPos]:
        return []

    async def dig(run: Any, item: str, need: int, tool: Any, counted: Any) -> bool:
        give(w, ("minecraft:cobblestone", need))  # the staircase's front columns gave the count
        return True

    async def leg(run: Any, n: int, purpose: str = "") -> bool:
        legs.append(n)
        return True

    monkeypatch.setattr(K, "_sources_near", none_in_view)
    monkeypatch.setattr(K, "dig_for_stone", dig)
    monkeypatch.setattr(K, "explore_leg", leg)
    out = await h.run_skill(GATHER, {"item": "minecraft:cobblestone", "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    r = sink.take(out.call_id)
    assert r.code == "COUNT_MET" and r.value("gained.cobblestone") == 2, r.text()  # (UNVERIFIED: the stub dig left no evidence)
    assert legs == [], f"walked {len(legs)} exploration legs after the count was dug"
