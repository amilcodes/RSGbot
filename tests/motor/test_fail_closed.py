"""Primitives never fabricate success: blind perception fails closed, flaky perception is retried,
and every success carries observational evidence."""

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos, Facing
from rsg.motor import BlockFace, Face

PICK = "minecraft:stone_pickaxe"


async def test_hidden_f3_fails_every_f3_primitive_closed(rig):
    w = flat_world(seed=1)
    give(w, ("minecraft:cobblestone", 8), (PICK, 1))
    set_block(w, 0, 70, 2, "minecraft:stone")
    w.client.f3 = False
    r = await rig(w)
    start = (w.player.x, w.player.y, w.player.z, w.player.yaw, w.player.pitch)
    results = [
        await r.m.aim.look_to(Facing(45, 10)),
        await r.m.blocks.break_target(BlockPos(0, 70, 2)),
        await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 3), Face.UP), "minecraft:cobblestone"),
        await r.m.move.walk_to((5.5, 5.5)),
        await r.m.move.staircase_down(60),
        await r.m.move.pillar_up(2, "minecraft:cobblestone"),
        await r.m.move.tunnel("south", 2),
    ]
    for res in results:
        assert not res.ok and res.reason == "motor.f3_unreadable", res
        assert res.to_outcome(r.ctx.call).status is OutcomeStatus.FAILED
    assert (w.player.x, w.player.y, w.player.z, w.player.yaw, w.player.pitch) == start  # nothing moved blind
    assert w.block_name(w.player.dim, 0, 70, 2) == "minecraft:stone"


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_flaky_perception_is_retried_not_trusted(rig, seed):
    w = flat_world(seed=seed, perception_dropout={"f3": 0.3, "hud": 0.3})
    give(w, ("minecraft:cobblestone", 8), (PICK, 1))
    set_block(w, 0, 70, 2, "minecraft:stone")
    r = await rig(w)
    results = [
        await r.m.aim.look_to(Facing(30, 20)),
        await r.m.blocks.break_target(BlockPos(0, 70, 2), tool=PICK),
        await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:cobblestone"),
        await r.m.move.walk_to((3.5, -2.5)),
        await r.m.items.select("minecraft:cobblestone"),
    ]
    ok = 0
    for res in results:
        if res.ok:
            ok += 1
            assert res.verified, res  # any success is backed by evidence
            assert res.to_outcome(r.ctx.call).status is OutcomeStatus.SUCCEEDED
        else:
            assert res.to_outcome(r.ctx.call).status in (OutcomeStatus.FAILED, OutcomeStatus.PARTIAL)
    assert ok >= 4  # retries ride over a 30% dropout


async def test_dead_player_stops_movement(rig):
    w = flat_world(seed=4)
    fill(w, -3, 69, 2, 3, 69, 2, "minecraft:lava")
    r = await rig(w)
    w.player.health = 0.0
    w.player.alive = False
    res = await r.m.move.walk_to((0.5, 8.5))
    assert not res.ok
