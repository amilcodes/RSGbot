"""Chests on SimBody: the spare kit (INV-D), the sealed bank (INV-A, INV-C) and retrieval."""

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.bodies.sim.inventory import SimStack
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.gates.predicates import container_not_sealed_near_respawn
from rsg.skills.survival import BANK_OBJECTIVES, BANK_OR_RETRIEVE, PLACE_SPARE_KIT
from rsg.skills.survival.events import ChestBuilt, ItemsBanked, ItemsRetrieved
from rsg.skills.survival.testing import record_bed_spawn, record_chest, record_portal_pair
from rsg.supervisor.signals import parse_contents

PEARL = ("minecraft:ender_pearl", None)
ROD = ("minecraft:blaze_rod", None)
FIRE = ("minecraft:potion", "fire_resistance")


def events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


def entries(h, kind):
    return [e for e in h.coords.snapshot().entries if e.kind is kind]


def base_world(seed=1, yaw=0.0, dim=Dimension.OVERWORLD):
    floor = "minecraft:stone" if dim is Dimension.OVERWORLD else "minecraft:netherrack"
    w = tk.flat_world(seed=seed, dim=dim, floor=floor)
    tk.place_player(w, 0.5, 70, 0.5, yaw=yaw)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:chest", 2), ("minecraft:ender_pearl", 12), ("minecraft:blaze_rod", 7), ("minecraft:potion", 2, "fire_resistance"),
            ("minecraft:stone_pickaxe", 1), ("minecraft:iron_pickaxe", 1), ("minecraft:bread", 12), ("minecraft:white_bed", 2))
    return w


@pytest.mark.parametrize("yaw", [0.0, 90.0, 180.0, -90.0])
async def test_bank_beside_the_respawn_point(make_harness, run_skill, yaw):
    w = base_world(yaw=yaw)
    tk.bed(w, -3, 70, 0, 0)
    h = await make_harness(w, inventory_mode="observed")
    bed_id = record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, BANK_OR_RETRIEVE, {"mode": "bank"})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.count("minecraft:ender_pearl") == 0 and h.truth.count("minecraft:blaze_rod") == 0
    assert h.truth.sealed_chest_near(Dimension.OVERWORLD, (-2.5, 70.0, 0.5), 8.0)
    (chest,) = h.truth.chests_near(Dimension.OVERWORLD, (-2.5, 70.0, 0.5), 8.0)
    assert chest[1] == {"minecraft:ender_pearl": 12, "minecraft:blaze_rod": 7, "minecraft:potion": 2}
    (e,) = entries(h, CoordKind.BANK_CHEST)
    assert e.status is EntryStatus.ACCEPTED and e.attrs["sealed"] is True and e.attrs["near_respawn"] is True
    assert e.attrs["respawn_entry_id"] == bed_id and parse_contents(e.attrs["contents"])[PEARL] == 12
    # the gates' bank contract now holds: storing irreplaceables is allowed beside this bed
    view = await h.views.refresh()
    assert container_not_sealed_near_respawn(view, {}) is False
    assert events(h, ChestBuilt) and events(h, ItemsBanked)


async def test_bank_objectives_keeps_one_fire_resistance(make_harness, run_skill):
    w = base_world()
    tk.bed(w, -3, 70, 0, 0)
    h = await make_harness(w, inventory_mode="observed")
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.count("minecraft:ender_pearl") == 0 and h.truth.count("minecraft:potion", "fire_resistance") == 1
    (e,) = entries(h, CoordKind.BANK_CHEST)
    assert parse_contents(e.attrs["contents"]) == {PEARL: 12, ROD: 7, FIRE: 1}


async def test_bank_objectives_at_the_nether_portal(make_harness, run_skill):
    """INV-C: in the Nether the bank goes beside the Nether-side portal of the respawn base."""
    w = base_world(seed=2, dim=Dimension.NETHER)
    h = await make_harness(w, inventory_mode="observed")
    now = h.clock.igt_ticks()
    bed_id = record_bed_spawn(h.coords, h.writer, (6.5, 64, 2.5), now_tick=now)
    record_portal_pair(h.coords, h.writer, (8.5, 64, 0.5), (12.5, 70, 0.5), now_tick=now)
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    (e,) = entries(h, CoordKind.BANK_CHEST)
    assert e.dimension is Dimension.NETHER and e.attrs["sealed"] and e.attrs["respawn_entry_id"] == bed_id
    assert e.pos.horizontal_distance(next(x for x in entries(h, CoordKind.NETHER_PORTAL)).pos) <= 16.0
    assert h.truth.sealed_chest_near(Dimension.NETHER, (e.pos.x, e.pos.y, e.pos.z), 1.0)


