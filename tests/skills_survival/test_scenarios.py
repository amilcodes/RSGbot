"""The M12 scenario tests on SimBody (docs/MODULES.md): ground-truth acceptance per scenario.

* ``dusk_on_surface``: sleep or seal in before monsters spawn (the deadline fires at 12,523);
* ``creeper_at_base``: survive the window, no explosion damage, the creeper far or dead;
* ``death_in_nether_items``: the items recovered within the loaded-time window;
* ``death_in_lava``: no corpse run; re-plan from the spare-kit chest;
* ``destroyed_chest``: INV-A re-bank (collected from the crater, sealed in beside the bed).

Target: at least 99% after retries. A seed passes when one of up to two attempts (the
supervisor re-issues a failed survival action) satisfies the scenario's ground truth, and
every seed below must pass. The WorldModel's records the skills read (bed spawn, portals,
spare-kit chest, death point, bank chest) are stood in with the WorldModel's own attrs,
because these scenario worlds were built before any body ran.
"""

import pytest

from rsg.core.ledger import CoordKind
from rsg.core.observation import DeathCause
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.survival import BANK_OR_RETRIEVE, DEATH_RECOVERY, EVADE_THREAT, SLEEP_OR_SEAL_IN
from rsg.skills.survival.testing import record_bed_spawn, record_chest, record_death_point, record_portal_pair

ATTEMPTS = 2

pytestmark = pytest.mark.slow


async def attempts(h, run_skill, skill, params=None):
    outs = []
    for _ in range(ATTEMPTS):
        out = await run_skill(h, skill, params)
        outs.append(out)
        if h.success():
            break
    return outs


def record_base(h):
    meta = h.world.scenario_meta
    now = h.clock.igt_ticks()
    if "ow_portal" in meta and "nether_portal" in meta:
        ax, ay, az = meta["ow_portal"]
        nx, ny, nz = meta["nether_portal"]
        record_portal_pair(h.coords, h.writer, (ax + 0.5, ay, az + 0.5), (nx + 0.5, ny, nz + 0.5), now_tick=now)
    bx, by, bz = meta["bed"]
    record_bed_spawn(h.coords, h.writer, (bx + 0.5, by, bz + 0.5), now_tick=now)
    if "spare_chest" in meta:
        cx, cy, cz = meta["spare_chest"]
        record_chest(h.coords, h.writer, CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, (cx + 0.5, cy, cz + 0.5), contents={("minecraft:stone_pickaxe", None): 1}, now_tick=now)


@pytest.mark.parametrize("seed", range(1, 11))
async def test_dusk_on_surface(make_harness, run_skill, seed):
    h = await make_harness("dusk_on_surface", seed, day_time=12_523)
    outs = await attempts(h, run_skill, SLEEP_OR_SEAL_IN)
    assert h.success(), [o.detail for o in outs]
    assert outs[-1].status is OutcomeStatus.SUCCEEDED
    # safe before the first outdoor spawns (fact daycycle.first_outdoor_spawn_tick, conservative 13,000)
    assert h.truth.slept or h.world.day_time < 13_000


@pytest.mark.parametrize("seed", [2, 7])
async def test_dusk_on_surface_with_a_monster_near(make_harness, run_skill, seed):
    h = await make_harness("dusk_on_surface", seed, day_time=12_523, monster_near=True)
    outs = await attempts(h, run_skill, SLEEP_OR_SEAL_IN)
    assert h.success() and h.truth.enclosed() and not h.truth.slept
    assert h.world.day_time < 13_000, outs[-1].detail


@pytest.mark.parametrize("seed", range(1, 11))
async def test_creeper_at_base(make_harness, run_skill, seed):
    h = await make_harness("creeper_at_base", seed)
    meta = h.world.scenario_meta
    await attempts(h, run_skill, EVADE_THREAT, {"watch_s": 25.0})
    rest = meta["survive_ticks"] - (h.world.tick - meta["start_tick"])
    if rest > 0:
        await h.body.wait_ticks(rest)
    assert h.success(), h.metrics()


@pytest.mark.parametrize("seed", range(1, 7))
async def test_death_in_nether_items(make_harness, run_skill, seed):
    h = await make_harness("death_in_nether_items", seed, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h)
    dx, dy, dz = meta["death_point"]
    dropped = {("minecraft:ender_pearl", None): meta["expected"]["minecraft:ender_pearl"], ("minecraft:blaze_rod", None): meta["expected"]["minecraft:blaze_rod"]}
    record_death_point(h.coords, h.writer, Dimension.NETHER, (dx + 0.5, dy, dz + 0.5), cause=DeathCause.MOB, dropped=dropped, remaining_ticks=6000 - meta["loaded_ticks_elapsed"], now_tick=h.clock.igt_ticks())
    outs = await attempts(h, run_skill, DEATH_RECOVERY)
    assert h.success(), [o.detail for o in outs]
    assert not h.world.events("item_despawned")


@pytest.mark.parametrize("seed", range(1, 5))
async def test_death_in_lava(make_harness, run_skill, seed):
    h = await make_harness("death_in_lava", seed, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h)
    dx, dy, dz = meta["death_point"]
    record_death_point(h.coords, h.writer, Dimension.NETHER, (dx + 0.5, dy, dz + 0.5), cause=DeathCause.LAVA, dropped={("minecraft:ender_pearl", None): 8}, remaining_ticks=None, now_tick=h.clock.igt_ticks())
    outs = await attempts(h, run_skill, DEATH_RECOVERY)
    assert h.success(), [o.detail for o in outs]
    assert outs[0].reason == "survival.restocked_from_spare_kit"
    assert h.world.player.dim is Dimension.OVERWORLD  # skipped: no corpse run into lava


@pytest.mark.parametrize("seed", range(1, 11))
async def test_destroyed_chest(make_harness, run_skill, seed):
    h = await make_harness("destroyed_chest", seed, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h)
    cx, cy, cz = meta["chest"]
    contents = {("minecraft:ender_pearl", None): 12, ("minecraft:blaze_rod", None): 7, ("minecraft:potion", "fire_resistance"): 1}
    record_chest(h.coords, h.writer, CoordKind.BANK_CHEST, Dimension.OVERWORLD, (cx + 0.5, cy, cz + 0.5), contents=contents, now_tick=h.clock.igt_ticks(), sealed=True, destroyed=True)
    outs = await attempts(h, run_skill, BANK_OR_RETRIEVE)
    assert h.success(), [o.detail for o in outs]
    bx, by, bz = meta["bed"]
    assert h.truth.sealed_chest_near(Dimension.OVERWORLD, (bx + 0.5, by, bz + 0.5), 8.0)  # re-banked, not merely carried
