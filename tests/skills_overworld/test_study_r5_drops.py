"""R5 pending drops on the SimBody (``commander.pending_drops``; docs/STUDY_EARLY_GAME.md section 7).

Every world here runs with ``inventory_mode="observed"``: counts come from the HUD hotbar and the verified ledger
(inventory-screen reads), never from the simulator's truth.

* a drop confirmed by the HUD delta;
* a log broken at feet + 4 waits for the fall and is collected from the ground;
* a drop resting on leaves above the head is abandoned and its landing cell blacklisted;
* a gain out of the hotbar's sight (a full hotbar) is unconfirmed until ONE inventory read confirms it;
* a drop that rolled down a hillside is followed down the fall line;
* drops on a 1-high bank (a ledge) are collected;
* the old gather loop never breaks while a drop is pending; flags off: ``collect_drop`` (goldens in
  test_study_flags_off_gather.py).
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.knowledge.facts import load_fact_base
from rsg.skills.overworld import GATHER
from rsg.skills.overworld import drops as D
from rsg.skills.overworld import kit as K
from rsg.skills.overworld.base import FieldRun, FieldSkill, field_spec
from rsg.skills.overworld.common import break_block, reach_cell
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, ReceiptSink

OAK = "minecraft:oak_log"
R5 = frozenset({"coded_results", "pending_drops"})


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


async def harness(w: Any, facts: Any, flags: frozenset[str] = R5) -> tuple[SimHarness, ReceiptSink]:
    h = await SimHarness.create(w, inventory_mode="observed")
    h.facts = facts
    sink = ReceiptSink()
    h.extras.update({STUDY_FLAGS_EXTRAS_KEY: flags, RECEIPTS_EXTRAS_KEY: sink})
    await h.views.refresh()
    return h, sink


# --- the tracker on one break ----------------------------------------------------------------------------------------

SEEN: list[dict[str, Any]] = []


class OneBreak(BaseModel):
    x: int
    y: int
    z: int
    block: str = OAK


async def _one_break(run: FieldRun, p: OneBreak) -> Any:
    """Reach one block, break it, and run its drop through the R5 lifecycle."""
    cell = BlockPos(p.x, p.y, p.z)
    tr = D.DropTracker(run, [p.block])
    await reach_cell(run, cell)
    before = await K.count_items(run, [p.block])
    r = await break_block(run, cell, p.block)
    assert r.ok, r
    t0 = run.now_tick()
    d = await tr.note_break(cell, before)
    land, fall = d.land, d.fall
    state = await tr.resolve(d)
    read = await tr.confirm_unconfirmed()
    SEEN.append({"state": state, "land": land, "fall": fall, "ticks": run.now_tick() - t0, "n": dict(tr.n), "black": set(tr.black), "read": read, "log": list(tr.log)})
    return run.succeeded(state)


ONE = FieldSkill(field_spec("test.one_break", "break one block and resolve its drop", OneBreak, 2400, 2400), _one_break)


async def one_break(w: Any, facts: Any, cell: tuple[int, int, int]) -> dict[str, Any]:
    h, _ = await harness(w, facts)
    out = await h.run_skill(ONE, {"x": cell[0], "y": cell[1], "z": cell[2]}, tick_budget=2400)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    return SEEN[-1]


async def test_a_drop_is_confirmed_by_the_hud_delta(facts: Any) -> None:
    w = flat_world(seed=7)
    set_block(w, 3, 70, 1, OAK)
    s = await one_break(w, facts, (3, 70, 1))
    assert s["state"] == "confirmed" and s["n"]["confirmed"] == 1 and not s["read"]  # no inventory screen needed
    assert w.player.inventory.count(OAK) == 1


async def test_a_log_at_feet_plus_4_waits_for_the_fall_and_is_collected_from_the_ground(facts: Any) -> None:
    w = flat_world(seed=7)
    set_block(w, 3, 74, 1, OAK)  # a log four blocks up, open air below it
    s = await one_break(w, facts, (3, 74, 1))
    assert s["land"] == (3, 70, 1) and s["fall"] == 4, s  # inferred from the opened column (F3 probes)
    assert s["state"] == "confirmed" and w.player.inventory.count(OAK) == 1
    assert s["ticks"] >= 25  # anticipate 5 + fall 20 before the first stand


async def test_a_drop_on_leaves_above_the_head_is_abandoned_and_its_cell_blacklisted(facts: Any) -> None:
    w = flat_world(seed=7)
    set_block(w, 3, 73, 1, "minecraft:oak_leaves")  # a leaf three up: the drop rests on it, out of pickup reach
    set_block(w, 3, 74, 1, OAK)
    s = await one_break(w, facts, (3, 74, 1))
    assert s["state"] == "abandoned" and s["n"]["abandoned"] == 1 and (3, 74, 1) in s["black"], s
    assert s["ticks"] <= 40, s  # out of reach by geometry: given up without standing out the 60-tick window
    assert w.player.inventory.count(OAK) == 0 and "out of pickup reach" in s["log"][-1]


async def test_a_drop_rolled_down_the_hillside_is_followed_down_the_fall_line(facts: Any, monkeypatch: Any) -> None:
    w = flat_world(seed=7)
    for x, top in ((4, 68), (5, 67), (6, 66), (7, 66), (8, 66)):  # a slope falling away east of the log
        fill(w, x, top, -3, x, 69, 3, "minecraft:air")
        fill(w, x, 60, -3, x, top - 1, 3, "minecraft:stone")
    set_block(w, 3, 70, 0, OAK)
    real = w.drop_item

    def rolling(dim: Any, pos: Any, stack: Any, **kw: Any) -> Any:
        kw.pop("scatter", None)
        return real(dim, pos, stack, vel=(0.32, 0.2, 0.0), **kw)  # bounced off the edge, down the slope

    monkeypatch.setattr(w, "drop_item", rolling)
    s = await one_break(w, facts, (3, 70, 0))
    assert s["land"] == (3, 70, 0)  # where it should have rested: the stand points round it found nothing
    assert s["state"] == "confirmed" and w.player.inventory.count(OAK) == 1, s
    assert w.player.y < 69  # it was picked up down the slope


async def test_a_gain_out_of_the_hotbar_sight_is_unconfirmed_until_one_inventory_read(facts: Any) -> None:
    w = flat_world(seed=7)
    give(w, *[(f"minecraft:{b}", 64) for b in ("dirt", "cobblestone", "sand", "gravel", "andesite", "diorite", "granite", "netherrack", "oak_planks")])
    set_block(w, 3, 70, 1, OAK)
    s = await one_break(w, facts, (3, 70, 1))
    assert s["state"] == "unconfirmed" and s["read"] and s["n"] == {"confirmed": 1, "abandoned": 0, "unconfirmed": 0}, s
    assert w.player.inventory.count(OAK) == 1


# --- wired into today's gather loop ------------------------------------------------------------------------------------


async def test_the_gather_never_breaks_while_a_drop_is_pending_and_reports_its_drops(facts: Any, monkeypatch: Any) -> None:
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 4, y, 2, OAK)
    h, sink = await harness(w, facts)
    trackers: list[D.DropTracker] = []
    init = D.DropTracker.__init__

    def keep(self: Any, *a: Any, **kw: Any) -> None:
        init(self, *a, **kw)
        trackers.append(self)

    pending_at_break: list[int] = []
    real_break = K.break_block

    async def brk(run: Any, cell: Any, bid: Any = None) -> Any:
        pending_at_break.append(len([d for d in trackers[-1].pending if d.state in ("anticipated", "settling")]) if trackers else 0)
        return await real_break(run, cell, bid)

    monkeypatch.setattr(D.DropTracker, "__init__", keep)
    monkeypatch.setattr(K, "break_block", brk)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 3}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert pending_at_break and set(pending_at_break) == {0}
    r = sink.take(out.call_id)
    assert r.value("drops.confirmed") == 3 and r.measure("gained.oak_log").confirmed, r.text()


async def test_drops_on_a_bank_are_collected(facts: Any) -> None:
    w = flat_world(seed=5)
    fill(w, 3, 70, -3, 9, 70, 3, "minecraft:dirt")
    for y in range(71, 76):
        set_block(w, 6, y, 0, OAK)
    h, sink = await harness(w, facts)
    out = await h.run_skill(GATHER, {"item": OAK, "count": 3}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    r = sink.take(out.call_id)
    assert r.value("drops.confirmed") == 3 and r.value("drops.abandoned") == 0
