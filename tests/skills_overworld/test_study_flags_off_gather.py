"""Flags-off proof for BUILD-C of the early-game study (docs/STUDY_EARLY_GAME.md section 13).

The goldens in ``tests/skills_overworld/data/study_flags_off/gather.json`` were recorded from the unchanged gather
(``study/early-game`` at ``541b829``, before R3 wiring, R4 and R5 landed). With every study flag OFF these SimBody
gathers must keep, byte for byte:

* the ``Outcome`` (status, reason, detail, ticks used, evidence count);
* the motor call trace (every primitive call with its arguments and result, every F3 probe);
* the world trace (blocks removed, items picked up, with the tick) and the end state (player position, counts).

``coded_results`` alone only observes (receipts), so it must give the same traces too.
``STUDY_REGEN=1`` rewrites the goldens (only ever on unchanged code).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.knowledge.facts import load_fact_base
from rsg.motor import primitives as P
from rsg.skills.overworld import GATHER
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY, ReceiptSink

GOLDEN = Path(__file__).parent / "data" / "study_flags_off" / "gather.json"
OAK = "minecraft:oak_log"
LEAVES = "minecraft:oak_leaves"


def open_tree() -> Any:
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 4, y, 2, OAK)
    return w


def low_canopy_tree() -> Any:
    """The leaf-blocked trunk of 2026-10-07: leaves from head height up, the trunk at (6, 70..74, 0)."""
    w = flat_world(seed=3)
    for y in range(71, 74):
        fill(w, 4, y, -2, 8, y, 2, LEAVES)
    fill(w, 5, 74, -1, 7, 74, 1, LEAVES)
    for y in range(70, 75):
        set_block(w, 6, y, 0, OAK)
    return w


def stone_floor() -> Any:
    w = flat_world(seed=11)
    give(w, ("minecraft:wooden_pickaxe", 1))
    return w


def tree_on_a_bank() -> Any:
    """A trunk on a 1-high bank: its drops land on the bank, above the player's level."""
    w = flat_world(seed=5)
    fill(w, 3, 70, -3, 9, 70, 3, "minecraft:dirt")
    for y in range(71, 76):
        set_block(w, 6, y, 0, OAK)
    return w


SCENARIOS: dict[str, tuple[Callable[[], Any], dict[str, Any], tuple[str, ...]]] = {
    "open_tree_2": (open_tree, {"item": OAK, "count": 2}, (OAK,)),
    "low_canopy_3": (low_canopy_tree, {"item": OAK, "count": 3}, (OAK, LEAVES)),
    "stone_2": (stone_floor, {"item": "minecraft:cobblestone", "count": 2}, ("minecraft:cobblestone",)),
    "bank_tree_3": (tree_on_a_bank, {"item": OAK, "count": 3}, (OAK,)),
}


def _s(v: Any) -> str:
    return P._short(v)


@pytest.fixture(scope="module")
def facts() -> Any:
    return load_fact_base(include_overlays=False)


async def traced_gather(facts: Any, name: str, flags: frozenset[str] = frozenset(), monkeypatch: Any = None, **extras: Any) -> dict[str, Any]:
    """Run one scenario's gather on the SimBody and fingerprint it (outcome, motor trace, world trace, end state)."""
    build, params, items = SCENARIOS[name]
    w = build()
    h = await SimHarness.create(w, inventory_mode="observed")
    h.facts = facts
    sink = ReceiptSink()
    if flags:
        h.extras[STUDY_FLAGS_EXTRAS_KEY] = flags
        h.extras[RECEIPTS_EXTRAS_KEY] = sink
    h.extras.update(extras)
    calls: list[str] = []
    run0, probe0 = P._Group._run, P.BlockPrimitives.probe

    async def run(self: Any, fn: Any, *args: Any, **kw: Any) -> Any:
        r = await run0(self, fn, *args, **kw)
        a = ", ".join([_s(x) for x in args] + [f"{k}={_s(v)}" for k, v in sorted(kw.items()) if v is not None])
        calls.append(f"{fn.__name__}({a}) -> {'ok' if r.ok else r.reason}")
        return r

    async def probe(self: Any, cell: Any) -> Any:
        p = await probe0(self, cell)
        calls.append(f"probe({_s(cell)}) -> {p.state.name} {p.block_id or ''}".rstrip())
        return p

    monkeypatch.setattr(P._Group, "_run", run)
    monkeypatch.setattr(P.BlockPrimitives, "probe", probe)
    await h.views.refresh()
    out = await h.run_skill(GATHER, params, tick_budget=GATHER.spec.max_tick_budget)
    monkeypatch.setattr(P._Group, "_run", run0)
    monkeypatch.setattr(P.BlockPrimitives, "probe", probe0)
    world = [f"{e.tick} {e.kind} {e.data.get('pos', '')} {e.data.get('block', e.data.get('item', ''))} {e.data.get('count', '')}".rstrip() for e in w.truth if e.kind in ("block_removed", "item_picked_up")]
    p = w.player
    return {
        "outcome": [out.status.value, out.reason, out.detail, out.ticks_used, len(out.evidence)],
        "end": [round(p.x, 3), round(p.y, 3), round(p.z, 3), {i: p.inventory.count(i) for i in items}],
        "world": world,
        "motor": calls,
        "receipt": sink.take(out.call_id),
    }


def _golden_part(fp: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fp.items() if k != "receipt"}


async def test_gather_flags_off_equals_the_golden(facts: Any, monkeypatch: Any) -> None:
    got = {name: _golden_part(await traced_gather(facts, name, monkeypatch=monkeypatch)) for name in SCENARIOS}
    if os.environ.get("STUDY_REGEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=1) + "\n", encoding="utf-8")
        pytest.skip("golden rewritten")
    gold = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in SCENARIOS:
        assert got[name] == gold[name], name


async def test_receipts_alone_only_observe(facts: Any, monkeypatch: Any) -> None:
    gold = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in ("open_tree_2", "stone_2"):
        fp = await traced_gather(facts, name, frozenset({"coded_results"}), monkeypatch=monkeypatch)
        assert _golden_part(fp) == gold[name], name
        assert fp["receipt"] is not None and fp["receipt"].status == "succeeded"
