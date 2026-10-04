"""The placement solver on SimBody: verified placements, support choice, clearing, refusals."""

from rsg.bodies.sim import testkit as tk
from rsg.core.bodylock import Priority
from rsg.core.outcome import Issuer, SkillCall
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.skills.survival.base import SkillFailure, SurvivalRun
from rsg.skills.survival.builder import Builder

import pytest


async def builder_for(make_harness, world, **kw):
    h = await make_harness(world)
    call = SkillCall(skill="survival.seal_in", tick_budget=100_000, issued_by=Issuer.TEST, stage_epoch=0)
    ctx, lease = await h.context(call, Priority.SKILL)
    run = SurvivalRun(ctx)
    return h, run, Builder(run, **kw)


def block(w, x, y, z):
    return w.block_name(w.player.dim, x, y, z)


async def test_place_on_the_floor_and_record_evidence(make_harness):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 8))
    h, run, b = await builder_for(make_harness, w)
    assert await b.place(BlockPos(2, 70, 0)) is True
    assert block(w, 2, 70, 0) == "minecraft:cobblestone"
    assert b.solid(BlockPos(2, 70, 0)) is True and b.placed == [BlockPos(2, 70, 0)]
    assert any(e.kind.value == "reading" for e in run.evidence)  # F3 targeted block after the click
    assert await b.place(BlockPos(2, 70, 0)) is False  # already solid: nothing to do
    # head height: on top of the first block (its top face is below the eye)
    assert await b.place(BlockPos(2, 71, 0)) is True
    # above the eye a top face cannot be clicked and nothing else supports the cell: refused, not faked
    with pytest.raises(SkillFailure) as e:
        await b.place(BlockPos(2, 72, 0))
    assert e.value.reason == "survival.cell_unplaceable" and block(w, 2, 72, 0) == "minecraft:air"


async def test_existing_terrain_counts_as_solid(make_harness):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 8))
    tk.set_block(w, 0, 70, 2, "minecraft:stone")
    h, run, b = await builder_for(make_harness, w)
    assert await b.place(BlockPos(0, 70, 2)) is False
    assert w.player.inventory.count("minecraft:cobblestone") == 8


async def test_plants_are_cleared_then_filled(make_harness):
    w = tk.flat_world(seed=1, floor="minecraft:grass_block")
    tk.give(w, ("minecraft:cobblestone", 8))
    tk.set_block(w, 2, 70, 0, "minecraft:grass")
    h, run, b = await builder_for(make_harness, w)
    assert await b.probe(BlockPos(2, 70, 0)) is False and BlockPos(2, 70, 0) in b.nonsolid
    assert await b.place(BlockPos(2, 70, 0)) is True
    assert block(w, 2, 70, 0) == "minecraft:cobblestone"


async def test_lava_in_a_planned_cell_stops_the_build(make_harness):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 8))
    tk.set_block(w, 2, 69, 0, "minecraft:lava")
    h, run, b = await builder_for(make_harness, w)
    st = await b.probe(BlockPos(2, 69, 0))
    assert st is False and BlockPos(2, 69, 0) in b.lava
    with pytest.raises(SkillFailure) as e:
        await b.place(BlockPos(2, 69, 0))
    assert e.value.reason == "survival.lava_in_plan"


async def test_no_blocks_fails_closed(make_harness):
    w = tk.flat_world(seed=1)
    h, run, b = await builder_for(make_harness, w)
    with pytest.raises(SkillFailure) as e:
        await b.place(BlockPos(2, 70, 0))
    assert e.value.reason == "survival.not_enough_blocks"
    assert block(w, 2, 70, 0) == "minecraft:air"


async def test_walks_to_a_stand_when_the_support_is_hidden(make_harness):
    """The far side of a block is only clickable from the far side: the builder walks round."""
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 8))
    tk.set_block(w, 0, 70, 2, "minecraft:stone")
    tk.set_block(w, 0, 71, 2, "minecraft:stone")
    h, run, b = await builder_for(make_harness, w)
    target = BlockPos(0, 70, 3)  # behind the 2-high stone post, seen from the start
    stands = [BlockPos(0, 70, 5), BlockPos(2, 70, 3), BlockPos(-2, 70, 3)]
    assert await b.place(target, stands=stands) is True
    assert block(w, 0, 70, 3) == "minecraft:cobblestone"
    assert w.player.pos != (0.5, 70.0, 0.5)


async def test_clear_breaks_and_marks(make_harness):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:stone_pickaxe", 1))
    tk.set_block(w, 1, 70, 0, "minecraft:stone")
    h, run, b = await builder_for(make_harness, w)
    assert await b.ensure_clear(BlockPos(1, 70, 0)) is True
    assert block(w, 1, 70, 0) == "minecraft:air" and b.solid(BlockPos(1, 70, 0)) is False
    assert await b.ensure_clear(BlockPos(1, 70, 0)) is False


async def test_place_all_retries_cells_without_support_yet(make_harness):
    """A wall cell over a hole is placed once its neighbour gives it a side to click."""
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 16))
    tk.fill(w, 2, 67, 1, 2, 69, 1, "minecraft:air")  # a deep hole under (2, 70, 1)
    h, run, b = await builder_for(make_harness, w)
    n = await b.place_all([BlockPos(2, 70, 1), BlockPos(2, 70, 0)], stands=[BlockPos(0, 70, 0), BlockPos(1, 70, 1)])
    assert n >= 2 and block(w, 2, 70, 1) == "minecraft:cobblestone" and block(w, 2, 70, 0) == "minecraft:cobblestone"


async def test_path_routing_around_known_blocks(make_harness):
    w = tk.flat_world(seed=1)
    h, run, b = await builder_for(make_harness, w)
    b.mark(BlockPos(0, 70, 2), True)
    assert b.path_blocked(Vec3(0.5, 70.0, 0.5), Vec3(0.5, 70.0, 4.5))
    assert not b.path_blocked(Vec3(0.5, 70.0, 0.5), Vec3(3.5, 70.0, 0.5))
    assert b.standable(BlockPos(3, 70, 0)) and not b.standable(BlockPos(0, 70, 2))
    await b.goto(BlockPos(0, 70, 4))
    assert w.player.dim is Dimension.OVERWORLD and int(w.player.z) == 4