async def test_bank_without_a_confirmed_respawn_point_carries(make_harness, run_skill):
    w = base_world()
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, BANK_OR_RETRIEVE)
    assert out.status is OutcomeStatus.SUCCEEDED and "carrying" in out.detail
    assert h.truth.count("minecraft:ender_pearl") == 12 and not entries(h, CoordKind.BANK_CHEST)
    forced = await run_skill(h, BANK_OR_RETRIEVE, {"mode": "bank"})
    assert forced.status is OutcomeStatus.FAILED and forced.reason == "survival.no_respawn_point"


async def test_bank_objectives_with_nothing_to_bank(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 16), ("minecraft:potion", 1, "fire_resistance"))
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is OutcomeStatus.SUCCEEDED and "nothing to bank" in out.detail
    assert any(e.kind.value == "inventory_read" for e in out.evidence)


async def test_retrieve_from_an_unsealed_chest_then_bank(make_harness, run_skill):
    """INV-A: irreplaceables in an unprotected chest are taken out and sealed in beside the bed."""
    w = tk.flat_world(seed=3)
    tk.place_player(w, 0.5, 70, 0.5)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:chest", 1), ("minecraft:stone_pickaxe", 1))
    tk.chest(w, 6, 70, 0, [SimStack("minecraft:ender_pearl", 9), SimStack("minecraft:bread", 4)])
    tk.bed(w, -3, 70, 0, 0)
    h = await make_harness(w, inventory_mode="observed")
    now = h.clock.igt_ticks()
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=now)
    old = record_chest(h.coords, h.writer, CoordKind.BANK_CHEST, Dimension.OVERWORLD, (6.5, 70, 0.5), contents={PEARL: 9}, now_tick=now, sealed=False)
    out = await run_skill(h, BANK_OR_RETRIEVE)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert events(h, ItemsRetrieved) and events(h, ItemsBanked)
    old_chest = [c for p, c in h.truth.chests_near(Dimension.OVERWORLD, (6.5, 70, 0.5), 0.9)]
    assert old_chest == [{"minecraft:bread": 4}]  # only the pearls were taken
    new = [e for e in entries(h, CoordKind.BANK_CHEST) if e.entry_id != old]
    assert new and parse_contents(new[0].attrs["contents"]) == {PEARL: 9} and new[0].attrs["sealed"]


async def test_place_spare_kit(make_harness, run_skill):
    w = base_world()
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, PLACE_SPARE_KIT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    (e,) = entries(h, CoordKind.SPARE_KIT_CHEST)
    kit = parse_contents(e.attrs["contents"])
    assert kit[("minecraft:stone_pickaxe", None)] == 1 and kit[("minecraft:white_bed", None)] == 1
    assert kit[("minecraft:cobblestone", None)] == 16 and kit[("minecraft:bread", None)] == 4
    assert PEARL not in kit  # irreplaceables never go into an unsealed kit chest
    assert h.truth.count("minecraft:iron_pickaxe") == 1 and h.truth.count("minecraft:white_bed") == 1
    (chest,) = h.truth.chests_near(Dimension.OVERWORLD, (0.5, 70.0, 0.5), 4.0)
    assert chest[1]["minecraft:stone_pickaxe"] == 1


