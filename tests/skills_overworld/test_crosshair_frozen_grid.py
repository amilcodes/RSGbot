"""The crosshair scan runs its whole grid as ONE frozen instant sweep when a quick-view port exists,
the facing restored inside the freeze (live 2026-10-08: the 72-view grid turned view by view with the
world running, ~15-20 s of visible spinning and game time per scan)."""

import asyncio
from types import SimpleNamespace

import rsg.motor.sweep as sweep_mod
from rsg.core.units import BlockPos, Facing, Vec3
from rsg.skills.overworld import common


def _snap(facing, block=None, block_id=None):
    return SimpleNamespace(facing=facing, targeted_block=block, targeted_block_id=block_id, position=Vec3(0.5, 64.0, 0.5),
                           f3_evidence=lambda text: text)


def _run():
    start = Facing(0.0, 0.0)
    traces = []

    async def feet():
        return _snap(start), Vec3(0.5, 64.0, 0.5)

    async def snap(*_):
        return _snap(start)

    run = SimpleNamespace(mc=SimpleNamespace(eye=lambda p: Vec3(p.x, p.y + 1.62, p.z)), last_facing=None, evidence=[],
                          feet=feet, snap=snap, trace=traces.append, add_evidence=lambda ev: run.evidence.extend(ev))
    return run, start, traces


def test_the_grid_is_one_frozen_sweep_that_ends_on_the_start_facing(monkeypatch):
    run, start, traces = _run()
    calls = []

    async def quick_sweep(mc, facings, *, channels, start):
        calls.append(list(facings))
        views = [SimpleNamespace(snap=_snap(f, BlockPos(3, 64, 1), "minecraft:gravel") if i == 20 else _snap(f)) for i, f in enumerate(facings)]
        return SimpleNamespace(views=views, frozen=True, turn_s=0.4, analyse_s=0.1)

    monkeypatch.setattr(sweep_mod, "quick_port", lambda mc: object())
    monkeypatch.setattr(sweep_mod, "quick_sweep", quick_sweep)

    async def no_scan_turn(*_a, **_k):
        raise AssertionError("closed-loop scan_turn must not run when a quick-view port exists")

    monkeypatch.setattr(common, "scan_turn", no_scan_turn)
    found = asyncio.run(common.crosshair_scan(run, ["minecraft:gravel"]))
    assert found == [BlockPos(3, 64, 1)]
    assert len(calls) == 1
    grid = calls[0]
    assert len(grid) == len(common.CROSSHAIR_PITCHES) * round(360.0 / common.CROSSHAIR_YAW_STEP) + 1
    assert grid[-1] == start  # the restoring turn is the last view, inside the freeze
    assert any("frozen" in t for t in traces)


def test_without_a_port_the_closed_loop_scan_runs(monkeypatch):
    run, _, _ = _run()
    monkeypatch.setattr(sweep_mod, "quick_port", lambda mc: None)
    looks = []

    async def scan_turn(_run, goal):
        looks.append(goal)
        return _snap(goal)

    monkeypatch.setattr(common, "scan_turn", scan_turn)
    assert asyncio.run(common.crosshair_scan(run, ["minecraft:gravel"])) == []
    assert len(looks) == len(common.CROSSHAIR_PITCHES) * round(360.0 / common.CROSSHAIR_YAW_STEP)
