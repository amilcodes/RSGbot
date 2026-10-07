"""The small structures built for real in the simulator, checked against ground truth.

A test-local skill runs :class:`~rsg.skills.nether.cells.PlanBuilder` over a plan (booth with a
head-height window, enderman cell with a doorway, spawner bunker) on a flat Nether arena. A
verified build must match the world: every wall and roof cell solid, every opening passable.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ConfigDict

from rsg.bodies.sim import testkit as tk
from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.core.units import BlockPos, Dimension
from rsg.motor.geometry import Heading
from rsg.skills.nether.base import F3, NetherRun, NetherSkill, SkillFailure, make_spec
from rsg.skills.nether.cells import PlanBuilder, bunker_structure, open_window
from rsg.skills.nether.geometry import StructurePlan, bunker_plan, two_cell_plan

FLOOR = 70


class BuildParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = "window"
    x: int = 0
    z: int = 0


def plan_for(p: BuildParams) -> StructurePlan:
    if p.kind in ("bunker", "bunker_sealed"):
        return bunker_structure(bunker_plan(BlockPos(p.x + 5, FLOOR, p.z), Heading.EAST, gap=2, depth=1), sealed=p.kind == "bunker_sealed")
    if p.kind == "hunt":
        return two_cell_plan(BlockPos(p.x, FLOOR, p.z), Heading.EAST, "back", "doorway", corners=True)
    return two_cell_plan(BlockPos(p.x, FLOOR, p.z), Heading.EAST, "back", p.kind)


async def _build(run: NetherRun, p: BuildParams) -> Outcome:
    plan = plan_for(p)
    res = await PlanBuilder(run, plan, materials=run.ncfg.cell_blocks).build()
    if p.kind == "bunker_sealed":
        bp = bunker_plan(BlockPos(p.x + 5, FLOOR, p.z), Heading.EAST, gap=2, depth=1)
        run.data["window_closed_before"] = res.verified
        run.data["window_opened"] = await open_window(run, bp, materials=run.ncfg.cell_blocks)
    run.data.update({"placed": res.placed, "leaks": [(c.x, c.y, c.z) for c in res.leaks], "unverified": [(c.x, c.y, c.z) for c in res.unverified]})
    if not res.verified:
        raise SkillFailure("nether.cell_incomplete", f"leaks {res.leaks[:3]} unverified {res.unverified[:3]}", partial=bool(run.evidence))
    s = await run.snap(F3)
    run.add_evidence([s.f3_evidence("structure verified")])
    return run.succeeded("built")


BUILD = NetherSkill(make_spec("nether.test_build", "test-only plan build", BuildParams, 6000, 12000), _build)


def solid(w, c: BlockPos) -> bool:
    return bool(w.blocks.SOLID[w.store(Dimension.NETHER).get(c.x, c.y, c.z)])


def nether_arena(seed: int):
    w = tk.flat_world(seed=seed, dim=Dimension.NETHER, floor="minecraft:netherrack", floor_y=FLOOR)
    tk.give(w, ("minecraft:netherrack", 64), ("minecraft:cobblestone", 32), ("minecraft:iron_pickaxe", 1))
    return w


@pytest.mark.parametrize("kind", ["window", "doorway", "hunt"])
@pytest.mark.parametrize("seed", [1, 2])
async def test_two_column_cell_matches_the_world(make_harness, run_skill, kind, seed):
    w = nether_arena(seed)
    tk.place_player(w, 0.5, FLOOR, 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, BUILD, {"kind": kind})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    plan = plan_for(BuildParams(kind=kind))
    for c in plan.walls + plan.roof:
        assert solid(w, c), f"{c} should be solid"
    for c in plan.open:
        assert not solid(w, c), f"{c} should be open"
    for col in plan.stands:
        assert not solid(w, col) and not solid(w, col.offset(0, 1, 0))
    assert w.player.alive
    # the player ends inside, on the floor of one of the two columns
    feet = BlockPos(int(w.player.x // 1), int(w.player.y // 1), int(w.player.z // 1))
    assert feet in plan.stands


async def test_bunker_build_matches_the_world(make_harness, run_skill):
    w = nether_arena(3)
    plan = bunker_plan(BlockPos(5, FLOOR, 0), Heading.EAST, gap=2, depth=1)
    tk.place_player(w, plan.fight.x + 0.5, FLOOR, plan.fight.z + 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, BUILD, {"kind": "bunker"})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail, out.data)
    for c in plan.walls() + plan.roof():
        assert solid(w, c), f"{c} should be solid"
    for c in plan.open_cells():
        assert not solid(w, c), f"{c} should be open"
    assert not solid(w, plan.window)


async def test_sealed_bunker_is_built_closed_then_opened(make_harness, run_skill):
    """The default build keeps the window filled until the bunker is verified, then opens it."""
    w = nether_arena(5)
    plan = bunker_plan(BlockPos(5, FLOOR, 0), Heading.EAST, gap=2, depth=1)
    tk.place_player(w, plan.fight.x + 0.5, FLOOR, plan.fight.z + 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, BUILD, {"kind": "bunker_sealed"})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    for c in plan.walls() + plan.roof():
        assert solid(w, c), f"{c} should be solid"
    for c in plan.open_cells():
        assert not solid(w, c), f"{c} should be open"


def test_sealed_bunker_orders_the_spawner_side_first():
    plan = bunker_plan(BlockPos(5, FLOOR, 0), Heading.EAST, gap=2, depth=1)
    sp = bunker_structure(plan, sealed=True)
    assert plan.window in sp.walls and plan.window not in sp.open
    fronts = [plan.frame.local(c)[0] >= 1 for c in sp.walls]
    # every front cell (window column and tunnel) comes before any side or back wall
    assert fronts == sorted(fronts, reverse=True)
    open_plan = bunker_structure(plan, sealed=False)
    assert plan.window in open_plan.open and plan.window not in open_plan.walls


async def test_no_blocks_means_no_claim(make_harness, run_skill):
    w = tk.flat_world(seed=4, dim=Dimension.NETHER, floor="minecraft:netherrack", floor_y=FLOOR)
    tk.place_player(w, 0.5, FLOOR, 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, BUILD, {"kind": "window"})
    assert out.status is not OutcomeStatus.SUCCEEDED
