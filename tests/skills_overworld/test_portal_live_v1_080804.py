"""2026-10-09 [portal-pure], live S2_portal on a fresh site (scenario portal.lava_pool_cast v1, attempt
20261009-080804, main 6e597ea): goto to the lava worked, then build_portal failed ``portal.no_site`` twice, first
"stuck at -343.3,65.0,-310.4: the walk to 3 sites in a row did not move (motor.blocked)", then "19 frame sites tried,
none usable ((-349, 62, -317): motor.blocked; ...)". The mod generated the pool (x -351..-347, z -311..-308, lava Y
61-62) by carving a pit into the foot of a hill: a lake to its west, flat grass at Y 62 to its north, a bank one to two
blocks higher to its north-east and east, the hill's overhang above its east half. Every walk report of the attempt
that failed ``motor.blocked`` was a held sneak: ``Builder.goto`` sneaks and never jumps, so from the bank it could
neither step down to the frame sites at the pool's level (a sneak stops on the edge) nor up the one-block step on the
way there.

Now the walk to a site is an ordinary walk (steps the F3 probe confirms, up and down, jumps allowed) and
``Builder.goto`` only centres the feet on the stand; a goto to a lower stand walks upright. The chosen site's frame
plane, access, pillar head room and the row in front are cleared of leaves (the builder counts leaves passable) and of
blocks the site checks could not read, and stepping off the pillar onto higher ground in front is no longer read as
"still on the pillar".

The world: the attempt's dump (``data/s2_portal_v1_080804_blocks.json``: x -363..-347, z -325..-309, Y 55..71) over
plains at Y 62; east of the dump the hill as the attempt's oracle positions show it (a bank at Y 63, a walled ledge at
Y 64, the hill beyond: reconstructed, the dump does not reach it); the pit and pool as the scenario record's
terrain_edit says. The live pixel hazard reading, minimal safety."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from rsg.core.outcome import OutcomeStatus
from rsg.motor.context import MotorConfig
from rsg.skills.portal import PREPARE_POOL

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_portal_live_s2_layout import _pixel  # noqa: E402

pytestmark = pytest.mark.slow

DATA = Path(__file__).parent / "data" / "s2_portal_v1_080804_blocks.json"
SUBST = {"minecraft:diorite": "minecraft:stone", "minecraft:andesite": "minecraft:stone", "minecraft:granite": "minecraft:stone", "minecraft:grass": "minecraft:air", "minecraft:poppy": "minecraft:air", "minecraft:dandelion": "minecraft:air"}
FROM_THE_GRASS = (-350.5, 63.0, -313.9, 91.0, 72.0)  # the second build_portal: on the grass north-west of the pool
ON_THE_LEDGE = (-343.3, 65.0, -310.4, -93.0, 64.0)  # where the first build_portal ended "stuck"


def v1_world(start: tuple[float, float, float, float, float], seed: int = 1) -> Any:
    from rsg.bodies.sim.scenarios import _place
    from rsg.bodies.sim.testkit import fill, give, set_block
    from rsg.bodies.sim.world import SimConfig, SimWorld
    from rsg.core.units import Dimension

    rec = json.loads(DATA.read_text())
    w = SimWorld(SimConfig(seed=seed, natural_spawning=False, passive_mobs=False))
    fill(w, -385, 45, -345, -315, 58, -280, "minecraft:stone")
    fill(w, -385, 59, -345, -315, 61, -280, "minecraft:dirt")
    fill(w, -385, 62, -345, -315, 62, -280, "minecraft:grass_block")
    fill(w, -385, 63, -345, -315, 80, -280, "minecraft:air")
    fill(w, -370, 60, -313, -354, 62, -290, "minecraft:water")  # the lake west of the pool
    # the hill east and south-east of the pool (reconstructed from the oracle positions)
    fill(w, -342, 59, -330, -315, 66, -280, "minecraft:stone")
    fill(w, -349, 59, -306, -315, 66, -280, "minecraft:stone")
    fill(w, -346, 59, -316, -343, 62, -312, "minecraft:stone")
    fill(w, -346, 63, -315, -343, 66, -312, "minecraft:air")
    fill(w, -346, 63, -315, -343, 63, -312, "minecraft:stone")  # the bank: floor Y 63
    fill(w, -346, 59, -311, -343, 64, -307, "minecraft:stone")
    fill(w, -346, 65, -311, -343, 66, -310, "minecraft:air")  # the walled ledge: floor Y 64
    fill(w, -346, 67, -316, -340, 68, -309, "minecraft:oak_leaves")
    (x0, y0, z0), (x1, y1, z1) = rec["min"], rec["max"]
    fill(w, x0, y0, z0, x1, y1, z1, "minecraft:air")
    for x, y, z, i in rec["blocks"]:
        set_block(w, x, y, z, SUBST.get(rec["ids"][i], rec["ids"][i]))
    # the pit and the pool as the scenario record's terrain_edit built them (the dump ends at x -347)
    fill(w, -346, 60, -312, -346, 62, -307, "minecraft:stone")
    fill(w, -352, 60, -307, -346, 62, -307, "minecraft:stone")
    fill(w, -346, 63, -312, -346, 65, -307, "minecraft:air")
    fill(w, -352, 63, -307, -346, 65, -307, "minecraft:air")
    fill(w, -346, 66, -313, -346, 70, -307, "minecraft:dirt")
    fill(w, -351, 61, -311, -347, 62, -308, "minecraft:lava")
    w.day_time = 1000
    _place(w, Dimension.OVERWORLD, *start)
    give(w, ("minecraft:bucket", 1), ("minecraft:water_bucket", 1), ("minecraft:dirt", 32), ("minecraft:iron_pickaxe", 1), ("minecraft:flint_and_steel", 1), ("minecraft:cobblestone", 64))
    return w


def test_the_dump_shows_the_pit_the_bank_and_the_tree():
    rec = json.loads(DATA.read_text())
    blocks = {(x, y, z): rec["ids"][i] for x, y, z, i in rec["blocks"]}
    assert blocks[(-350, 62, -310)] == "minecraft:lava" and (-350, 63, -310) not in blocks  # the pool, open above
    assert blocks[(-348, 64, -313)] == "minecraft:stone" and (-351, 63, -313) not in blocks  # the bank beside the grass
    assert blocks[(-352, 63, -317)] == "minecraft:oak_log"  # the tree north of the pool


@pytest.mark.parametrize("start", [FROM_THE_GRASS, ON_THE_LEDGE], ids=["from_the_grass", "on_the_ledge"])
async def test_build_portal_reaches_a_frame_site_below_the_bank(make_harness, run_skill, start):
    h = await make_harness(v1_world(start))
    _pixel(h)
    out = await run_skill(h, PREPARE_POOL, motor_config=MotorConfig(safety="minimal"))
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "scaffolded" in out.detail
    p = h.world.player
    assert p.alive and not any(d[1] in ("lava", "fire", "burning") for d in p.damage_log)
