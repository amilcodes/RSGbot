"""craft_kit / staircase outcomes and receipts (early-fixes FIX-1; docs/STUDY_EARLY_GAME_EVAL.md sections 2 and 6).

* **Outcome (flags off, a pre-existing bug).** A craft that made its item ended ``FAILED core.timeout``: after the item
  was crafted (~1.5 s IGT) the station pick-up ran the survival item sweep (a camera scan for item detections, then a
  grid walk, never count-verified: 18-40 s), and Direct v2's 40 s craft budget cut the call. The pick-up is now the
  count-verified quick collection, and a station is left standing when the budget left is below the reserve.
* **Receipt (``coded_results``).** craft_kit said "broke 0 target; routes 0" (the last inner gather's loop counters) and
  a stone gather by staircase said the same after 6-8 cobblestone came out of it. A receipt now carries what the skill
  produced: crafted items, the gains of all its gathers, the staircase's steps / blocks broken / depth.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.skills.overworld import CRAFT_KIT, GATHER, STAIRCASE_DOWN
from rsg.skills.overworld.config import OverworldConfig
from rsg.skills.overworld.kit import OVERWORLD_MEMORY_KEY, OverworldMemory
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, ReceiptSink

WOODEN_PICKAXE = {"minecraft:wooden_pickaxe": 1}
TABLE = "minecraft:crafting_table"


def _inv(w: Any, item: str) -> int:
    return w.player.inventory.count(item)


def _tables_standing(w: Any) -> int:
    p = w.player
    n = 0
    for x in range(int(p.x) - 6, int(p.x) + 7):
        for y in range(int(p.y) - 3, int(p.y) + 4):
            for z in range(int(p.z) - 6, int(p.z) + 7):
                n += w.block_name(p.dim, x, y, z) == TABLE
    return n


def _study(*flags: str) -> tuple[ReceiptSink, dict[str, Any]]:
    sink = ReceiptSink()
    return sink, {STUDY_FLAGS_EXTRAS_KEY: frozenset(flags), RECEIPTS_EXTRAS_KEY: sink}


# -- the outcome (flags off) ------------------------------------------------------------------------------------------


async def test_a_made_kit_is_not_cut_by_the_station_pick_up(make_harness, run_skill):
    """The item is made in ~1.5 s; the table pick-up must not eat the budget (old: ~22 s of item sweep after it, so a
    20 s budget read core.timeout with the wooden pickaxe in the inventory)."""
    w = flat_world(seed=11)
    give(w, ("minecraft:oak_log", 3))
    h = await make_harness(w, inventory_mode="observed")
    t0 = w.tick
    out = await run_skill(h, CRAFT_KIT, {"items": WOODEN_PICKAXE, "gather": False}, budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert _inv(w, "minecraft:wooden_pickaxe") == 1
    assert _inv(w, TABLE) == 1 and _tables_standing(w) == 0  # picked up, verified by the count
    assert (w.tick - t0) / 20.0 < 15.0


async def test_the_station_is_left_standing_when_the_budget_left_is_short(make_harness, run_skill):
    """Less budget left than the pick-up reserve: the made kit succeeds and the table stays, remembered for later."""
    w = flat_world(seed=12)
    give(w, ("minecraft:oak_log", 3))
    h = await make_harness(w, inventory_mode="observed")
    mem = OverworldMemory()
    out = await run_skill(h, CRAFT_KIT, {"items": WOODEN_PICKAXE, "gather": False}, budget=400, overworld_config=OverworldConfig(station_pickup_reserve_s=19.0), **{OVERWORLD_MEMORY_KEY: mem})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "left at" in out.detail and "(budget)" in out.detail
    assert _inv(w, "minecraft:wooden_pickaxe") == 1
    assert _inv(w, TABLE) == 0 and _tables_standing(w) == 1
    assert [b for _, b in mem.stations] == [TABLE]


# -- the receipts (coded_results) -------------------------------------------------------------------------------------


async def test_craft_kit_receipt_reports_crafted_items_not_loop_counters(make_harness, run_skill):
    """An S1 kit from a tree and a stone floor: the receipt lists what was crafted and gathered; the inner gathers'
    routes / target breaks / drops are not the kit's numbers."""
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 3, y, 2, "minecraft:oak_log")
    h = await make_harness(w, inventory_mode="observed")
    sink, extras = _study("coded_results", "progress_stop", "pending_drops")
    out = await run_skill(h, CRAFT_KIT, {"items": {"minecraft:stone_pickaxe": 1}, "gather": True}, **extras)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    r = sink.take(out.call_id)
    names = {m.name for m in r.measures}
    assert r.value("crafted.stone_pickaxe") == 1 and r.value("crafted.wooden_pickaxe") == 1 and r.value("crafted.crafting_table") == 1
    assert r.value("gained.cobblestone") >= 3 and r.value("gained.oak_log") >= 2
    assert not names & {"routes", "routes.fruitless", "broken.target", "broken.soft", "blacklisted"}
    assert not any(n.startswith("drops.") for n in names)
    t = r.text()
    assert t.startswith("[OK] succeeded: crafted ") and "stone_pickaxe 1" in t and "gained " in t
    assert "routes" not in t and "broke 0 target" not in t


