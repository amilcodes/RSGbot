"""Set pieces on hand-built Nether worlds (SimBody), checked against ground truth.

Each test builds the smallest enclosed world that exercises one skill (``nether_box``): gold
boots from ingots, a gold block or nether gold ore; travel through a wall, over a drop and the
refusal at an open lava channel; the Bridge chalice and reachable gold; INV-C banking at the
portal; leaving through the home portal (open, walled with a doorway, put out and relit); the
one-region step-out. Safety is asserted alongside success: no piglin angered, no death, no
damage where none should be taken.
"""

from __future__ import annotations

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.core.events import Event
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.nether import BANK_AT_PORTAL, BRIDGE_CHALICE, EXIT_HOME_PORTAL, GOLD_BOOTS, REACHABLE_GOLD, SEARCH_STEP_OUT, TRAVEL
from rsg.skills.nether.events import GoldMined, LeftNether, SearchProgress
from rsg.skills.nether.signals import NetherSignals

pytestmark = pytest.mark.slow

Y = 60  # the floor level of every nether_box (conftest FLOOR_Y)
GOLD = "minecraft:gold_block"


def events(h, cls: type[Event]) -> list[Event]:
    return [e for e in h.sink.events if isinstance(e, cls)]


# --- gold boots ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("gold", ["ingots", "block", "ore"])
async def test_gold_boots_from_each_source(make_harness, run_skill, nether_box, gold):
    w = nether_box(1, half=12)
    tk.give(w, ("minecraft:stone_pickaxe", 1), ("minecraft:cobblestone", 32), ("minecraft:crimson_stem", 2))
    if gold == "ingots":
        tk.give(w, ("minecraft:gold_ingot", 4))
    elif gold == "block":
        tk.give(w, (GOLD, 1))
    else:
        tk.fill(w, 3, Y, -3, 3, Y + 1, 3, "minecraft:nether_gold_ore")
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, GOLD_BOOTS, budget=12_000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert h.truth.wears("minecraft:golden_boots")
    assert h.truth.piglins_angered() == 0 and h.truth.alive
    if gold == "ore":
        assert events(h, GoldMined)


async def test_gold_boots_refuse_ore_with_a_piglin_near(make_harness, run_skill, nether_box):
    """Nether gold ore angers piglins within 16 blocks whether they see it or not: with one behind
    the player (found by turning round) nothing is mined."""
    w = nether_box(2, half=12)
    tk.give(w, ("minecraft:stone_pickaxe", 1), ("minecraft:crimson_stem", 2))
    tk.fill(w, 3, Y, -3, 3, Y + 1, 3, "minecraft:nether_gold_ore")
    w.spawn_mob("piglin", Dimension.NETHER, (-4.5, float(Y), 0.5), persistent=True)
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, GOLD_BOOTS, budget=6000)
    assert out.reason == "nether.piglin_near"
    assert h.truth.piglins_angered() == 0
    assert h.truth.count("minecraft:gold_nugget") == 0


async def test_gold_boots_already_worn_does_nothing(make_harness, run_skill, nether_box):
    w = nether_box(3, half=8)
    tk.wear(w, "minecraft:golden_boots")
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    out = await run_skill(h, GOLD_BOOTS, budget=2000)
    assert out.status is OutcomeStatus.SUCCEEDED and "already wearing" in out.detail


# --- travel -------------------------------------------------------------------------------------------------------


def travel_box(nether_box, variant: str):
    w = nether_box(4, half=24)
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 64), ("minecraft:warped_fungus", 2))
    if variant == "wall":
        tk.fill(w, 8, Y, -24, 9, Y + 7, 24, "minecraft:netherrack")
    elif variant == "drop":
        tk.fill(w, 8, Y - 9, -24, 11, Y - 1, 24, "minecraft:air")
    elif variant == "lava":
        tk.fill(w, 8, Y - 3, -24, 11, Y - 1, 24, "minecraft:lava")
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    return w


