"""Gait regressions from the T1 micro-bench (live, 2026-10-06 22:47-22:52, unsampled terrain).

* Trial 07: walking to a tree, the player walked unsneaked into a cave opening on the straight
  line and fell 7 blocks (68 -> 61, 4 hearts). The hazard memory recorded the column under the
  player's CENTRE as floor every cycle, although the hitbox may stand on the rim while the centre
  is already over the hole (up to 0.3 blocks): the hole then read as confirmed floor and the next
  move went over it at walking speed.
* Trial 08: after one step into a lake shore, every walk in every direction failed at once with
  ``motor.water_ahead`` for the water column the player already stood in (60 s of refusals, then
  the IGT budget ran out).

Simulator with vanilla walking inertia and the pixel body's view-limited hazard reading.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gaitcourse import FLOOR_Y, GaitProbe  # noqa: E402
from test_hazard_coverage import view_limited  # noqa: E402

from rsg.bodies.sim.testkit import fill, flat_world  # noqa: E402


@pytest.mark.parametrize("hole", [(0, 0, 6, 6), (0, 1, 6, 7), (-1, 1, 7, 7)])
async def test_a_hole_on_the_path_is_never_walked_into(rig, hole):
    """A 1x1 / 2x2 / 3x2 hole, 7 deep, straight on the line: the walk stops before it (drop ahead)
    or sneaks along its rim; it never falls more than two blocks."""
    x0, x1, z0, z1 = hole
    w = flat_world(seed=11, half=30, walk_inertia=True)
    fill(w, x0, FLOOR_Y - 6, z0, x1, FLOOR_Y, z1, "minecraft:air")
    w.player.yaw = 0.0
    target = (0.5, 14.5)
    r = await rig(w)
    view_limited(r)
    probe = GaitProbe(w, target).install()
    res = await r.m.move.walk_to(target, 0.5)
    rep = probe.report()
    assert rep["falls_gt2"] == 0, (res, rep)
    assert w.player.y >= FLOOR_Y + 1 - 1e-6, (w.player.y, res, rep)
    if not res.ok:
        assert res.reason in ("motor.drop_ahead", "motor.blocked"), res  # stopped on the rim


def test_the_centre_column_is_floor_only_when_the_whole_hitbox_is_over_it():
    """The column under the centre proves floor only when the hitbox lies inside it; on a rim the
    support may come from the neighbour, and the centre may hang over a hole."""
    from types import SimpleNamespace as NS

    from rsg.core.stamp import Stamp
    from rsg.core.units import Facing, Vec3
    from rsg.motor.hazards import HazardMemory

    def snap(x, z):
        f3 = NS(facing=Facing(0.0, 0.0), targeted_block=None, targeted_block_id=None)
        return NS(position=Vec3(x, 64.0, z), f3=f3, facing=f3.facing, stamp=Stamp(wall=1.0, tick=100), hazards_known=True,
                  hazard_coverage=None, raw_hazard_coverage=None, hazard_items=lambda *k: [])

    mc = NS(risk=NS(max_voluntary_drop_blocks=2), facts=NS(eye_height_for=lambda sneak: 1.62, player_width=0.6), sneak_held=False, config=NS(hazard_memory_radius=6.0, hazard_memory_ticks=200))
    mem = HazardMemory()
    mem.observe(mc, snap(0.5, 0.5))  # whole hitbox in column (0, 0)
    assert mem.floor_ok((0, 0), 64, 2, 100.0, 200.0)
    mem.observe(mc, snap(0.5, 1.1))  # centre over (0, 1), hitbox still on (0, 0): (0, 1) unproven
    assert not mem.floor_ok((0, 1), 64, 2, 100.0, 200.0)
    mem.observe(mc, snap(0.5, 1.5))
    assert mem.floor_ok((0, 1), 64, 2, 100.0, 200.0)


async def test_walking_along_a_shore_does_not_refuse_every_move(rig):
    """The hitbox overlaps the water column beside the path (a shore): walking along the shore,
    and away from it, succeeds; the walk never enters the water."""
    from rsg.motor.hazards import memory

    w = flat_world(seed=12, half=30, walk_inertia=True)
    fill(w, -3, FLOOR_Y, -4, 12, FLOOR_Y, 0, "minecraft:water")  # a pond up to z = 0 (surface at the floor level)
    w.player.x, w.player.z = 0.5, 1.2  # dry ground at z 1, the hitbox reaching over the water (z 0.9)
    w.player.yaw = -90.0
    r = await rig(w)
    view_limited(r)
    mem = memory(r.mc)
    s = await r.mc.snap()
    now = float(s.stamp.tick) if s.stamp.tick is not None else float(s.stamp.wall) * 20.0
    for x in range(-3, 13):
        mem.water[(x, 0)] = (FLOOR_Y, now)  # the probe saw the pond surface along the shore
    probe = GaitProbe(w, (8.5, 1.2)).install()
    res = await r.m.move.walk_to((8.5, 1.2), 0.5)
    rep = probe.report()
    assert res.ok, (res, rep)
    res2 = await r.m.move.walk_to((8.5, 6.5), 0.5)
    rep = probe.report()
    assert res2.ok, (res2, rep)
    assert rep["water_entries"] == 0 and rep["falls_gt2"] == 0, rep
    assert w.player.y >= FLOOR_Y + 1 - 1e-6


async def test_the_walk_still_stops_before_entering_water(rig):
    """Water straight ahead, every column of it seen: the walk stops on the shore (water ahead)."""
    from rsg.motor.hazards import memory

    w = flat_world(seed=13, half=30, walk_inertia=True)
    fill(w, -6, FLOOR_Y, 6, 6, FLOOR_Y, 12, "minecraft:water")
    w.player.yaw = 0.0
    r = await rig(w)
    view_limited(r)
    mem = memory(r.mc)
    s = await r.mc.snap()
    now = float(s.stamp.tick) if s.stamp.tick is not None else float(s.stamp.wall) * 20.0
    for x in range(-6, 7):
        for z in range(6, 13):
            mem.water[(x, z)] = (FLOOR_Y, now)
    probe = GaitProbe(w, (0.5, 10.5)).install()
    res = await r.m.move.walk_to((0.5, 10.5), 0.5)
    rep = probe.report()
    assert not res.ok and res.reason == "motor.water_ahead", res
    assert rep["water_entries"] == 0, rep
