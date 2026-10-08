"""R1 receipts on the SimBody (docs/STUDY_EARLY_GAME.md section 3): the run base hands every exit's receipt to the
sink, the cancellation path (a slice timeout, a preemption) included, and nothing changes with the flags off."""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import flat_world, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.knowledge.facts import load_fact_base
from rsg.skills.overworld import GATHER
from rsg.skills.overworld.base import FieldRun, FieldSkill, field_spec
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, Receipt, ReceiptSink


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


async def harness(world: Any, facts: Any, *, flags: frozenset[str] = frozenset({"coded_results"}), inventory_mode: str = "observed") -> tuple[SimHarness, ReceiptSink]:
    h = await SimHarness.create(world, inventory_mode=inventory_mode)
    h.facts = facts
    sink = ReceiptSink()
    if flags:
        h.extras[STUDY_FLAGS_EXTRAS_KEY] = flags
        h.extras[RECEIPTS_EXTRAS_KEY] = sink
    return h, sink


def tree_world() -> Any:
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 4, y, 2, "minecraft:oak_log")
    return w


async def test_sim_gather_receipt_reports_the_hud_counted_gain(facts: Any) -> None:
    w = tree_world()
    h, sink = await harness(w, facts)
    await h.views.refresh()
    out = await h.run_skill(GATHER, {"item": "minecraft:oak_log", "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    r = sink.take(out.call_id)
    assert r is not None and r.call_id == out.call_id and r.skill == "overworld.gather"
    assert r.status == "succeeded" and r.code == "OK" and r.reason == "core.ok"
    g = r.measure("gained.oak_log")
    assert g is not None and g.value >= 2 and g.confirmed  # gather_item's count comes from count_items (HUD hotbar)
    assert r.text().startswith("[OK] succeeded: gained oak_log ")
    assert Receipt.from_row(r.row()) == r


async def test_failed_gather_receipt_carries_the_reason_code(facts: Any) -> None:
    h, sink = await harness(flat_world(seed=7), facts)
    await h.views.refresh()
    out = await h.run_skill(GATHER, {"item": "minecraft:bell", "count": 1}, tick_budget=1200)  # no gather rule
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.no_source", out
    r = sink.take(out.call_id)
    assert r is not None and r.status == "failed" and r.code == "NO_SOURCE" and r.reason == out.reason
    assert __import__("dataclasses").replace(r.reconcile(out), igt_s=None) == r  # the planner adds the ticks run_skill_call measured
    assert r.text().startswith("[NO_SOURCE] failed")


async def _slow(run: FieldRun, p: Any) -> Any:
    """Gains first, then keeps working until it is cut from outside (ticks advance while it waits)."""
    import asyncio

    assert run.receipt is not None
    run.receipt.gained("minecraft:oak_log", 2, confirmed=True)
    run.receipt.count("broken.target", 2, "blocks")
    run.receipt.evidence("hotbar oak_log 0->2")
    if run.ctx.call.params.get("preempt"):
        run.ctx.cancel.cancel("core.preempted")  # what the executive's token does when a reflex takes the body
    for _ in range(20000):
        await run.mc.wait(5)
        await asyncio.sleep(0.002)
    return run.succeeded("never")


class SlowParams(__import__("pydantic").BaseModel):
    preempt: bool = False


SLOW = FieldSkill(field_spec("test.slow_collect", "a long collect that is cut", SlowParams, 40, 40000), _slow)


async def test_a_slice_timeout_still_delivers_the_receipt_with_its_gains(facts: Any) -> None:
    h, sink = await harness(tree_world(), facts)
    await h.views.refresh()
    out = await h.run_skill(SLOW, {}, tick_budget=40)  # the advisory time slice: run_skill_call's override path
    assert out.status is OutcomeStatus.FAILED and out.reason == "core.timeout"  # the Outcome is unchanged
    r = sink.take(out.call_id)
    assert r is not None, "the cancellation path wrote the receipt"
    assert r.status == "failed" and r.code == "TIMEOUT" and r.reason == "core.timeout"
    assert r.value("gained.oak_log") == 2 and r.value("broken.target") == 2 and r.evidence == ("hotbar oak_log 0->2",)
    rr = r.reconcile(out)
    assert rr.code == "TIMEOUT" and rr.igt_s is not None and rr.value("gained.oak_log") == 2
    y = rr.with_status("yielded", code="TIME_SLICE")
    assert y.text().startswith("[TIME_SLICE] yielded: gained oak_log 2; broke 2 target; fix: re-issue the same action to continue"), y.text()


async def test_a_preemption_reports_the_progress_too(facts: Any) -> None:
    h, sink = await harness(tree_world(), facts)
    await h.views.refresh()
    out = await h.run_skill(SLOW, {"preempt": True}, tick_budget=4000)
    assert out.status is OutcomeStatus.CANCELLED and out.reason == "core.preempted"
    r = sink.take(out.call_id)
    assert r is not None and r.status == "cancelled" and r.code == "PREEMPTED" and r.value("gained.oak_log") == 2


async def test_flags_off_no_receipt_and_the_same_outcome(facts: Any) -> None:
    outs = []
    for flags in (frozenset(), frozenset({"coded_results"})):
        w = tree_world()
        h, sink = await harness(w, facts, flags=flags)
        await h.views.refresh()
        out = await h.run_skill(GATHER, {"item": "minecraft:oak_log", "count": 2}, tick_budget=GATHER.spec.max_tick_budget)
        outs.append((out.status, out.reason, out.detail, out.ticks_used, len(out.evidence), w.player.inventory.count("minecraft:oak_log")))
        if not flags:
            assert len(sink) == 0 and sink.put_count == 0
    assert outs[0] == outs[1]  # receipts only observe: same outcome, same ticks, same world
