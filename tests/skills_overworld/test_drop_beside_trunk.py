"""T2 (four logs): the quick drop collection walked into the broken log's column, under the rest of
the trunk, so the next log was overhead (refused by the motor, then a step off). It now stops
beside the cell first: the drop is inside the pickup reach from there."""

import math
from types import SimpleNamespace

import rsg.skills.overworld.kit as kit
from rsg.core.units import BlockPos, Vec3


def _run(start: Vec3, pickup_at: float = 1.4):
    state = {"pos": start, "walks": []}

    async def feet():
        return None, state["pos"]

    async def walk_to(goal, tol):
        p = state["pos"]
        d = math.hypot(goal.x - p.x, goal.z - p.z)
        f = max(0.0, (d - tol * 0.9) / d) if d > 0 else 0.0
        state["pos"] = Vec3(p.x + (goal.x - p.x) * f, p.y, p.z + (goal.z - p.z) * f)
        state["walks"].append((round(goal.x, 2), round(goal.z, 2), tol))
        return SimpleNamespace(ok=True, reason="core.ok")

    async def wait(ticks):
        return None

    run = SimpleNamespace(feet=feet, m=SimpleNamespace(move=SimpleNamespace(walk_to=walk_to)), mc=SimpleNamespace(wait=wait), keep=lambda r: None, trace=lambda *_: None, evidence=[])
    return run, state


async def test_the_drop_is_collected_from_beside_the_cell(monkeypatch):
    cell = BlockPos(5, 64, 0)
    run, state = _run(Vec3(2.5, 64.0, 0.5))  # broke it from 3 blocks away

    async def count_items(_run, _items):
        p = state["pos"]
        return 1 if math.hypot(p.x - 5.5, p.z - 0.5) <= 1.4 else 0

    monkeypatch.setattr(kit, "count_items", count_items)
    assert await kit.collect_drop(run, cell, ["minecraft:oak_log"], 0)
    assert state["walks"] == [(5.5, 0.5, 0.9)]  # one walk, stopping beside the column
    p = state["pos"]
    assert math.floor(p.x) != 5 or math.floor(p.z) != 0  # not inside the trunk's column