async def test_spare_kit_with_nothing_to_spare(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:chest", 1), ("minecraft:iron_pickaxe", 1))
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, PLACE_SPARE_KIT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.kit_incomplete"
    assert not h.truth.chests_near(Dimension.OVERWORLD, (0.5, 70.0, 0.5), 5.0)


async def test_no_chest_item(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:ender_pearl", 3), ("minecraft:cobblestone", 32))
    tk.bed(w, -3, 70, 0, 0)
    h = await make_harness(w, inventory_mode="observed")
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, BANK_OR_RETRIEVE, {"mode": "bank"})
    assert out.reason == "survival.no_chest" and h.truth.count("minecraft:ender_pearl") == 3


def bed_base(seed=1):
    w = base_world(seed=seed)
    tk.bed(w, -3, 70, 0, 0)
    return w


async def test_not_enough_shell_blocks_means_nothing_goes_in(make_harness, run_skill):
    """The shell material is counted before the chest is placed or opened."""
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 3), ("minecraft:chest", 1), ("minecraft:ender_pearl", 12))
    tk.bed(w, -3, 70, 0, 0)
    h = await make_harness(w, inventory_mode="observed")
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is not OutcomeStatus.SUCCEEDED and out.reason == "survival.not_enough_blocks", out.detail
    assert h.truth.count("minecraft:ender_pearl") == 12
    assert not h.truth.chests_near(Dimension.OVERWORLD, (0.5, 70.0, 0.5), 8.0)


async def test_a_failed_seal_takes_the_deposit_back(make_harness, run_skill, monkeypatch):
    from rsg.skills.survival import chests
    from rsg.skills.survival.base import SkillFailure

    async def broken_seal(*a, **k):
        raise SkillFailure("survival.cell_unplaceable", "no support for the top")

    monkeypatch.setattr(chests, "seal_chest", broken_seal)
    w = bed_base()
    h = await make_harness(w, inventory_mode="observed")
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "survival.cell_unplaceable", out.detail
    assert "taken back" in out.detail
    assert h.truth.count("minecraft:ender_pearl") == 12 and h.truth.count("minecraft:blaze_rod") == 7
    assert not entries(h, CoordKind.BANK_CHEST)


async def test_a_failed_take_back_records_an_unsealed_bank(make_harness, run_skill, monkeypatch):
    """Seal and take-back both fail: the chest is recorded UNSEALED with its contents (INV-A sees it)."""
    from rsg.skills.survival import chests
    from rsg.skills.survival.base import SkillFailure

    async def broken_seal(*a, **k):
        raise SkillFailure("survival.cell_unplaceable", "no support for the top")

    async def take_fails(run, items):
        raise SkillFailure("survival.chest_unopened", "the screen did not open")

    monkeypatch.setattr(chests, "seal_chest", broken_seal)
    monkeypatch.setattr(chests, "take_items", take_fails)
    w = bed_base()
    h = await make_harness(w, inventory_mode="observed")
    bed_id = record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "survival.cell_unplaceable", out.detail
    (e,) = entries(h, CoordKind.BANK_CHEST)
    assert e.attrs["sealed"] is False and e.attrs["respawn_entry_id"] == bed_id
    assert parse_contents(e.attrs["contents"])[PEARL] == 12


async def test_an_unprotected_chest_in_another_dimension_is_not_a_success(make_harness, run_skill):
    w = bed_base()
    h = await make_harness(w, inventory_mode="observed")
    now = h.clock.igt_ticks()
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=now)
    record_chest(h.coords, h.writer, CoordKind.BANK_CHEST, Dimension.NETHER, (40.5, 70, 0.5), contents={PEARL: 4}, now_tick=now, sealed=False)
    out = await run_skill(h, BANK_OR_RETRIEVE)
    assert out.status is not OutcomeStatus.SUCCEEDED and out.reason == "survival.bank_unreachable", out.detail
    assert h.truth.sealed_chest_near(Dimension.OVERWORLD, (-2.5, 70.0, 0.5), 8.0)  # what was here is banked first


async def test_stale_ledger_contents_do_not_fail_forever(make_harness, run_skill):
    """The ledger still lists 9 pearls in an unsealed chest that now holds bread only: what the
    open chest SHOWS is expected, so the call does not fail with items_missing."""
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:chest", 1))
    tk.chest(w, 6, 70, 0, [SimStack("minecraft:bread", 4)])
    tk.bed(w, -3, 70, 0, 0)
    h = await make_harness(w, inventory_mode="observed")
    now = h.clock.igt_ticks()
    record_bed_spawn(h.coords, h.writer, (-2.5, 70, 0.5), now_tick=now)
    record_chest(h.coords, h.writer, CoordKind.BANK_CHEST, Dimension.OVERWORLD, (6.5, 70, 0.5), contents={PEARL: 9}, now_tick=now, sealed=False)
    out = await run_skill(h, BANK_OR_RETRIEVE)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert events(h, ItemsRetrieved)[0].taken == {}