@pytest.mark.parametrize("variant", ["open", "wall", "drop"])
async def test_travel_walks_tunnels_and_bridges(make_harness, run_skill, nether_box, variant):
    w = travel_box(nether_box, variant)
    h = await make_harness(w)
    out = await run_skill(h, TRAVEL, {"x": 18.5, "z": 0.5}, budget=6000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.x - 18.5) <= 3.0 and w.player.alive
    assert not w.player.damage_log
    if variant == "drop":
        # a walled bridge: a floor block and a wall block on both sides of each bridge cell
        placed = 64 - h.truth.count("minecraft:cobblestone")
        assert placed >= 3 * 4


async def test_travel_refuses_an_open_lava_crossing(make_harness, run_skill, nether_box):
    """Where the walk stops for lava and no walled bridge can start, the travel stops: never an
    unwalled crossing (gate.nether.walled_crossings)."""
    w = travel_box(nether_box, "lava")
    h = await make_harness(w)
    out = await run_skill(h, TRAVEL, {"x": 18.5, "z": 0.5}, budget=6000)
    assert out.status is not OutcomeStatus.SUCCEEDED
    assert out.reason in ("nether.travel_blocked", "motor.lava_ahead", "motor.refused_over_lava")
    assert w.player.alive and not w.player.damage_log and w.player.x < 8.0


async def test_travel_never_crosses_an_unwalled_bridge_cell(make_harness, run_skill, nether_box):
    """One cobblestone: the floor of the first bridge cell goes in, its side walls cannot: the
    player steps back off it and the travel stops (gate.nether.walled_crossings)."""
    w = nether_box(4, half=24)
    tk.fill(w, 8, Y - 9, -24, 11, Y - 1, 24, "minecraft:air")
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 1))
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, TRAVEL, {"x": 18.5, "z": 0.5, "plant_fungus": False}, budget=6000)
    assert out.reason == "nether.travel_blocked", (out.reason, out.detail)
    assert w.player.alive and not w.player.damage_log
    assert w.player.x < 8.0  # back on the ground, never left standing on the unwalled cell


async def test_travel_bridges_only_with_ghast_proof_blocks(make_harness, run_skill, nether_box):
    """Netherrack (a ghast fireball breaks it) is never used for a bridge: nothing is bridged."""
    w = nether_box(4, half=24)
    tk.fill(w, 8, Y - 9, -24, 11, Y - 1, 24, "minecraft:air")
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:netherrack", 64))
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    h = await make_harness(w)
    out = await run_skill(h, TRAVEL, {"x": 18.5, "z": 0.5, "plant_fungus": False}, budget=6000)
    assert out.reason == "nether.travel_blocked", (out.reason, out.detail)
    assert h.truth.count("minecraft:netherrack") == 64 and w.player.x < 8.0


async def test_travel_plants_warped_fungus_on_soil(make_harness, run_skill, nether_box):
    w = nether_box(5, half=8)
    tk.fill(w, -2, Y - 1, -2, 2, Y - 1, 2, "minecraft:warped_nylium")
    tk.give(w, ("minecraft:warped_fungus", 2), ("minecraft:cobblestone", 8))
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    out = await run_skill(h, TRAVEL, {"x": 1.5, "z": 0.5, "stop_blocks": 1.0, "plant_fungus": True}, budget=2000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert h.truth.count("minecraft:warped_fungus") == 1  # one planted beside the player


async def test_travel_to_a_recorded_structure(make_harness, run_skill, nether_box, record):
    w = nether_box(6, half=20)
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 16))
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    record(h, CoordKind.FORTRESS, Dimension.NETHER, (-12.5, Y, 9.5), chosen=True)
    out = await run_skill(h, TRAVEL, {"to": "fortress", "stop_blocks": 2.0, "plant_fungus": False}, budget=4000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.x + 12.5) + abs(w.player.z - 9.5) <= 4.0


# --- bastion gold ---------------------------------------------------------------------------------------------------


