"""2026-10-09 [portal-pure], live S2_portal 20261009-054222 (main 8471f0b): build_portal failed ``motor.target_occluded``
"(-75, 68, -8) hides (-75, 68, -7)" twice. The block layout the attempt dumped around the start
(``data/s2_portal_054222_blocks.json``) shows why: the trench cell (-75, 68, -7) of the frame site was already a hole
in the floor, and prepare_pool aimed a break into the air from the stand on (-75, 68, -8), whose own block the F3 line
then named. prepare_pool now reads a cell before digging it (an empty one is left as it is) and tries the next stands
when a nearer block hides it. The world here is that dump over a flat stone area, the pool completed to its recorded
bounds (x -80..-76, z -16..-13, lava at Y 68 and 67), the player where the model stood when it called build_portal,
the live pixel hazard reading, minimal safety."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rsg.core.outcome import OutcomeStatus
from rsg.motor.context import MotorConfig
from rsg.skills.portal import CAST, LIGHT, PREPARE_POOL

pytestmark = pytest.mark.slow

DATA = Path(__file__).parent / "data" / "s2_portal_054222_blocks.json"
SUBST = {"minecraft:diorite": "minecraft:stone", "minecraft:grass": "minecraft:air"}


def live_s2_world(seed: int = 1) -> Any:
    from rsg.bodies.sim.scenarios import _place
    from rsg.bodies.sim.testkit import fill, give, set_block
    from rsg.bodies.sim.world import SimConfig, SimWorld
    from rsg.core.units import Dimension

    rec = json.loads(DATA.read_text())
    w = SimWorld(SimConfig(seed=seed, natural_spawning=False, passive_mobs=False))
    fill(w, -100, 55, -34, -56, 68, 16, "minecraft:stone")
    fill(w, -100, 69, -34, -56, 85, 16, "minecraft:air")
    (x0, y0, z0), (x1, y1, z1) = rec["min"], rec["max"]
    fill(w, x0, y0, z0, x1, y1, z1, "minecraft:air")
    for x, y, z, i in rec["blocks"]:
        set_block(w, x, y, z, SUBST.get(rec["ids"][i], rec["ids"][i]))
    fill(w, -80, 67, -16, -76, 68, -13, "minecraft:lava")
    w.day_time = 1000
    _place(w, Dimension.OVERWORLD, -78.0, 69.0, -8.9, -138.0, 21.0)  # where the model called build_portal
    give(w, ("minecraft:bucket", 1), ("minecraft:water_bucket", 1), ("minecraft:dirt", 32), ("minecraft:iron_pickaxe", 1), ("minecraft:flint_and_steel", 1), ("minecraft:cobblestone", 64))
    return w


def test_the_dump_has_the_hole_the_frame_trench_met():
    rec = json.loads(DATA.read_text())
    blocks = {(x, y, z): rec["ids"][i] for x, y, z, i in rec["blocks"]}
    assert (-75, 68, -7) not in blocks and blocks[(-75, 67, -7)] == "minecraft:dirt"  # air over dirt: a hole
    assert blocks[(-75, 68, -8)] == "minecraft:stone"  # the stand's block the break read as the occluder


async def test_build_portal_from_where_the_model_stood(make_harness, run_skill):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_portal_pixel_hazards import pixel_hazards

    h = await make_harness(live_s2_world())
    pixel_hazards(h.body, raised=True)
    mc = MotorConfig(safety="minimal")
    for sk in (PREPARE_POOL, CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.truth.lit_portals(h.world.player.dim)
    p = h.world.player
    assert p.alive and not any(d[1] in ("lava", "fire", "burning") for d in p.damage_log)