async def test_gains_of_several_gathers_in_one_kit_add_up(make_harness, run_skill, monkeypatch):
    """Several short log gathers inside one craft_kit: the receipt's gain is their sum (each loop reports its own gain
    since its start; it was overwritten by the last loop's)."""
    from rsg.skills.overworld import kit as K

    w = flat_world(seed=8)
    for y in range(70, 75):
        set_block(w, 3, y, 2, "minecraft:oak_log")
    h = await make_harness(w, inventory_mode="observed")
    sink, extras = _study("coded_results")
    got: list[int] = []
    orig = K.gather_item

    async def one_at_a_time(run: Any, item: str, n: int, **kw: Any) -> int:
        got.append(await orig(run, item, 1, **kw))  # a short gather: the kit re-plans and gathers again
        return got[-1]

    monkeypatch.setattr(K, "gather_item", one_at_a_time)
    out = await run_skill(h, CRAFT_KIT, {"items": WOODEN_PICKAXE, "gather": True}, **extras)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    r = sink.take(out.call_id)
    assert len(got) >= 2 and all(g >= 1 for g in got), got
    assert r.value("gained.oak_log") == sum(got)  # the sum, not the last loop's
    assert r.value("crafted.wooden_pickaxe") == 1, (r.text(), out.detail)


def _dirt_over_stone(seed: int) -> Any:
    """Dirt down to y 66 (no stone within a block of the feet), stone below: the stone gather digs a staircase."""
    w = flat_world(seed=seed, floor="minecraft:dirt")
    fill(w, -14, 66, -14, 14, 69, 14, "minecraft:dirt")
    fill(w, -14, 40, -14, 14, 65, 14, "minecraft:stone")
    return w


async def test_a_stone_gather_by_staircase_reports_the_staircase(make_harness, run_skill):
    w = _dirt_over_stone(9)
    give(w, ("minecraft:wooden_pickaxe", 1))
    h = await make_harness(w, inventory_mode="observed")
    sink, extras = _study("coded_results", "progress_stop")
    y0 = int(w.player.y)
    out = await run_skill(h, GATHER, {"item": "minecraft:cobblestone", "count": 3}, budget=GATHER.spec.max_tick_budget, **extras)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    r = sink.take(out.call_id)
    assert r.code == "COUNT_MET" and r.value("gained.cobblestone") >= 3
    steps, broke, depth = r.value("staircase.steps"), r.value("broken.staircase"), r.value("staircase.depth")
    assert steps >= 1 and depth == y0 - int(w.player.y) >= 1
    assert broke >= r.value("gained.cobblestone")  # stone and the dirt above it came out of the front columns
    assert r.value("staircase.feet_y") == int(w.player.y)
    t = r.text()
    assert f"staircase {int(steps)} steps, {int(depth)}b down to y {int(w.player.y)}, broke {int(broke)}" in t
    assert "broke 0 target" not in t and "routes 0" not in t


async def test_staircase_down_receipt_reports_steps_depth_and_breaks(make_harness, run_skill):
    w = flat_world(seed=10)
    fill(w, -12, 40, -12, 12, 69, 24, "minecraft:stone")
    give(w, ("minecraft:stone_pickaxe", 1))
    h = await make_harness(w)
    sink, extras = _study("coded_results")
    out = await run_skill(h, STAIRCASE_DOWN, {"heading": "south", "target_y_min": 62, "target_y_max": 64, "strip_mine": False, "mine_ores": False}, **extras)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    r = sink.take(out.call_id)
    y = int(w.player.y)
    assert r.value("staircase.depth") == 70 - y and r.value("staircase.steps") == 70 - y
    assert r.value("broken.staircase") >= 2 * (70 - y)  # feet and below of each front column at least (head is air)
    assert not {m.name for m in r.measures} & {"start_y", "feet_y", "turns"}  # run.data's bookkeeping is not a measure
    assert r.text().startswith(f"[OK] succeeded: staircase {70 - y} steps, {70 - y}b down to y {y}, broke ")


async def test_flags_off_craft_kit_has_no_receipt(make_harness, run_skill):
    w = flat_world(seed=13)
    give(w, ("minecraft:oak_log", 3))
    h = await make_harness(w, inventory_mode="observed")
    sink = ReceiptSink()
    out = await run_skill(h, CRAFT_KIT, {"items": WOODEN_PICKAXE, "gather": False}, budget=800, **{RECEIPTS_EXTRAS_KEY: sink})
    assert out.status is OutcomeStatus.SUCCEEDED and len(sink) == 0


pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
