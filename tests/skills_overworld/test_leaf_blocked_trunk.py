"""A tree whose leaves hang at head height (live S1 2026-10-07, attempt 162022, 16:35).

The user, watching: "it keeps running towards a tree but its leaves are at 2 blocks high so it can't
get as close as it would like, then it backs off and does the whole loop again". The spotter's log
pixel lay in the canopy; ``reach_cell`` only tried stands at the log's own level (all skipped: they
were above the ground), broke no leaf from them, and the leaf right overhead under the canopy cannot be
broken (never overhead): "no stand targets" after ~30 s of walking round the tree, and the next scan
chose the same tree.

* ``reach_trunk`` targets the trunk's lower logs (down to the feet level) from under the canopy,
  breaking the leaves in the line of sight;
* ``reach_cell`` takes stands on the ground for a cell above the head and clears the line of sight
  from every stand;
* the gather walks at one trunk at most once per call (another log of a trunk whose approach failed is
  not chosen again).
"""

from __future__ import annotations

from pydantic import BaseModel

from rsg.bodies.sim.testkit import fill, flat_world, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.skills.overworld import GATHER
from rsg.skills.overworld import common as C
from rsg.skills.overworld import kit as K
from rsg.skills.overworld.base import FieldSkill, field_spec

OAK = "minecraft:oak_log"
LEAVES = "minecraft:oak_leaves"
TRUNK = (6, 0)


def leafy_tree(w, *, bush: bool = False) -> None:
    """A trunk at (6, 70..74, 0) under a canopy whose lowest leaves hang at head height (y 71); with
    ``bush`` the trunk base is hidden by leaves at the feet level too."""
    tx, tz = TRUNK
    if bush:
        fill(w, tx - 1, 70, tz - 1, tx + 1, 70, tz + 1, LEAVES)
    for y in range(71, 74):
        fill(w, tx - 2, y, tz - 2, tx + 2, y, tz + 2, LEAVES)
    fill(w, tx - 1, 74, tz - 1, tx + 1, 74, tz + 1, LEAVES)
    for y in range(70, 75):
        set_block(w, tx, y, tz, OAK)


REACHED: list[tuple[int, int, int]] = []


class _P(BaseModel):
    y: int = 73
    trunk: bool = True


async def _reach_body(run, p: _P):
    cell = BlockPos(TRUNK[0], p.y, TRUNK[1])
    if p.trunk:
        got = await C.reach_trunk(run, cell, [OAK], tries=4)
    else:
        await C.reach_cell(run, cell, tries=4)
        got = cell
    REACHED.append((got.x, got.y, got.z))
    return run.succeeded("reached")


REACH = FieldSkill(field_spec("test.reach_log", "reach a log in a canopy", _P, 1200, 2400), _reach_body)


async def test_the_trunk_under_a_low_canopy_is_reached_at_its_base(make_harness, run_skill):
    for bush in (False, True):
        w = flat_world(seed=3)
        leafy_tree(w, bush=bush)
        h = await make_harness(w)
        t0 = w.tick
        out = await run_skill(h, REACH, {"y": 73, "trunk": True}, budget=1200)
        assert out.status is OutcomeStatus.SUCCEEDED, (bush, out.detail)
        assert REACHED[-1] == (6, 70, 0), bush  # the base log, not the one in the leaves
        assert w.tick - t0 < 400, (bush, w.tick - t0)  # one walk in, no round of the tree


async def test_a_log_above_the_head_is_reached_from_stands_on_the_ground(make_harness, run_skill):
    w = flat_world(seed=3)
    leafy_tree(w)
    h = await make_harness(w)
    out = await run_skill(h, REACH, {"y": 73, "trunk": False}, budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail  # was "no stand targets 6,73,0 (no stand)"


async def test_the_gather_never_walks_at_the_same_failed_trunk_twice(make_harness, run_skill, monkeypatch):
    w = flat_world(seed=5)
    leafy_tree(w)
    fill(w, 5, 70, -1, 7, 75, 1, "minecraft:obsidian")  # the first tree walled in: no way to it
    for y in range(70, 75):
        set_block(w, 6, y, 0, OAK)
    for y in range(70, 74):
        set_block(w, -4, y, 0, OAK)  # an open tree on the other side
    h = await make_harness(w)
    cells = [BlockPos(6, 73, 0), BlockPos(6, 72, 0), BlockPos(-4, 70, 0)]

    async def sources(run, blocks, explored=False):
        return list(cells)

    tried: list[tuple[int, int, int]] = []
    real = K.reach_trunk

    async def reach(run, cell, blocks, tries=4):
        tried.append((cell.x, cell.y, cell.z))
        return await real(run, cell, blocks, tries=tries)

    monkeypatch.setattr(K, "_sources_near", sources)
    monkeypatch.setattr(K, "reach_trunk", reach)
    out = await run_skill(h, GATHER, {"item": OAK, "count": 1})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert tried[0] == (6, 73, 0) and (6, 72, 0) not in tried, tried  # the walled trunk once, then the other tree
    assert (-4, 70, 0) in tried


async def test_a_crafting_table_in_the_line_of_sight_is_never_broken(make_harness, run_skill):
    """Adversarial review 2026-10-07: clear_sightline broke any axe / shovel / hoe block between the eye
    and the log, and crafting tables are axe blocks (the run's own table beside its tree). Containers,
    tables and bee nests / hives (bees) are never cleared: another log of the trunk is taken instead."""
    assert C.never_cleared("minecraft:crafting_table") and C.never_cleared("minecraft:bee_nest") and C.never_cleared("minecraft:beehive")
    assert C.never_cleared("minecraft:trapped_chest") and not C.never_cleared(LEAVES) and not C.never_cleared(OAK)
    w = flat_world(seed=3)
    for y in range(70, 75):
        set_block(w, TRUNK[0], y, TRUNK[1], OAK)
    set_block(w, TRUNK[0] - 1, 70, TRUNK[1], "minecraft:crafting_table")  # in front of the base log, seen from spawn
    set_block(w, TRUNK[0], 70, TRUNK[1] - 1, "minecraft:crafting_table")
    set_block(w, TRUNK[0], 70, TRUNK[1] + 1, "minecraft:crafting_table")
    h = await make_harness(w)
    out = await run_skill(h, REACH, {"y": 73, "trunk": True}, budget=1200)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert REACHED[-1] != (6, 70, 0)
    for x, z in ((TRUNK[0] - 1, TRUNK[1]), (TRUNK[0], TRUNK[1] - 1), (TRUNK[0], TRUNK[1] + 1)):
        assert w.block_name(w.player.dim, x, 70, z).endswith("crafting_table"), (x, z)
