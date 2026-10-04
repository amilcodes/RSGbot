"""Shelter skills on SimBody: seal_in, reinforce_shelter, seal_and_eat, the enclosure signal."""

import math

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.gates.signals import Enclosure
from rsg.skills.survival import REINFORCE_SHELTER, SEAL_AND_EAT, SEAL_IN, ShelterTracker
from rsg.skills.survival.events import ShelterBuilt, ShelterOpened
from rsg.skills.survival.geometry import ShelterPlan
from rsg.skills.survival.signals import EXTRA_ENCLOSURE
from rsg.supervisor.signals import enclosure_geometry


def events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


def solid(w, x, y, z):
    return w.blocks.SOLID[w.store(w.player.dim).get(x, y, z)]


def interior_is_3x3(w, center):
    plan = ShelterPlan(center)
    return all(solid(w, c.x, c.y, c.z) for c in plan.boundary)


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_seal_in_on_flat_ground(make_harness, run_skill, seed):
    w = tk.flat_world(seed=seed)
    tk.give(w, ("minecraft:cobblestone", 64))
    h = await make_harness(w)
    start = w.tick
    out = await run_skill(h, SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.enclosed() and h.truth.alive
    from rsg.core.units import BlockPos

    assert interior_is_3x3(w, BlockPos(0, 70, 0))
    # evidence is observational SIM evidence: credited offline, never in a ruleset run
    assert out.evidence and all(not e.is_derived for e in out.evidence)
    ev = events(h, ShelterBuilt)
    assert len(ev) == 1 and ev[0].interior_width_blocks == 3 and ev[0].roofed and ev[0].walled_in
    assert w.tick - start < 600  # about 13 s of game time
    # the published shelter becomes the survival.enclosure signal for the player's cell
    tracker = ShelterTracker()
    tracker.on_event(ev[0])
    view = await h.views.refresh()
    r = tracker.reading_for(view)
    assert r is not None
    enc, width = enclosure_geometry(r.value)
    assert isinstance(enc, Enclosure) and enc.walled_in and enc.roofed and width == 3.0
    assert view.evolve(extras={EXTRA_ENCLOSURE: r}).extra(EXTRA_ENCLOSURE).known


async def test_seal_in_uses_existing_walls_and_roof(make_harness, run_skill):
    """In a cave-like pocket most of the box is terrain: only the gaps are filled."""
    w = tk.flat_world(seed=4)
    tk.fill(w, -3, 69, -3, 3, 73, 3, "minecraft:stone")
    tk.fill(w, -1, 70, -1, 1, 71, 1, "minecraft:air")
    tk.fill(w, 2, 70, 0, 4, 71, 0, "minecraft:air")  # a tunnel leaving east
    tk.place_player(w, 0.5, 70, 0.5)
    tk.give(w, ("minecraft:cobblestone", 8))
    h = await make_harness(w)
    out = await run_skill(h, SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.enclosed()
    assert w.player.inventory.count("minecraft:cobblestone") == 6  # only the tunnel mouth (2 cells)


async def test_reinforce_widens_a_1x2_cell(make_harness, run_skill):
    w = tk.flat_world(seed=2)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:stone_pickaxe", 1))
    tk.fill(w, -1, 70, -1, 1, 72, 1, "minecraft:cobblestone")
    tk.fill(w, 0, 70, 0, 0, 71, 0, "minecraft:air")
    h = await make_harness(w)
    out = await run_skill(h, REINFORCE_SHELTER)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.enclosed()
    # the old 1x1 walls are gone: the interior is 3x3 (MC-2310 corner hits)
    for x in (-1, 0, 1):
        for z in (-1, 0, 1):
            if (x, z) != (0, 0):
                assert not solid(w, x, 70, z) and not solid(w, x, 71, z)


async def test_seal_and_eat_then_reopen(make_harness, run_skill):
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 8))
    w.player.hunger = 8
    h = await make_harness(w)
    out = await run_skill(h, SEAL_AND_EAT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.hunger == 20
    assert events(h, ShelterBuilt) and events(h, ShelterOpened)
    assert not h.truth.enclosed()  # the doorway is open again
    door = events(h, ShelterOpened)[0].opening
    assert all(not solid(w, *c) for c in door)


async def test_seal_and_eat_inside_stays_sealed_when_asked(make_harness, run_skill):
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:bread", 8))
    w.player.hunger = 12
    w.player.health = 8.0
    h = await make_harness(w)
    out = await run_skill(h, SEAL_AND_EAT, {"unseal": False, "heal_to_hp": 9.0, "max_heal_s": 20.0})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.enclosed() and w.player.hunger == 20 and w.player.health >= 9.0


async def test_not_enough_blocks_fails_without_faking(make_harness, run_skill):
    w = tk.flat_world(seed=5)
    tk.give(w, ("minecraft:cobblestone", 10))
    h = await make_harness(w)
    out = await run_skill(h, SEAL_IN)
    assert out.status in (OutcomeStatus.PARTIAL, OutcomeStatus.FAILED)
    assert out.reason == "survival.not_enough_blocks"
    assert not h.truth.enclosed() and not events(h, ShelterBuilt)


async def test_no_roof_seed_in_the_end_fails_closed(make_harness, run_skill):
    """Pillaring is gated in the End: with nothing overhead the roof cannot be started."""
    w = tk.flat_world(seed=6, dim=Dimension.END, floor="minecraft:end_stone")
    tk.give(w, ("minecraft:cobblestone", 64))
    h = await make_harness(w)
    out = await run_skill(h, SEAL_IN)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "survival.cell_unplaceable"
    assert "End" in out.detail and not events(h, ShelterBuilt)
    assert math.floor(w.player.y) == 70  # never stood on a pillar


async def test_seal_and_eat_short_of_the_heal_target_stays_sealed_and_says_so(make_harness, run_skill):
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:bread", 8))
    w.player.hunger = 12
    w.player.health = 4.0
    h = await make_harness(w)
    out = await run_skill(h, SEAL_AND_EAT, {"heal_to_hp": 20.0, "max_heal_s": 1.0})
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "core.partial_progress", out.detail
    assert "did not reach" in out.detail and h.truth.enclosed() and not events(h, ShelterOpened)


async def test_reopening_cuts_through_a_two_thick_wall(make_harness, run_skill):
    """Terrain outside the ring makes the doorway wall 2 thick: both layers are cut and each door
    cell is seen passable before survival.shelter_opened is published."""
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 8))
    tk.fill(w, 3, 70, -1, 3, 71, 1, "minecraft:stone")  # an outer layer east of the ring (x = 2)
    w.player.hunger = 8
    h = await make_harness(w)
    out = await run_skill(h, SEAL_AND_EAT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    door = events(h, ShelterOpened)[0].opening
    assert {(2, 70, 0), (2, 71, 0), (3, 70, 0), (3, 71, 0)} <= set(door)
    assert all(not solid(w, *c) for c in door) and not h.truth.enclosed()


@pytest.mark.parametrize("held, proof", [((("minecraft:netherrack", 64),), False), ((("minecraft:netherrack", 64), ("minecraft:cobblestone", 64)), True)])
async def test_nether_shelters_prefer_and_report_ghast_proof_blocks(make_harness, run_skill, held, proof):
    """Netherrack does not survive a ghast fireball: a netherrack box is reported not ghast-proof;
    with cobblestone also held, cobblestone goes first even when netherrack is asked for."""
    w = tk.flat_world(seed=2, dim=Dimension.NETHER, floor="minecraft:netherrack")
    tk.give(w, *held)
    h = await make_harness(w)
    out = await run_skill(h, SEAL_IN, {"block": "minecraft:netherrack"})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    built = events(h, ShelterBuilt)[0]
    assert built.ghast_proof is proof and h.truth.enclosed()


def test_ghast_proof_needs_the_threshold_fact():
    from rsg.core.knowledge import FactBase
    from rsg.skills.survival.facts import SurvivalFacts

    assert SurvivalFacts(FactBase([])).ghast_proof("minecraft:cobblestone", ("minecraft:cobblestone",)) is False  # fail closed
