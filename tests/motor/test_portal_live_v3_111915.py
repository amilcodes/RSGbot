"""2026-10-09 live S2_portal v3 (attempt 20261009-111915, direct2@pure): three motor faults behind the attempt's damage
and the model's failed hand-built mould.

* Fire: lava set the oaks beside the pool burning; a build_portal site walk passed the burning trunk and the player
  burned for 8 HP (health 20 -> 12; "Player burns", frames 0054/0055). No walk checked for fire. A walk now stops
  before a fire cell its hitbox would enter (``motor.fire_ahead``, a hard stop at every safety level).
* Reach: ``mine_at target=crosshair`` held attack 600 ticks twice (``motor.break_timeout``) on grass whose nearest
  corner lay within block reach while the crosshair met its face beyond it (F3 names blocks up to 20 b out). A break
  keeps the current crosshair only when its ray meets the block within reach; otherwise it re-aims.
* Place: ``place`` on the up face of a block whose cell above already held the cobblestone placed a minute earlier
  failed ``motor.target_occluded`` naming that very cell; it is ``motor.place_cell_occupied`` now.
"""

from __future__ import annotations

import pytest

from rsg.bodies.sim.testkit import flat_world, give, set_block
from rsg.core.units import BlockPos, Vec3
from rsg.motor import MotorConfig
from rsg.motor.geometry import BlockFace, Face, facing_toward


@pytest.mark.parametrize("safety", ["minimal", "standard"])
async def test_walk_stops_before_fire(rig, safety: str) -> None:
    w = flat_world(111, floor_y=70)
    set_block(w, 0, 70, 3, "minecraft:fire")  # a fire block on the ground straight ahead (burning tree's foot)
    p = w.player
    p.yaw, p.pitch = 0.0, 30.0
    r = await rig(w, config=MotorConfig(safety=safety))
    hp = p.health
    res = await r.m.move.walk_to(Vec3(0.5, 70.0, 6.5), 0.5)
    assert not res.ok and res.reason == "motor.fire_ahead", (res.reason, res.detail)
    assert p.fire_ticks == 0 and p.health >= hp
    assert p.z < 3.0 - 0.3  # the hitbox never reached the fire cell


async def test_walk_past_fire_beside_the_path_goes_on(rig) -> None:
    w = flat_world(112, floor_y=70)
    set_block(w, 2, 70, 3, "minecraft:fire")  # 1.2 b beside the walking line
    p = w.player
    p.yaw, p.pitch = 0.0, 30.0
    r = await rig(w, config=MotorConfig(safety="minimal"))
    res = await r.m.move.walk_to(Vec3(0.5, 70.0, 6.5), 0.5)
    assert res.ok, (res.reason, res.detail)
    assert p.fire_ticks == 0


async def test_break_reaims_when_the_crosshair_meets_the_block_beyond_reach(rig) -> None:
    w = flat_world(113, floor_y=70)
    target = BlockPos(4, 69, 0)
    set_block(w, 4, 69, 0, "minecraft:dirt")
    p = w.player  # feet (0.5, 70, 0.5): the dirt's nearest point 3.9 b from the eye, its far top corner 4.8 b
    eye = Vec3(p.x, p.y + 1.62, p.z)
    f = facing_toward(eye, Vec3(4.92, 70.0, 0.92), 0.0)
    p.yaw, p.pitch = f.yaw, f.pitch
    r = await rig(w)
    res = await r.m.blocks.break_target(target, max_ticks=200)
    assert res.ok, (res.reason, res.detail)
    assert w.block_name(w.player.dim, 4, 69, 0) == "minecraft:air"


async def test_place_into_an_occupied_cell_says_occupied(rig) -> None:
    w = flat_world(114, floor_y=70)
    set_block(w, 0, 70, 2, "minecraft:cobblestone")  # the cell above the support already holds a block
    give(w, ("minecraft:cobblestone", 8))
    p = w.player
    p.yaw, p.pitch = 180.0, -30.0  # looking away
    r = await rig(w)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.place_cell_occupied", (res.reason, res.detail)


def test_fire_in_path_geometry() -> None:
    from rsg.motor.primitives.move import fire_in_path

    fire = [Vec3(0.5, 70.9, 3.5)]
    assert fire_in_path(Vec3(0.5, 70.0, 0.5), 0.0, 3.0, fire, half_width=0.3)  # straight at it
    assert not fire_in_path(Vec3(0.5, 70.0, 0.5), 0.0, 1.5, fire, half_width=0.3)  # not within the stopping distance
    assert not fire_in_path(Vec3(2.0, 70.0, 0.5), 0.0, 4.0, fire, half_width=0.3)  # 0.5 b beside the hitbox's path
    assert not fire_in_path(Vec3(0.5, 70.0, 3.2), 0.0, 2.0, fire, half_width=0.3)  # already in it: walking on leaves it
    assert not fire_in_path(Vec3(0.5, 73.0, 0.5), 0.0, 4.0, fire, half_width=0.3)  # three levels below the feet