def chalice_box(nether_box, seed: int, *, piglin: tuple[float, float] | None = None, level: bool = False):
    """A chalice of 16 gold blocks at x 8-11, z -2..1: on a 3-high blackstone pedestal, or (``level``)
    on the floor itself."""
    w = nether_box(seed, half=16, height=10)
    if level:
        tk.fill(w, 8, Y, -2, 11, Y, 1, GOLD)
    else:
        tk.fill(w, 8, Y, -2, 11, Y + 2, 1, "minecraft:blackstone")
        tk.fill(w, 8, Y + 3, -2, 11, Y + 3, 1, GOLD)
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 8))
    tk.wear(w, "minecraft:golden_boots")
    if piglin is not None:
        px, pz = piglin
        w.spawn_mob("piglin", Dimension.NETHER, (px, float(Y), pz), persistent=True, home=(int(px), int(pz)))
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    return w


def pillar_built(w) -> bool:
    """The chalice stand column (x 7, z 0, beside the pedestal) holds the three-block pillar."""
    st = w.store(Dimension.NETHER)
    return all(w.blocks.name(st.get(7, Y + k, 0)) == "minecraft:cobblestone" for k in range(3))


def classified(h, record, btype: str = "bridge") -> None:
    record(h, CoordKind.BASTION, Dimension.NETHER, (10.0, Y, 0.0), bastion_type=btype)


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_bridge_chalice_takes_all_sixteen(make_harness, run_skill, nether_box, record, seed):
    w = chalice_box(nether_box, seed)
    h = await make_harness(w)
    classified(h, record)
    out = await run_skill(h, BRIDGE_CHALICE, budget=12_000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert h.truth.count(GOLD) == 16
    assert not w.player.damage_log and h.truth.piglins_angered() == 0
    assert pillar_built(w)  # mined from three blocks up
    assert w.player.x < -2.0  # retreated from the cluster afterwards
    mined = events(h, GoldMined)
    assert mined and mined[-1].source == "chalice" and mined[-1].gold_blocks == 16
    sig = NetherSignals()
    for e in mined:
        sig.on_event(e)
    assert sig.gold_payload() == {"exhausted": True, "ingots_remaining_est": 0}


async def test_bridge_chalice_refuses_with_a_piglin_in_range(make_harness, run_skill, nether_box, record):
    w = chalice_box(nether_box, 4, piglin=(14.5, 5.5))
    h = await make_harness(w)
    classified(h, record)
    out = await run_skill(h, BRIDGE_CHALICE, budget=12_000)
    assert out.status is not OutcomeStatus.SUCCEEDED
    assert h.truth.piglins_angered() == 0
    assert h.truth.count(GOLD) == 0


async def test_bridge_chalice_refuses_with_a_piglin_behind_the_stand(make_harness, run_skill, nether_box, record):
    """Mining faces the gold: a piglin behind the player is found only by the full turn before the
    first break (gold anger needs no line of sight)."""
    w = chalice_box(nether_box, 13, piglin=(-3.5, 0.5))
    h = await make_harness(w)
    classified(h, record)
    out = await run_skill(h, BRIDGE_CHALICE, budget=12_000)
    assert out.reason == "nether.piglin_near", (out.reason, out.detail)
    assert h.truth.piglins_angered() == 0 and not w.player.damage_log
    assert h.truth.count(GOLD) == 0
    assert w.blocks.name(w.store(Dimension.NETHER).get(8, Y + 3, -2)) == GOLD  # nothing broken


async def test_bridge_chalice_refuses_an_unclassified_bastion(make_harness, run_skill, nether_box):
    w = chalice_box(nether_box, 14)
    h = await make_harness(w)
    out = await run_skill(h, BRIDGE_CHALICE, budget=4000)
    assert out.reason == "nether.bastion_type_unknown"
    assert h.truth.count(GOLD) == 0


async def test_bridge_chalice_with_level_gold_still_mines_from_the_pillar(make_harness, run_skill, nether_box, record):
    """Gold at the feet: the stand still goes up the anti-melee height (three blocks) first."""
    w = chalice_box(nether_box, 15, level=True)
    h = await make_harness(w)
    classified(h, record)
    out = await run_skill(h, BRIDGE_CHALICE, budget=12_000)
    assert pillar_built(w), (out.reason, out.detail)
    # only what is within reach from three up is taken: never a block mined from the floor
    assert out.reason in ("core.ok", "core.partial_progress", "nether.no_reachable_gold"), (out.reason, out.detail)
    assert w.player.alive and not w.player.damage_log and h.truth.piglins_angered() == 0


async def test_bridge_chalice_refuses_a_classified_non_bridge(make_harness, run_skill, nether_box, record):
    w = chalice_box(nether_box, 5)
    h = await make_harness(w)
    classified(h, record, "housing")
    out = await run_skill(h, BRIDGE_CHALICE, budget=4000)
    assert out.reason == "nether.not_a_bridge"
    assert h.truth.count(GOLD) == 0


async def test_reachable_gold_never_below_the_feet(make_harness, run_skill, nether_box, record):
    w = nether_box(6, half=12)
    tk.fill(w, 4, Y, -1, 5, Y, 1, GOLD)  # at the feet level: reachable
    tk.set_block(w, 2, Y - 1, 3, GOLD)  # below the feet: never taken
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 16))
    tk.wear(w, "minecraft:golden_boots")
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    h = await make_harness(w)
    record(h, CoordKind.BASTION, Dimension.NETHER, (5.0, Y, 0.0), bastion_type="housing")
    out = await run_skill(h, REACHABLE_GOLD, budget=9600)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert h.truth.count(GOLD) == 6
    assert w.blocks.name(w.store(Dimension.NETHER).get(2, Y - 1, 3)) == GOLD


