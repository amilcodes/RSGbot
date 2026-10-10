"""2026-10-09 [portal-pure], live S2_portal 20261009-064548 and 065746 (main ee9cbb1 + 6b24f1a, 600 s IGT): both
STALLED after build_portal failed ``portal.no_site`` two and three times ("16 frame sites tried, none usable": a floor
cell "is not solid", a plane cell "is blocked", walks ``motor.blocked``). The S2 scenario reuses one pool and its
residue clean-up removes only portal, fire and obsidian, so by these attempts the site held the scaffold of the eight
before it: a cobblestone wall (x -76..-73, Y 69..70, z -6), a dirt pillar (-79, 68..70, -7), cobblestone in the floor
where water met lava, and trench holes dug into the stone floor (x -75..-73, Y 68, z -7). Every frame site within the
search rings had one hole or one block in the way.

prepare_pool now keeps the strict pass and, when no site is usable as found, repairs the sites whose cells read so far
need the fewest fixes (``PortalConfig.site_max_repairs``): blocks a pickaxe breaks are dug out of the frame plane and its
access, the trench's own blocks are dug so the floor behind them can be read, floor holes are filled with a scaffold
block, and the site is validated again (lava, water and obsidian are never repaired). The outcome names the repairs.
The world here is the attempt's dump (``data/s2_portal_064548_blocks.json``) over flat stone, the pool completed to its
recorded bounds, the player where the model called build_portal, the live pixel hazard reading, minimal safety."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.motor.context import MotorConfig
from rsg.motor.geometry import Heading
from rsg.skills.portal import CAST, LIGHT, PREPARE_POOL
from rsg.skills.portal.frame import FramePlan, FrameSite
from rsg.skills.survival.geometry import CellMap

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_portal_live_s2_layout import _pixel, live_s2_world  # noqa: E402

DATA_064548 = Path(__file__).parent / "data" / "s2_portal_064548_blocks.json"
START_064548 = (-77.58, 69.0, -8.19, 149.0, 20.0)  # where the model called build_portal (after goto stopped lava_ahead)


def _plan() -> FramePlan:
    # the frame behind the pool's south side: plane along +x at z -7, front (the pool) to the north, trench at Y 68
    return FramePlan(FrameSite(BlockPos(-78, 68, -7), Heading.EAST, Heading.NORTH), reservoir=False)


def _builder(cells: dict[BlockPos, str | None], lava: set[BlockPos] = frozenset()) -> Any:
    cm = CellMap()
    for c, bid in cells.items():
        cm.set(c, bid is not None and "water" not in bid and "lava" not in bid, bid)
    return SimpleNamespace(cells=cm, lava=set(lava), solid=cm.solid)


def test_the_dump_holds_the_earlier_attempts_scaffold():
    rec = json.loads(DATA_064548.read_text())
    blocks = {(x, y, z): rec["ids"][i] for x, y, z, i in rec["blocks"]}
    assert all(blocks.get((x, y, -6)) == "minecraft:cobblestone" for x in range(-76, -72) for y in (69, 70))  # the wall
    assert all(blocks.get((-79, y, -7)) == "minecraft:dirt" for y in (68, 69, 70))  # the pillar
    assert all((x, 68, -7) not in blocks for x in (-75, -74, -73))  # trench holes in the stone floor


def test_site_repairs_counts_holes_and_blocks_and_refuses_fluids_and_obsidian():
    from rsg.skills.portal.skills import site_repairs

    plan = _plan()
    hole = plan.must_be_solid()[0]
    block = plan.must_be_clear()[0]
    fill, dig, bad = site_repairs(_builder({hole: None, block: "minecraft:cobblestone"}), plan)
    assert (fill, dig, bad) == ([hole], [block], None)
    # a block in the trench is dug anyway (not a repair); obsidian there is not diggable with the kit
    t = plan.trench()[0]
    assert site_repairs(_builder({t: "minecraft:stone"}), plan) == ([], [], None)
    assert "obsidian" in (site_repairs(_builder({t: "minecraft:obsidian"}), plan)[2] or "")
    assert "water" in (site_repairs(_builder({hole: "minecraft:water"}), plan)[2] or "")
    assert "lava" in (site_repairs(_builder({block: None}, lava={block}), plan)[2] or "")


def test_a_floor_cell_under_a_block_beside_no_trench_cell_is_sealed():
    from rsg.skills.portal.skills import sealed

    plan = _plan()
    behind_corner = plan.at(0, 0, 1)  # behind the left corner: no trench cell beside it
    behind_trench = plan.at(1, 0, 1)  # behind B1: the trench cell beside it shows it once dug
    b = _builder({behind_corner.offset(0, 1, 0): "minecraft:cobblestone", behind_trench.offset(0, 1, 0): "minecraft:cobblestone"})
    assert sealed(b, plan, behind_corner)
    assert not sealed(b, plan, behind_trench)
    assert not sealed(_builder({}), plan, behind_corner)  # nothing known on top


@pytest.mark.slow
@pytest.mark.parametrize("mode", ["search", "build"])
async def test_build_portal_repairs_a_site_when_none_is_usable_as_found(make_harness, run_skill, mode):
    """``search``: the terrain search's repair pass (now the built site's fallback); ``build`` (the default since
    2026-10-09 [portal-live]): the site is built where the player stands."""
    h = await make_harness(live_s2_world(data=DATA_064548, start=START_064548))
    _pixel(h)
    mc = MotorConfig(safety="minimal")
    out = await run_skill(h, PREPARE_POOL, motor_config=mc, portal_config={"site_mode": mode})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert ("repaired the one at" if mode == "search" else "built the frame site at") in out.detail
    for sk in (CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.truth.lit_portals(h.world.player.dim)
    p = h.world.player
    assert p.alive and not any(d[1] in ("lava", "fire", "burning") for d in p.damage_log)


# --- live S2_portal 20261009-065746: after build_portal's no_site the model ran find_lava from the riverbank -------------
# The site search had walked it down the bank (Y 64, out of sight of the pool in its hollow); prepare_pool never
# recorded the pool it had read (it records it with the frame), so find_lava from there saw no lava and sent the
# model "walk_bearing 40+ blocks to new ground": it left the pool. prepare_pool now records the pool as soon as it is
# read, before any site is tried.


@pytest.mark.slow
async def test_a_build_portal_without_a_site_leaves_the_pool_recorded(make_harness, run_skill, monkeypatch):
    from rsg.core.ledger import CoordKind
    from rsg.core.units import Dimension
    from rsg.skills.portal import skills as portal_skills

    h = await make_harness(live_s2_world(data=DATA_064548, start=START_064548))
    _pixel(h)
    monkeypatch.setattr(portal_skills, "candidate_sites", lambda *a, **k: [])  # no site at all: portal.no_site
    out = await run_skill(h, PREPARE_POOL, motor_config=MotorConfig(safety="minimal"))
    assert out.status is not OutcomeStatus.SUCCEEDED and out.reason == "portal.no_site", (out.reason, out.detail)
    recs = list(h.coords.snapshot().query(CoordKind.LAVA_POOL, Dimension.OVERWORLD, include_proposed=True))
    assert recs and len(recs[-1].attrs["cells"]) >= 10
