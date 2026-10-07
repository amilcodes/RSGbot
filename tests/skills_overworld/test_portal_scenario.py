"""The M13 scenario test on SimBody: ``lava_pool_portal_site``, the portal cast at least 99% after retries.

The set piece is run as the supervisor would on the portal route (``portal.surface_lava``):
``portal.find_lava`` -> ``portal.prepare_pool`` -> ``portal.cast`` -> ``portal.light``, each
re-issued at most once (ATTEMPTS). Every seed must pass on ground truth (a lit portal near the
pool, the player alive), and the invariants of the cast hold on every seed:

* every lava pour was preceded by a water check of its own target that read water in or beside
  it, never only underneath (``gate.portal.water_before_lava``, checked in-skill on F3);
* the contact water lived only a few ticks per pour, so nothing spread out of the frame plane;
* the player took no damage and ends with the water bucket (kit and fall safety);
* the gate lets ``portal.cast`` through only once ``portal.prepare_pool`` staged the water.
"""

import pytest

from rsg.bodies.sim.testkit import give
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.gates import GateRegistry
from rsg.gates.signals import EXTRA_FRAME_CELL
from rsg.skills.portal import CAST, FIND_LAVA, LIGHT, PREPARE_POOL, SET_BASE, FrameCellTracker
from rsg.skills.portal.events import CellCast, FrameCellChecked

pytestmark = pytest.mark.slow

ATTEMPTS = 2
OW = Dimension.OVERWORLD


async def attempts(h, run_skill, skill, params=None):
    out = None
    for _ in range(ATTEMPTS):
        out = await run_skill(h, skill, params)
        if out.status is OutcomeStatus.SUCCEEDED:
            break
    return out


def watch(h):
    seen: list = []
    h.bus.subscribe(lambda e: seen.append(e) if isinstance(e, (FrameCellChecked, CellCast)) else None)
    return seen


def check_cast_invariants(h, events):
    """``events`` in publication order: every CellCast directly follows a water check of its own
    target that read water in or beside it (never only below), with nothing in between."""
    casts = [e for e in events if isinstance(e, CellCast)]
    assert casts, "no cell was cast"
    for i, c in enumerate(events):
        if not isinstance(c, CellCast):
            continue
        k = events[i - 1] if i > 0 else None
        assert isinstance(k, FrameCellChecked), f"{c.label}: lava with no water check right before it"
        assert tuple(k.target) == tuple(c.target), f"{c.label}: the last check was for {k.target}"
        assert k.water_in_or_beside and not k.water_only_below, f"{c.label}: lava without water beside"
        assert k.tick is not None and k.tick <= h.world.tick
    alive = [c.ticks_water_alive for c in casts if c.ticks_water_alive is not None]
    assert alive and max(alive) <= 20, alive  # a few ticks per pour, never left to spread
    assert sum(1 for c in casts if c.result == "minecraft:obsidian") >= 10


def check_world(h):
    p = h.world.player
    assert p.alive and p.health == 20.0
    assert not any(d[1] in ("lava", "fire", "burning", "drowning", "fall") for d in p.damage_log)
    assert h.world.player.inventory.count("minecraft:water_bucket") >= 1


@pytest.mark.parametrize("seed", range(1, 11))
async def test_lava_pool_portal_site_one_bucket(make_harness, run_skill, seed):
    h = await make_harness("lava_pool_portal_site", seed)
    events = watch(h)
    for sk in (FIND_LAVA, PREPARE_POOL, CAST, LIGHT):
        out = await attempts(h, run_skill, sk)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.success(), h.metrics()
    check_cast_invariants(h, events)
    check_world(h)


@pytest.mark.parametrize("seed", range(1, 5))
async def test_lava_pool_portal_site_two_buckets(make_harness, run_skill, seed):
    h = await make_harness("lava_pool_portal_site", seed, buckets=2)
    events = watch(h)
    for sk in (FIND_LAVA, PREPARE_POOL, CAST, LIGHT):
        out = await attempts(h, run_skill, sk)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.success()
    check_cast_invariants(h, events)
    check_world(h)
    assert h.world.player.inventory.count("minecraft:bucket") + h.world.player.inventory.count("minecraft:water_bucket") >= 2


async def test_gate_opens_for_cast_only_after_the_water_is_staged(make_harness, run_skill, full_facts):
    h = await make_harness("lava_pool_portal_site", 3)
    tracker = FrameCellTracker()
    tracker.attach(h.bus)
    gates = GateRegistry(full_facts)

    def view():
        v = h.views.latest()
        r = tracker.reading_for(v)
        return v.evolve(extras={EXTRA_FRAME_CELL: r} if r is not None else {})

    assert "gate.portal.water_before_lava" in gates.allows(view(), CAST.spec)[1]
    assert (await run_skill(h, FIND_LAVA)).status is OutcomeStatus.SUCCEEDED
    assert "gate.portal.water_before_lava" in gates.allows(view(), CAST.spec)[1]
    out = await run_skill(h, PREPARE_POOL)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    await h.views.refresh()
    assert "gate.portal.water_before_lava" not in gates.allows(view(), CAST.spec)[1]
    assert (await run_skill(h, CAST)).status is OutcomeStatus.SUCCEEDED
    # after the last cell is cast the signal is withdrawn (nothing staged for a next cell)
    await h.views.refresh()
    assert tracker.reading_for(h.views.latest()) is None


@pytest.mark.parametrize("seed", [1, 2])
async def test_set_base_after_the_cast(make_harness, run_skill, seed):
    h = await make_harness("lava_pool_portal_site", seed)
    give(h.world, ("minecraft:white_bed", 1), ("minecraft:chest", 1), ("minecraft:stone_pickaxe", 1))
    for sk in (FIND_LAVA, PREPARE_POOL, CAST, LIGHT):
        out = await attempts(h, run_skill, sk)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.detail)
    out = await attempts(h, run_skill, SET_BASE)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    portal = h.truth.lit_portals(OW)[0]
    ax, ay, az = portal.anchor
    anchor = (ax + 0.5, float(ay), az + 0.5)
    assert h.truth.respawn_near(anchor, 8.0)
    assert h.truth.chests_near(OW, anchor, 8.0), "spare-kit chest within 8 blocks of the portal"