async def test_reachable_gold_refuses_an_unclassified_bastion(make_harness, run_skill, nether_box):
    w = nether_box(16, half=8)
    tk.fill(w, 3, Y, -1, 3, Y, 1, GOLD)
    tk.wear(w, "minecraft:golden_boots")
    tk.give(w, ("minecraft:iron_pickaxe", 1))
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    out = await run_skill(h, REACHABLE_GOLD, budget=2000)
    assert out.reason == "nether.bastion_type_unknown" and h.truth.count(GOLD) == 0


async def test_reachable_gold_leaves_stables(make_harness, run_skill, nether_box, record):
    w = nether_box(7, half=8)
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    record(h, CoordKind.BASTION, Dimension.NETHER, (5.0, Y, 0.0), bastion_type="stables")
    out = await run_skill(h, REACHABLE_GOLD, budget=2000)
    assert out.reason == "nether.stables"


# --- banking and the exit ------------------------------------------------------------------------------------------


def portal_box(nether_box, portal_frame, seed: int, *, lit: bool = True, walled: bool = False):
    w = nether_box(seed, half=20)
    portal_frame(w, 0, Y, 0, lit=lit)
    if walled:
        for x in (0, 1):
            for y in (Y, Y + 1, Y + 2):
                tk.set_block(w, x, y, -1, "minecraft:cobblestone")
                if not (x == 0 and y in (Y, Y + 1)):
                    tk.set_block(w, x, y, 1, "minecraft:cobblestone")
    return w


async def record_home(h, record, *, walled: bool):
    attrs = {"arrival": True, "lit": True}
    if walled:
        attrs.update({"walled": True, "doorway": [[0, Y, 1], [0, Y + 1, 1]], "axis": "x"})
    np_ = record(h, CoordKind.NETHER_PORTAL, Dimension.NETHER, (0.5, Y, 0.5), **attrs)
    ow = record(h, CoordKind.OW_PORTAL, Dimension.OVERWORLD, (4.5, 70.0, 4.5), linked_entry_id=np_)
    h.coords.update_attrs(np_, {"linked_entry_id": ow}, key=h.writer)
    record(h, CoordKind.BED_SPAWN, Dimension.OVERWORLD, (2.5, 70.0, 6.5), confirmed_by_message=True, message_key="block.minecraft.set_spawn")


