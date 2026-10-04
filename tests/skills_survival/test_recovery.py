"""survival.death_recovery on SimBody (with the WorldModel's death-point records stood in)."""

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.bodies.sim.damage import DamageKind
from rsg.core.ledger import CoordKind
from rsg.core.observation import DeathCause
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.survival import DEATH_RECOVERY
from rsg.skills.survival.events import CorpseRunPlanned, ItemsRecovered
from rsg.skills.survival.testing import record_bed_spawn, record_chest, record_death_point, record_portal_pair


def events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


def record_base(h, meta):
    now = h.clock.igt_ticks()
    ax, ay, az = meta["ow_portal"]
    nx, ny, nz = meta["nether_portal"]
    record_portal_pair(h.coords, h.writer, (ax + 0.5, ay, az + 0.5), (nx + 0.5, ny, nz + 0.5), now_tick=now)
    bx, by, bz = meta["bed"]
    record_bed_spawn(h.coords, h.writer, (bx + 0.5, by, bz + 0.5), now_tick=now)
    cx, cy, cz = meta["spare_chest"]
    record_chest(h.coords, h.writer, CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, (cx + 0.5, cy, cz + 0.5), contents={("minecraft:stone_pickaxe", None): 1}, now_tick=now)


def nether_death(h, meta, *, remaining: int | None = None):
    dx, dy, dz = meta["death_point"]
    dropped = {("minecraft:ender_pearl", None): meta["expected"]["minecraft:ender_pearl"], ("minecraft:blaze_rod", None): meta["expected"]["minecraft:blaze_rod"]}
    rem = remaining if remaining is not None else 6000 - meta["loaded_ticks_elapsed"]
    return record_death_point(h.coords, h.writer, Dimension.NETHER, (dx + 0.5, dy, dz + 0.5), cause=DeathCause.MOB, dropped=dropped, remaining_ticks=rem, now_tick=h.clock.igt_ticks())


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_nether_corpse_run_through_the_home_portal(make_harness, run_skill, seed):
    h = await make_harness("death_in_nether_items", seed, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h, meta)
    nether_death(h, meta)
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.success()  # ground truth: alive with the pearls and rods back
    plan = events(h, CorpseRunPlanned)[0]
    assert plan.feasible and plan.slack_ticks > 0 and plan.death_dimension == "minecraft:the_nether"
    rec = events(h, ItemsRecovered)[0]
    assert rec.missing == {} and rec.recovered["ender_pearl"] == meta["expected"]["minecraft:ender_pearl"]
    assert any(e.kind.value == "inventory_read" for e in out.evidence)


async def test_corpse_run_aborts_when_the_window_is_too_short(make_harness, run_skill):
    h = await make_harness("death_in_nether_items", 1, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h, meta)
    nether_death(h, meta, remaining=900)  # 45 s left: not with a 60 s margin
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.corpse_deadline"
    plan = events(h, CorpseRunPlanned)[0]
    assert not plan.feasible and plan.slack_ticks < 0
    p = h.world.player
    bx, _, bz = meta["bed"]
    assert p.dim is Dimension.OVERWORLD and abs(p.x - bx) + abs(p.z - bz) < 5.0  # respawned at the bed, never set off


async def test_a_wider_risk_margin_turns_a_feasible_run_down(make_harness, run_skill):
    from rsg.core.directive import RiskPolicy

    h = await make_harness("death_in_nether_items", 2, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h, meta)
    nether_death(h, meta, remaining=3600)
    out = await run_skill(h, DEATH_RECOVERY, risk_policy=RiskPolicy(corpse_run_margin_s=180.0))
    assert out.reason == "survival.corpse_deadline"


@pytest.mark.parametrize("seed", [1, 2])
async def test_lava_death_restocks_from_the_spare_kit(make_harness, run_skill, seed):
    h = await make_harness("death_in_lava", seed, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h, meta)
    dx, dy, dz = meta["death_point"]
    record_death_point(h.coords, h.writer, Dimension.NETHER, (dx + 0.5, dy, dz + 0.5), cause=DeathCause.LAVA, dropped={("minecraft:ender_pearl", None): 8}, remaining_ticks=None, now_tick=h.clock.igt_ticks())
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "survival.restocked_from_spare_kit"
    assert h.success()  # alive in the Overworld with the spare pickaxe
    assert h.world.player.dim is Dimension.OVERWORLD  # no corpse run into the lava
    assert events(h, CorpseRunPlanned)[0].reason == "survival.death_unrecoverable"


