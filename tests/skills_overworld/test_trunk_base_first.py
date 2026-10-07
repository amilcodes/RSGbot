"""Micro-bench T1 2026-10-06 (trial 01): a log found high on a trunk was broken first; its drop
rested on the log below, out of reach of the quick collection (12 s round the trunk). The gather
breaks the trunk's lowest log down to the feet level first."""

from types import SimpleNamespace

from rsg.core.units import BlockPos, Vec3
from rsg.motor.primitives.blocks import CellState
from rsg.skills.overworld.kit import trunk_base

OAK = "minecraft:oak_log"


def _run(world: dict, feet_y: float = 64.0):
    probes = []

    async def probe(c):
        probes.append(c)
        bid = world.get((c.x, c.y, c.z))
        return SimpleNamespace(state=CellState.SOLID if bid else CellState.EMPTY, block_id=bid)

    async def feet():
        return None, Vec3(0.5, feet_y, 0.5)

    run = SimpleNamespace(feet=feet, m=SimpleNamespace(blocks=SimpleNamespace(probe=probe)), trace=lambda *_: None)
    return run, probes


async def test_the_lowest_log_down_to_the_feet_level_comes_first():
    world = {(3, y, 0): OAK for y in range(64, 69)}
    world[(3, 63, 0)] = "minecraft:dirt"
    run, probes = _run(world)
    low, bid = await trunk_base(run, BlockPos(3, 66, 0), OAK, [OAK])
    assert low == BlockPos(3, 64, 0) and bid == OAK
    assert len(probes) == 2  # 65, 64; never below the feet level


async def test_a_log_at_the_feet_level_is_taken_as_is_without_a_probe():
    run, probes = _run({(3, 64, 0): OAK})
    assert await trunk_base(run, BlockPos(3, 64, 0), OAK, [OAK]) == (BlockPos(3, 64, 0), OAK)
    assert probes == []


async def test_a_branch_log_over_air_stays_the_target():
    run, probes = _run({(3, 67, 0): OAK})
    assert await trunk_base(run, BlockPos(3, 67, 0), OAK, [OAK]) == (BlockPos(3, 67, 0), OAK)
    assert len(probes) == 1