@pytest.mark.parametrize("variant", ["open", "walled", "unlit"])
async def test_exit_through_the_home_portal(make_harness, run_skill, nether_box, portal_frame, record, variant):
    w = portal_box(nether_box, portal_frame, 8, lit=variant != "unlit", walled=variant == "walled")
    tk.give(w, ("minecraft:flint_and_steel", 1), ("minecraft:cobblestone", 32), ("minecraft:iron_pickaxe", 1))
    tk.place_player(w, 10.5, Y, 8.5, yaw=90.0)
    h = await make_harness(w)
    await record_home(h, record, walled=variant == "walled")
    out = await run_skill(h, EXIT_HOME_PORTAL, budget=6000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.dim is Dimension.OVERWORLD and w.player.alive
    assert events(h, LeftNether)


async def test_exit_without_a_lighter_reports_the_unlit_portal(make_harness, run_skill, nether_box, portal_frame, record):
    w = portal_box(nether_box, portal_frame, 9, lit=False)
    tk.place_player(w, 6.5, Y, 4.5)
    h = await make_harness(w)
    await record_home(h, record, walled=False)
    out = await run_skill(h, EXIT_HOME_PORTAL, budget=4000)
    assert out.reason == "nether.portal_unlit"
    assert w.player.dim is Dimension.NETHER


async def test_bank_at_portal_seals_the_objectives_in(make_harness, run_skill, nether_box, portal_frame, record):
    w = portal_box(nether_box, portal_frame, 10)
    tk.give(w, ("minecraft:chest", 1), ("minecraft:cobblestone", 64), ("minecraft:iron_pickaxe", 1), ("minecraft:ender_pearl", 12), ("minecraft:blaze_rod", 7), ("minecraft:potion", 2, "fire_resistance"))
    tk.place_player(w, 3.5, Y, 4.5)
    h = await make_harness(w)
    await record_home(h, record, walled=False)
    out = await run_skill(h, BANK_AT_PORTAL, budget=12_000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert h.truth.sealed_chest_near(Dimension.NETHER, (0.5, Y, 0.5), 8.0)
    assert h.truth.count("minecraft:ender_pearl") == 0 and h.truth.count("minecraft:blaze_rod") == 0
    assert h.truth.count("minecraft:potion", "fire_resistance") == 1  # one kept for the bunker


async def test_bank_at_portal_needs_a_confirmed_respawn(make_harness, run_skill, nether_box, portal_frame):
    w = portal_box(nether_box, portal_frame, 11)
    tk.give(w, ("minecraft:ender_pearl", 4))
    tk.place_player(w, 3.5, Y, 4.5)
    h = await make_harness(w)
    out = await run_skill(h, BANK_AT_PORTAL, budget=2000)
    assert out.reason == "survival.no_respawn_point"


# --- the search fallback -------------------------------------------------------------------------------------------


async def test_search_step_out_moves_one_step_along_an_axis(make_harness, run_skill, nether_box, record):
    w = nether_box(12, half=24)
    tk.give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 16))
    tk.place_player(w, 2.5, Y, 0.5)
    h = await make_harness(w)
    record(h, CoordKind.NETHER_PORTAL, Dimension.NETHER, (0.5, Y, 0.5))
    out = await run_skill(h, SEARCH_STEP_OUT, {"step_blocks": 16}, budget=4000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.x >= 2.5 + 16 - 7.0  # outward along +X (away from the portal), within the stop distance
    prog = events(h, SearchProgress)
    assert prog and prog[-1].probe_points == 1


async def test_structure_search_pie_ray_finds_the_spawner_bearing(make_harness, run_skill, nether_box):
    """A spawner 150 blocks east: it shows in the pie chart at render distance 10, is gone at 6
    and 9, and comes back one chunk border east: that bearing is published (a signal, never a
    fortress position), the render distance and the chunk borders are restored, and a one-point
    search is reported incomplete, not exhausted."""
    from rsg.bodies.sim.chunks import BlockEntity
    from rsg.skills.nether import STRUCTURE_SEARCH
    from rsg.skills.nether.events import StructureSignal

    w = nether_box(17, half=20)
    st = w.store(Dimension.NETHER)
    st.chunk(150 >> 4, 0)
    tk.set_block(w, 150, Y, 0, "minecraft:spawner")
    st.put_entity(BlockEntity("spawner", (150, Y, 0), {"mob": "blaze", "delay": 40}))
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    rd0, borders0 = w.client.render_distance, w.client.chunk_borders
    out = await run_skill(h, STRUCTURE_SEARCH, {"want": "fortress", "max_points": 1}, budget=20_000)
    assert out.reason == "nether.no_structure_signal", (out.reason, out.detail)
    sig = [e for e in events(h, StructureSignal) if e.structure == "spawner"]
    assert sig and sig[-1].bearing_yaw == -90.0 and sig[-1].method == "pie_chart"  # east
    assert not h.coords.snapshot().query(CoordKind.FORTRESS, Dimension.NETHER, include_proposed=True)
    assert w.client.render_distance == rd0 and w.client.chunk_borders == borders0
    prog = events(h, SearchProgress)
    assert prog and not prog[-1].exhausted


async def test_arrival_refuses_outside_a_portal(make_harness, run_skill, nether_box):
    w = nether_box(18, half=8)
    tk.give(w, ("minecraft:cobblestone", 16))
    tk.place_player(w, 0.5, Y, 0.5)
    h = await make_harness(w)
    from rsg.skills.nether import ARRIVAL

    out = await run_skill(h, ARRIVAL, {"wait_ticks": 0}, budget=2000)
    assert out.reason == "nether.not_in_portal", (out.reason, out.detail)
    assert not h.coords.snapshot().query(CoordKind.NETHER_PORTAL, Dimension.NETHER, include_proposed=True)
    assert h.truth.count("minecraft:cobblestone") == 16


async def test_arrival_never_walls_with_netherrack(make_harness, run_skill, nether_box, portal_frame):
    """Only ghast-proof blocks wall the portal: with netherrack alone it stays open (PARTIAL)."""
    from rsg.skills.nether import ARRIVAL

    w = nether_box(19, half=12)
    portal_frame(w, 0, Y, 0)
    tk.give(w, ("minecraft:netherrack", 32))
    tk.place_player(w, 0.5, Y, 0.5, yaw=0.0)
    h = await make_harness(w)
    out = await run_skill(h, ARRIVAL, {"wait_ticks": 0}, budget=4000)
    assert out.reason == "nether.portal_unwalled", (out.reason, out.detail)
    assert h.truth.count("minecraft:netherrack") == 32
    assert w.player.alive


def booth_lava_box(nether_box):
    """Piglins east beyond a lava strip in the floor all along the booth's apron."""
    w = nether_box(20, half=14)
    tk.fill(w, 1, Y - 1, -4, 4, Y - 1, 4, "minecraft:lava")
    tk.fill(w, -4, Y - 1, -4, 4, Y - 1, -1, "minecraft:lava")
    tk.fill(w, -4, Y - 1, 2, 4, Y - 1, 4, "minecraft:lava")
    for i, z in enumerate((-2.5, 0.5, 3.5)):
        w.spawn_mob("piglin", Dimension.NETHER, (8.5, float(Y), z), persistent=True, home=(8, int(z)))
    tk.give(w, ("minecraft:gold_ingot", 16), ("minecraft:cobblestone", 64), ("minecraft:iron_pickaxe", 1))
    tk.wear(w, "minecraft:golden_boots")
    tk.place_player(w, 0.5, Y, 0.5, yaw=-90.0)
    return w


async def test_booth_refuses_a_site_where_items_would_be_lost(make_harness, run_skill, nether_box):
    from rsg.skills.nether import BOOTH_BARTER

    w = booth_lava_box(nether_box)
    h = await make_harness(w)
    out = await run_skill(h, BOOTH_BARTER, {"min_piglins": 3}, budget=6000)
    assert out.reason == "nether.booth_site", (out.reason, out.detail)
    assert h.truth.count("minecraft:cobblestone") == 64 and h.truth.count("minecraft:gold_ingot") == 16
    assert w.player.alive and h.truth.piglins_angered() == 0