async def test_lava_death_without_a_spare_kit(make_harness, run_skill):
    h = await make_harness("death_in_lava", 1, inventory_mode="observed")
    meta = h.world.scenario_meta
    dx, dy, dz = meta["death_point"]
    record_death_point(h.coords, h.writer, Dimension.NETHER, (dx + 0.5, dy, dz + 0.5), cause=DeathCause.LAVA, dropped={}, remaining_ticks=None, now_tick=h.clock.igt_ticks())
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.death_unrecoverable"


async def test_the_death_screen_cause_overrides_a_recorded_unknown(make_harness, run_skill):
    """A lava death recorded as unknown is still skipped: the death screen says lava."""
    h = await make_harness("death_in_lava", 2, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h, meta)
    dx, dy, dz = meta["death_point"]
    record_death_point(h.coords, h.writer, Dimension.NETHER, (dx + 0.5, dy, dz + 0.5), cause=DeathCause.UNKNOWN, dropped={}, remaining_ticks=5000, now_tick=h.clock.igt_ticks())
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.reason == "survival.restocked_from_spare_kit"
    assert out.status is OutcomeStatus.PARTIAL


async def test_no_death_point(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    h = await make_harness(w)
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.not_dead_point"


async def test_an_end_death_belongs_to_the_endgame(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    h = await make_harness(w)
    record_death_point(h.coords, h.writer, Dimension.END, (100.5, 49, 0.5), cause=DeathCause.DRAGON, dropped={}, remaining_ticks=5000, now_tick=h.clock.igt_ticks())
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.end_death"


async def test_overworld_death_nearby(make_harness, run_skill):
    w = tk.flat_world(seed=2, half=32)
    tk.give(w, ("minecraft:ender_pearl", 5), ("minecraft:cobblestone", 20), ("minecraft:bread", 3))
    tk.place_player(w, 18.5, 70, 0.5)
    w.kill_player(DamageKind.MELEE, source="zombie")
    h = await make_harness(w, inventory_mode="observed")
    record_death_point(h.coords, h.writer, Dimension.OVERWORLD, (18.5, 70, 0.5), cause=DeathCause.MOB, dropped={("minecraft:ender_pearl", None): 5, ("minecraft:cobblestone", None): 20, ("minecraft:bread", None): 3}, remaining_ticks=5800, now_tick=h.clock.igt_ticks())
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.count("minecraft:ender_pearl") == 5 and h.truth.alive


async def test_a_margin_param_never_narrows_the_risk_policy(make_harness, run_skill):
    """margin_s=30 against a policy of 180 s: the policy margin stands (only widening is allowed)."""
    from rsg.core.directive import RiskPolicy

    h = await make_harness("death_in_nether_items", 2, inventory_mode="observed")
    meta = h.world.scenario_meta
    record_base(h, meta)
    nether_death(h, meta, remaining=3600)
    out = await run_skill(h, DEATH_RECOVERY, {"margin_s": 30.0}, risk_policy=RiskPolicy(corpse_run_margin_s=180.0))
    assert out.reason == "survival.corpse_deadline"
    assert events(h, CorpseRunPlanned)[0].margin_ticks == 180 * 20


async def test_items_already_carried_are_not_credited_as_recovered(make_harness, run_skill):
    """The player already holds 5 pearls; the death point (nothing on the ground) lists 5 pearls
    dropped. Only items GAINED during the run count: nothing was, so no success."""
    w = tk.flat_world(seed=2, half=32)
    tk.give(w, ("minecraft:ender_pearl", 5), ("minecraft:cobblestone", 20))
    h = await make_harness(w, inventory_mode="observed")
    record_death_point(h.coords, h.writer, Dimension.OVERWORLD, (12.5, 70, 0.5), cause=DeathCause.MOB, dropped={("minecraft:ender_pearl", None): 5}, remaining_ticks=5800, now_tick=h.clock.igt_ticks())
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.status is not OutcomeStatus.SUCCEEDED and out.reason == "survival.items_missing", out.detail
    rec = events(h, ItemsRecovered)[0]
    assert rec.recovered == {} and rec.missing == {"ender_pearl": 5}


async def test_a_recovered_death_point_is_not_walked_to_again(make_harness, run_skill):
    w = tk.flat_world(seed=2, half=32)
    h = await make_harness(w, inventory_mode="observed")
    eid = record_death_point(h.coords, h.writer, Dimension.OVERWORLD, (12.5, 70, 0.5), cause=DeathCause.MOB, dropped={("minecraft:ender_pearl", None): 5}, remaining_ticks=5800, now_tick=h.clock.igt_ticks())
    h.coords.update_attrs(eid, {"recovered": True}, key=h.writer)
    out = await run_skill(h, DEATH_RECOVERY)
    assert out.reason == "survival.not_needed"
    p = h.world.player
    assert abs(p.x - 0.5) + abs(p.z - 0.5) < 1.0  # never set off
