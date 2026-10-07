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


async def test_an_unread_facing_line_is_read_again_after_a_pitch_nudge(rig):
    """Live T1 2026-10-06 trial 06: the F3 facing line over a white birch trunk went unread for four
    minutes and every skill failed motor.f3_unreadable. The overlay is up (position read), so the
    motor tilts the camera (pitch only) and reads again; the walk then goes on."""
    from rsg.core.observation import ObsChannel

    w = flat_world(seed=5)
    w.player.pitch = 0.0
    r = await rig(w)
    body = r.mc.body
    original = body.capture

    async def capture():
        obs = await original()
        rd = obs.get(ObsChannel.F3)
        if rd.known and abs(w.player.pitch) < 5.0:  # the bright background behind the facing line
            obs.readings[ObsChannel.F3] = rd.model_copy(update={"value": rd.value.model_copy(update={"facing": None})})
        return obs

    body.capture = capture
    res = await r.m.move.walk_to((0.5, 6.5), 0.5)
    assert res.ok, res
    assert r.mc.f3_nudges >= 1


async def test_a_hidden_overlay_is_not_nudged(rig):
    """With the overlay closed nothing is read at all: no camera tilt (nothing moves blind)."""
    w = flat_world(seed=6)
    w.client.f3 = False
    r = await rig(w)
    pitch = w.player.pitch
    res = await r.m.move.walk_to((0.5, 6.5), 0.5)
    assert not res.ok and res.reason == "motor.f3_unreadable"
    assert r.mc.f3_nudges == 0 and w.player.pitch == pitch
