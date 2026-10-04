"""Feasibility of the set pieces: a scripted oracle plays each scenario through the Body API.

The oracle (``rsg.bodies.sim.oracle``) acts only through ``SimComposedBody`` primitives
(look, move, attack, use, drop, gui clicks, waits) and reads world truth to decide; it is a
test instrument that proves the simulator supports the play, not a policy. Each test checks
the scenario's own success predicate (ground truth) after the oracle finishes.

Seeds are the ones the oracle is known to clear; the success rates over wider seed ranges
are in docs/modules/body_sim.md.
"""

import math

import pytest

from rsg.bodies.sim import SimHarness, SimTruthView
from rsg.bodies.sim import oracle as O


async def _harness(name: str, seed: int, **params):
    h = await SimHarness.create(name, seed=seed, **params)
    return h, O.OracleDriver(h.body, h.world)


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_two_bucket_portal_cast(seed):
    h, o = await _harness("lava_pool_portal_site", seed, buckets=2)
    w = h.world
    p = w.player
    cx, cz, gy = math.floor(p.x), math.floor(p.z), math.floor(p.y + 0.01)
    sc = O.portal_scaffold(w, cx - 2, gy, cz - 4)  # test set-up: the dirt the cast clicks against
    assert await O.cast_portal_two_buckets(o, w.scenario_meta["pool"], sc)
    assert h.success()
    assert not SimTruthView(w).deaths


@pytest.mark.parametrize("seed", [1, 3])
async def test_booth_barter(seed):
    h, o = await _harness("booth_barter_site", seed)
    out = await O.booth_barter(o, h.world.scenario_meta["piglin_group"])
    m = h.metrics()
    assert h.success(), m
    assert m["piglins_angered"] == 0 and out["pearls"] >= 12


@pytest.mark.parametrize("seed", [1, 4])
async def test_perched_dragon_one_cycle(seed):
    h, o = await _harness("perched_dragon", seed)
    assert await O.fight_perched_dragon(o)
    assert h.success()
    assert h.world.player.credits_seen


@pytest.mark.parametrize("seed", [1, 2])
async def test_end_arrival_gap_bridge(seed):
    h, o = await _harness("end_arrival_gap", seed)
    assert await O.bridge_west_to_island(o)
    assert h.success()


@pytest.mark.parametrize("seed", [1, 3])  # shallow and deep burial
async def test_end_arrival_buried_staircase(seed):
    h, o = await _harness("end_arrival_buried", seed)
    assert await O.staircase_up_west(o)
    assert h.success()


@pytest.mark.parametrize("seed", [1, 2])
async def test_death_item_recovery(seed):
    h, o = await _harness("death_in_nether_items", seed)
    assert await O.recover_death_items(o, h.world.scenario_meta)
    assert h.success()


@pytest.mark.parametrize("seed", [1, 2])
async def test_rebank_after_destroyed_chest(seed):
    h, o = await _harness("destroyed_chest", seed)
    assert await O.rebank_irreplaceables(o, h.world.scenario_meta)
    assert h.success()
    t = SimTruthView(h.world)
    bed = h.world.scenario_meta["bed"]
    assert t.sealed_chest_near(h.world.player.dim, (bed[0] + 0.5, float(bed[1]), bed[2] + 0.5), 8.0)


@pytest.mark.parametrize("seed", [1, 7])
async def test_triangulate_and_dig_into_stronghold(seed):
    h, o = await _harness("stronghold_dig_site", seed)
    assert await O.triangulate_and_dig(o)
    assert h.success()
    assert len(h.world.events("eye_thrown")) >= 3  # two bearings and a confirmation throw
