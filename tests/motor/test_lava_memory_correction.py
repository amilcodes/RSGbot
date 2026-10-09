"""2026-10-09 [portal-pure] (DEBT P1-7: "motor lava memory never corrected by a later verified reading"): lava the
motor remembered from a view-limited reading is forgotten once a verified reading shows its cell holds something
else (an F3 targeted block there: a cast frame cell, a filled pit). Live-like portal sim: the scooped reservoir and
the cast cells kept refusing every walk to a scoop stand as ``motor.lava_ahead`` (a hard stop) for the memory's TTL.
Lava still there stays remembered."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_hazard_coverage import view_limited  # noqa: E402

from rsg.bodies.sim.testkit import flat_world, set_block  # noqa: E402
from rsg.core.units import Vec3  # noqa: E402
from rsg.motor.geometry import facing_toward  # noqa: E402
from rsg.motor.hazards import memory  # noqa: E402

LAVA = (0, 69, 3)  # one block down, three blocks south of the feet (0.5, 70, 0.5)


async def _look(r, point: Vec3):
    s0 = await r.mc.snap()
    goal = facing_toward(r.mc.eye(s0.position), point, s0.facing.yaw)
    res = await r.m.aim.look_to(goal, tol_deg=0.5, stepping=None)
    assert res.ok, res
    s = await r.mc.snap()
    memory(r.mc).observe(r.mc, s)
    return s


async def test_lava_is_forgotten_when_f3_reads_a_block_in_its_cell(rig):
    w = flat_world(seed=31, floor_y=70)
    set_block(w, *LAVA, "minecraft:lava")
    r = await rig(w)
    view_limited(r)
    await _look(r, Vec3(LAVA[0] + 0.5, LAVA[1] + 0.85, LAVA[2] + 0.5))
    assert LAVA in memory(r.mc).lava
    set_block(w, *LAVA, "minecraft:obsidian")  # the cell was cast
    s = await _look(r, Vec3(LAVA[0] + 0.5, LAVA[1] + 0.95, LAVA[2] + 0.5))
    assert s.f3.targeted_block is not None and (s.f3.targeted_block.x, s.f3.targeted_block.y, s.f3.targeted_block.z) == LAVA
    assert LAVA not in memory(r.mc).lava


async def test_lava_still_there_stays_remembered(rig):
    w = flat_world(seed=32, floor_y=70)
    set_block(w, *LAVA, "minecraft:lava")
    r = await rig(w)
    view_limited(r)
    for _ in range(2):
        await _look(r, Vec3(LAVA[0] + 0.5, LAVA[1] + 0.85, LAVA[2] + 0.5))
    assert LAVA in memory(r.mc).lava
