"""2026-10-09 [portal-live], live S2_portal v5 (attempt 20261009-114939, main 9812f6b, the pure arm): the player died
32.7 s into the attempt. The mod generated the pool as a raised stone tank at the north end of a valley (stone
x 992..998, Y 63..65, z 1670..1675; lava x 993..997, z 1671..1674 at Y 64 and 65): its rim stands two blocks proud of
the valley floor (grass at Y 63, feet 64) and the lava's surface (65.9) above the eye (65.6), so nothing of the pool is
visible from the valley. find_lava failed "no lava in 36 views"; the model walked to the rim (block light 10, lava
sounds) and mined the rim's stone at eye level (996, 65, 1675) "to open a window"; lava flowed out of the opening onto
the feet within 2.5 s; the model called build_portal, whose prepare_pool looked around for 33 ticks standing in it
(health 20 -> 16); Direct re-issued the preempted build_portal into the lava (16 -> 7); the water pour the model then
asked for stopped after its first primitive (``direct.damaged``, 7 -> 3), and the player died.

Fixed at the root: a break that lets lava out toward the player seals the opening again (``motor.break_target``,
``lava_into_opening``); portal steps never start beside lava above the floor (``clear_of_loose_lava``); find_lava and
prepare_pool look from above when nothing is in view (``look_from_above``: a 1-2 block pillar); a raised pool's lava is
scooped from a step (``ops.raised_scoop``); the frame site is built where the player stands
(``PortalConfig.site_mode`` "build"). The world: the attempt's dump (``data/s2_portal_v5_114939_blocks.json``, x
992..1008, Y 56..72, z 1672..1688), its border columns continued outside it, the tank as the scenario record's
terrain_edit built it. The live pixel hazard reading (raised plane), minimal safety."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.motor.context import MotorConfig
from rsg.skills.portal import CAST, FIND_LAVA, LIGHT, PREPARE_POOL

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_portal_live_s2_layout import _pixel  # noqa: E402

pytestmark = pytest.mark.slow

DATA = Path(__file__).parent / "data" / "s2_portal_v5_114939_blocks.json"
SUBST = {
    "minecraft:diorite": "minecraft:stone", "minecraft:andesite": "minecraft:stone", "minecraft:granite": "minecraft:stone", "minecraft:grass": "minecraft:air",
    "minecraft:fern": "minecraft:air", "minecraft:large_fern": "minecraft:air", "minecraft:dead_bush": "minecraft:air", "minecraft:coal_ore": "minecraft:stone",
    "minecraft:iron_ore": "minecraft:stone", "minecraft:podzol": "minecraft:dirt", "minecraft:mossy_cobblestone": "minecraft:cobblestone", "minecraft:coarse_dirt": "minecraft:dirt",
}
AT_THE_RIM = (996.01, 64.0, 1676.3, 180.0, 0.0)  # where the live model mined the rim (oracle t 74.8 s)
RIM_STONE = (996, 65, 1675)  # the block it mined: lava (996, 65, 1674) behind it
POOL = [(x, y, z) for x in range(993, 998) for y in (64, 65) for z in range(1671, 1675)]


def v5_world(start: tuple[float, float, float, float, float] = AT_THE_RIM, seed: int = 1) -> Any:
    from rsg.bodies.sim.scenarios import _place
    from rsg.bodies.sim.testkit import fill, give, set_block
    from rsg.bodies.sim.world import SimConfig, SimWorld

    rec = json.loads(DATA.read_text())
    w = SimWorld(SimConfig(seed=seed, natural_spawning=False, passive_mobs=False))
    blocks = {(x, y, z): SUBST.get(rec["ids"][i], rec["ids"][i]) for x, y, z, i in rec["blocks"]}
    (x0, y0, z0), (x1, y1, z1) = rec["min"], rec["max"]
    pad = 20
    fill(w, x0 - pad, y0 - 9, z0 - pad, x1 + pad, y0 - 1, z1 + pad, "minecraft:stone")
    fill(w, x0 - pad, y0, z0 - pad, x1 + pad, y1 + 8, z1 + pad, "minecraft:air")
    for x in range(x0 - pad, x1 + pad + 1):  # outside the dump: its border columns continued (the hills, the valley)
        for z in range(z0 - pad, z1 + pad + 1):
            sx, sz = min(max(x, x0), x1), min(max(z, z0), z1)
            for y in range(y0, y1 + 1):
                bid = blocks.get((sx, y, sz))
                if bid is not None and bid not in ("minecraft:lava",) and "leaves" not in bid and "log" not in bid:
                    set_block(w, x, y, z, bid)
    fill(w, x0, y0, z0, x1, y1, z1, "minecraft:air")
    for (x, y, z), bid in blocks.items():
        set_block(w, x, y, z, bid)
    fill(w, 992, 63, 1670, 998, 65, 1675, "minecraft:stone")  # the mod's tank (scenario record terrain_edit)
    fill(w, 992, 66, 1670, 998, 68, 1675, "minecraft:air")
    fill(w, 993, 64, 1671, 997, 65, 1674, "minecraft:lava")
    w.day_time = 1000
    _place(w, Dimension.OVERWORLD, *start)
    give(w, ("minecraft:bucket", 1), ("minecraft:water_bucket", 1), ("minecraft:dirt", 32), ("minecraft:iron_pickaxe", 1), ("minecraft:flint_and_steel", 1), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 16))
    return w


def burns(p: Any) -> list[Any]:
    return [d for d in p.damage_log if d[1] in ("lava", "fire", "on_fire", "burning")]


def test_the_tank_stands_proud_of_the_valley():
    rec = json.loads(DATA.read_text())
    blocks = {(x, y, z): rec["ids"][i] for x, y, z, i in rec["blocks"]}
    assert blocks[(996, 65, 1674)] == "minecraft:lava" and blocks[(996, 65, 1675)] == "minecraft:stone"  # lava behind the rim
    assert blocks[(996, 63, 1676)] == "minecraft:grass_block" and (996, 64, 1676) not in blocks  # the valley floor below it


async def test_mining_the_rim_seals_the_lava_back_in(make_harness, run_skill):
    """The live decision #5: mine_target on the rim's stone at eye level. Main broke it and walked away from the
    result (OK); 55 ticks later the lava stood in the feet. Now the opening is sealed again and the outcome says so."""
    from rsg.motor.skills import MOTOR_SKILLS

    h = await make_harness(v5_world())
    _pixel(h)
    brk = next(m for m in MOTOR_SKILLS if m.spec.name == "motor.break_block")
    out = await run_skill(h, brk, {"x": RIM_STONE[0], "y": RIM_STONE[1], "z": RIM_STONE[2]}, budget=400, motor_config=MotorConfig(safety="minimal"))
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "sealed again with cobblestone" in out.detail, out.detail
    w = h.world
    assert w.block_name(Dimension.OVERWORLD, *RIM_STONE) == "minecraft:cobblestone"
    w.run(200)  # the live lava reached the feet 55 ticks after the break
    p = w.player
    assert p.alive and p.health == 20.0 and not burns(p), p.damage_log


async def test_find_lava_sees_the_raised_pool_from_above(make_harness, run_skill):
    """From the rim (block light 10-13, lava sounds), no lava is in any view: main failed portal.no_lava; now a pillar
    up for a view finds the pool."""
    h = await make_harness(v5_world())
    _pixel(h)
    out = await run_skill(h, FIND_LAVA, motor_config=MotorConfig(safety="minimal"))
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "pillared up" in out.detail


async def test_build_portal_at_the_raised_pool_after_the_rim_was_mined(make_harness, run_skill):
    """The live order: the rim mined (sealed now), then build_portal (prepare_pool, cast), light: the portal lit, no
    lava or fire damage on the way."""
    from rsg.motor.skills import MOTOR_SKILLS

    h = await make_harness(v5_world())
    _pixel(h)
    mc = MotorConfig(safety="minimal")
    brk = next(m for m in MOTOR_SKILLS if m.spec.name == "motor.break_block")
    await run_skill(h, brk, {"x": RIM_STONE[0], "y": RIM_STONE[1], "z": RIM_STONE[2]}, budget=400, motor_config=mc)
    for sk in (PREPARE_POOL, CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    p = h.world.player
    assert p.alive and not burns(p), p.damage_log
    assert h.world.portals
