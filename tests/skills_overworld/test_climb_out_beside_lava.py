"""2026-10-09 [portal-live v2], live S2_portal v2 105710 rebuilt in the sim (live/checks/portal_live/tools/layout_v2.py):
``Builder.climb_out`` (prepare_pool's approach calls it whenever the feet stand below a site's stand) jumped onto the
side best aligned with the stand unless that side was KNOWN open. On a pool's rim with the stand across the pool, the
side toward it is the air over the lava, never read: the jump went over the open edge and the player burned to death
in the pool (hp 0, feet 719.7 61.1 53.0). The step block is now read first and only a block read as one is jumped
onto."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from rsg.bodies.sim.testkit import fill, flat_world
from rsg.core.units import BlockPos, Vec3
from rsg.motor.context import MotorConfig
from rsg.skills.overworld.base import FieldRun, FieldSkill, field_spec
from rsg.skills.survival.builder import Builder


class _P(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


STAND = BlockPos(-8, 64, 0)  # a frame site's stand one level up, across the pool (west)


async def _climb(run: FieldRun, p: _P) -> Any:
    _, feet = await run.feet()
    here = BlockPos(int(feet.x // 1), int(feet.y // 1), int(feet.z // 1))
    await Builder(run).climb_out(here, STAND)
    return run.succeeded("climb_out returned")


CLIMB = FieldSkill(field_spec("test.climb_out", "climb_out from a pool's rim", _P, 400, 400), _climb)


def rim_world(seed: int) -> Any:
    """Flat floor (top Y 62, feet 63); a 3x3 lava pool flush with it (x -3..-1, Y 61..62) right west of the player,
    who stands on the rim (x 0.5) looking west: the cell west of the feet is the air over the pool."""
    w = flat_world(seed, floor_y=63)
    fill(w, -3, 61, -1, -1, 62, 1, "minecraft:lava")
    p = w.player
    p.x, p.y, p.z, p.yaw, p.pitch = 0.5, 63.0, 0.5, 90.0, 20.0
    return w


async def test_climb_out_never_jumps_over_the_pools_open_edge(make_harness, run_skill):
    h = await make_harness(rim_world(7))
    out = await run_skill(h, CLIMB, motor_config=MotorConfig(safety="minimal"))
    p = h.world.player
    assert p.alive and not any(d[1] in ("lava", "fire", "burning") for d in p.damage_log), (out.reason, out.detail, p.damage_log)
    assert p.x > -0.05 and p.y >= 63.0, (p.x, p.y, p.z)
