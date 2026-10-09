"""2026-10-09 [portal-pure]: the SimBody's F3 "Targeted Fluid" ray meets a fluid at its surface (1.16 FluidState
shape: a source 8/9 high), not as a full cube. A ray aimed at a far pool cell's surface from the same level grazes the
near cell above its 8/9 surface; the full-cube ray stopped on the near cell, so no far cell of a pool could ever be read
on F3 (the client reads it)."""

from __future__ import annotations

import math

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world


def _aim(p, target: tuple[float, float, float]) -> None:
    ex, ey, ez = p.eye()
    dx, dy, dz = target[0] - ex, target[1] - ey, target[2] - ez
    p.yaw = math.degrees(math.atan2(-dx, dz))
    p.pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))


async def test_a_far_pool_cell_is_read_over_the_near_one():
    w = flat_world(seed=51, floor_y=70)
    fill(w, 0, 69, 3, 0, 69, 8, "minecraft:lava")  # a 1x6 strip of sources at floor level, south of the player
    h = await SimHarness.create(w)
    _aim(w.player, (0.5, 69.85, 7.5))  # the surface of the cell 7 blocks out
    f3 = (await h.body.capture()).f3.value
    assert f3.targeted_fluid is not None and (f3.targeted_fluid.x, f3.targeted_fluid.y, f3.targeted_fluid.z) == (0, 69, 7)
    assert "lava" in f3.targeted_fluid_id


async def test_a_ray_into_the_near_cell_still_reads_it():
    w = flat_world(seed=52, floor_y=70)
    fill(w, 0, 69, 3, 0, 69, 8, "minecraft:lava")
    h = await SimHarness.create(w)
    _aim(w.player, (0.5, 69.85, 3.5))  # the near cell's own surface
    f3 = (await h.body.capture()).f3.value
    assert (f3.targeted_fluid.x, f3.targeted_fluid.y, f3.targeted_fluid.z) == (0, 69, 3)
