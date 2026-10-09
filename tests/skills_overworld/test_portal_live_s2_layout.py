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
DATA_055517 = Path(__file__).parent / "data" / "s2_portal_055517_blocks.json"
SUBST = {"minecraft:diorite": "minecraft:stone", "minecraft:andesite": "minecraft:stone", "minecraft:coal_ore": "minecraft:stone", "minecraft:iron_ore": "minecraft:stone", "minecraft:grass": "minecraft:air"}


def live_s2_world(seed: int = 1, data: Path = DATA, start: tuple[float, float, float, float, float] = (-78.0, 69.0, -8.9, -138.0, 21.0)) -> Any:
    from rsg.bodies.sim.scenarios import _place
    from rsg.bodies.sim.testkit import fill, give, set_block
    from rsg.bodies.sim.world import SimConfig, SimWorld
    from rsg.core.units import Dimension

    rec = json.loads(data.read_text())
    w = SimWorld(SimConfig(seed=seed, natural_spawning=False, passive_mobs=False))
    fill(w, -100, 55, -34, -56, 68, 16, "minecraft:stone")
    fill(w, -100, 69, -34, -56, 85, 16, "minecraft:air")
    (x0, y0, z0), (x1, y1, z1) = rec["min"], rec["max"]
    fill(w, x0, y0, z0, x1, y1, z1, "minecraft:air")
    for x, y, z, i in rec["blocks"]:
        set_block(w, x, y, z, SUBST.get(rec["ids"][i], rec["ids"][i]))
    fill(w, -80, 67, -16, -76, 68, -13, "minecraft:lava")
    w.day_time = 1000
    _place(w, Dimension.OVERWORLD, *start)  # default: where the model called build_portal in 054222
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


# --- live S2_portal 20261009-055517 (main 6b24f1a): build_portal FAILED portal.no_site twice ------------------------------
# The attempt's dump shows an earlier attempt's water left in the floor beside the trench site (x -76/-75, z -9..-7,
# Y 68: a one-deep pool). The site search's walk stepped into it; no step is confirmed from inside a pool (the probe
# reads water) and Builder walks never jumped, so every one of the 16 sites failed motor.blocked (86 s, then 69 s).


def _pixel(h: Any) -> None:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_portal_pixel_hazards import pixel_hazards

    pixel_hazards(h.body, raised=True)


def test_the_055517_dump_has_the_leftover_pool():
    rec = json.loads(DATA_055517.read_text())
    blocks = {(x, y, z): rec["ids"][i] for x, y, z, i in rec["blocks"]}
    assert {p for p, i in blocks.items() if i == "minecraft:water" and p[1] == 68} >= {(-76, 68, -9), (-76, 68, -8), (-76, 68, -7), (-75, 68, -7)}


@pytest.mark.parametrize("mode", ["search", "build"])
async def test_build_portal_from_inside_the_leftover_pool(make_harness, run_skill, mode):
    """Where the live model stood when the 16 sites failed: feet in the one-deep pool (-75.3, 68, -8.7). ``search``:
    the terrain search (the built site's fallback) climbs out first; ``build`` (the default): the site is built."""
    h = await make_harness(live_s2_world(data=DATA_055517, start=(-75.3, 68.0, -8.7, -101.0, 51.0)))
    _pixel(h)
    mc = MotorConfig(safety="minimal")
    out = await run_skill(h, PREPARE_POOL, motor_config=mc, portal_config={"site_mode": mode})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert ("climbed out of" if mode == "search" else "built the frame site at") in out.detail
    for sk in (CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.truth.lit_portals(h.world.player.dim)


async def test_find_lava_then_build_portal_from_the_attempts_start(make_harness, run_skill):
    """The model's position at the dump (after its first goto), find_lava first: one prepare_pool call places the frame
    (on main the walk to a site stepped into the pool and the search failed)."""
    from rsg.skills.portal import FIND_LAVA

    h = await make_harness(live_s2_world(data=DATA_055517, start=(-77.55, 69.0, -7.88, 141.0, -70.0)))
    _pixel(h)
    mc = MotorConfig(safety="minimal")
    for sk in (FIND_LAVA, PREPARE_POOL, CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.truth.lit_portals(h.world.player.dim)
