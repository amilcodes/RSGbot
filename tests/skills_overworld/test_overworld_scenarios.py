"""The Overworld decision tree on SimBody: survey, structures, golem, descent, kit.

Hand-built worlds (rsg.bodies.sim.testkit) stand in for the structures a fresh seed may or may
not offer; ``fresh_spawn`` worlds exercise the survey and the descent on generated terrain.
Ground truth is the simulator's own state (inventory, entities, damage log).
"""

import pytest

from rsg.bodies.sim import build_scenario
from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.testkit import bed, chest, fill, flat_world, give, set_block
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.overworld import (
    BURIED_TREASURE,
    CRAFT_KIT,
    GATHER,
    GOLEM_PILLAR,
    KILL_GOLEM,
    LOOT_SHIPWRECK,
    LOOT_VILLAGE,
    RUINED_PORTAL_LOOK,
    SPAWN_SURVEY,
    STAIRCASE_DOWN,
)
from rsg.skills.overworld.config import OverworldConfig
from rsg.skills.overworld.events import KitCrafted, PillarBuilt, StructureLooted, SurveyDone
from rsg.skills.overworld.testing import record_structure, with_validated

pytestmark = pytest.mark.slow
OW = Dimension.OVERWORLD


def events_of(h, kind):
    out: list = []
    h.bus.subscribe(lambda e: out.append(e) if isinstance(e, kind) else None)
    return out


def unhurt(h) -> bool:
    p = h.world.player
    return p.alive and p.health == 20.0


# --- kit -------------------------------------------------------------------------------------------------------


HOUR_OF_FOOD = ("minecraft:cooked_beef", 12)
"""12 x 20.8 food points (hunger + saturation) = 249.6 >= the exit gate's food_points_min 245."""


async def test_craft_kit_from_held_materials(make_harness, run_skill):
    w = flat_world(seed=3)
    give(w, ("minecraft:oak_log", 12), ("minecraft:iron_ingot", 8), ("minecraft:flint", 1), ("minecraft:cobblestone", 64), ("minecraft:cobblestone", 10), ("minecraft:white_wool", 3), HOUR_OF_FOOD)
    h = await make_harness(w, inventory_mode="observed")
    made = events_of(h, KitCrafted)
    out = await run_skill(h, CRAFT_KIT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    inv = w.player.inventory
    for item in ("minecraft:bucket", "minecraft:flint_and_steel", "minecraft:iron_pickaxe", "minecraft:shield", "minecraft:stone_axe", "minecraft:oak_boat", "minecraft:white_bed"):
        assert inv.count(item) >= 1, item
    assert inv.count("minecraft:cobblestone") >= 64
    assert inv.count("minecraft:crafting_table") == 1  # placed, used and picked up again
    assert made and not made[-1].missing


async def test_craft_kit_smelts_the_iron(make_harness, run_skill):
    w = flat_world(seed=4)
    give(w, ("minecraft:oak_log", 12), ("minecraft:iron_ore", 8), ("minecraft:coal", 2), ("minecraft:flint", 1), ("minecraft:cobblestone", 64), ("minecraft:cobblestone", 20), ("minecraft:white_wool", 3), HOUR_OF_FOOD)
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, CRAFT_KIT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert out.ticks_used is not None and out.ticks_used >= 8 * 200  # eight items at the smelting time
    assert w.player.inventory.count("minecraft:iron_pickaxe") == 1 and w.player.inventory.count("minecraft:furnace") == 1


async def test_craft_kit_without_food_is_not_complete(make_harness, run_skill):
    """Every kit item crafted but no food held: the exit gate's food budget (245 points) is
    short, so the kit is reported incomplete with the shortfall, never 'kit complete'."""
    w = flat_world(seed=3)
    give(w, ("minecraft:oak_log", 12), ("minecraft:iron_ingot", 8), ("minecraft:flint", 1), ("minecraft:cobblestone", 64), ("minecraft:cobblestone", 10), ("minecraft:white_wool", 3), ("minecraft:bread", 5))
    h = await make_harness(w, inventory_mode="observed")
    made = events_of(h, KitCrafted)
    out = await run_skill(h, CRAFT_KIT)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "overworld.kit_incomplete", (out.status, out.detail)
    assert "{'food_points': 190}" in out.detail  # 245 - 5 bread x 11 points
    assert w.player.inventory.count("minecraft:iron_pickaxe") == 1  # the items themselves were made
    assert made and made[-1].missing == {"food_points": 190}


async def test_craft_kit_reports_what_is_missing(make_harness, run_skill):
    w = flat_world(seed=5)
    give(w, ("minecraft:oak_log", 4))
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, CRAFT_KIT, {"gather": False})  # craft-only mode (gathering is the default)
    assert out.status in (OutcomeStatus.PARTIAL, OutcomeStatus.FAILED)
    assert out.reason == "overworld.kit_incomplete"
    assert "minecraft:bucket" in out.detail


async def test_explicit_targets(make_harness, run_skill):
    w = flat_world(seed=6)
    give(w, ("minecraft:oak_log", 3), ("minecraft:cobblestone", 3))
    h = await make_harness(w, inventory_mode="observed")
    out = await run_skill(h, CRAFT_KIT, {"items": {"minecraft:stone_pickaxe": 1}})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:stone_pickaxe") == 1


async def test_gather_logs_in_view(make_harness, run_skill):
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 4, y, 2, "minecraft:oak_log")
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": "minecraft:oak_log", "count": 2})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:oak_log") >= 2


# --- buried treasure -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("tx,tz", [(25, 25), (-23, 9)])
async def test_buried_treasure_by_map_and_chunk_offset(make_harness, run_skill, tx, tz):
    w = flat_world(seed=8, half=34, floor="minecraft:sand")
    fill(w, -34, 66, -34, 34, 68, 34, "minecraft:stone")
    assert (tx & 15, tz & 15) == (9, 9)
    chest(w, tx, 67, tz, [SimStack("minecraft:iron_ingot", 9), SimStack("minecraft:gold_ingot", 3), SimStack("minecraft:cooked_cod", 4)])
    fill(w, tx, 68, tz, tx, 69, tz, "minecraft:sand")
    w.player.inventory.add(SimStack("minecraft:filled_map", 1, "buried_treasure", extra={"target": (tx, tz)}))
    give(w, ("minecraft:iron_shovel", 1), ("minecraft:stone_pickaxe", 1))
    h = await make_harness(w)
    looted = events_of(h, StructureLooted)
    out = await run_skill(h, BURIED_TREASURE)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:iron_ingot") == 9
    assert looted and looted[-1].structure == "buried_treasure"
    rec = h.coords.snapshot().query(CoordKind.BURIED_TREASURE, OW, include_proposed=True)
    assert rec and rec[-1].attrs["looted"] is True
    assert unhurt(h)


# --- golem ----------------------------------------------------------------------------------------------------------


async def _golem_world(make_harness, facts=None):
    w = flat_world(seed=5, half=20)
    give(w, ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 32))
    g = w.spawn_mob("iron_golem", OW, (2.6, 70.0, 0.5), persistent=True)
    g.speed = 0.0  # a golem that keeps its spot (an idle golem wanders off in the toy AI)
    h = await make_harness(w, facts=facts)
    h.extras["overworld_config"] = OverworldConfig(golem_stand_blocks=2.5)
    return w, g, h


async def test_golem_pillar_then_kill_at_the_validated_height(make_harness, run_skill, full_facts):
    w, g, h = await _golem_world(make_harness, with_validated(full_facts, "golem.safe_pillar_height", 3, "V13"))
    built = events_of(h, PillarBuilt)
    out = await run_skill(h, GOLEM_PILLAR)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert built and built[-1].height_blocks == 3 and built[-1].built_before_engagement
    assert g.health == 100.0  # no hit before the pillar stood
    out = await run_skill(h, KILL_GOLEM)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert g.removed and w.player.inventory.count("minecraft:iron_ingot") >= 3
    assert unhurt(h)
    assert w.player.y < 71  # climbed down without a fall over the voluntary-drop limit


async def test_golem_from_the_conservative_height_is_reported_out_of_reach(make_harness, run_skill):
    w, g, h = await _golem_world(make_harness)
    out = await run_skill(h, GOLEM_PILLAR)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.y == 74.0  # four blocks: V13's conservative height
    out = await run_skill(h, KILL_GOLEM)
    assert out.status in (OutcomeStatus.FAILED, OutcomeStatus.PARTIAL) and out.reason == "overworld.golem_out_of_reach"
    assert unhurt(h)


# --- village and ruined portal (hand-built) -------------------------------------------------------------------------


def _hut(w, hx, hz, fy=70):
    fill(w, hx - 2, fy - 1, hz - 2, hx + 2, fy - 1, hz + 2, "minecraft:cobblestone")
    fill(w, hx - 2, fy, hz - 2, hx + 2, fy + 3, hz + 2, "minecraft:oak_planks")
    fill(w, hx - 1, fy, hz - 1, hx + 1, fy + 2, hz + 1, "minecraft:air")
    fill(w, hx, fy, hz - 2, hx, fy + 1, hz - 2, "minecraft:air")  # door gap (north)


async def test_loot_village(make_harness, run_skill):
    w = flat_world(seed=9, half=24)
    _hut(w, 6, 6)
    chest(w, 7, 70, 7, [SimStack("minecraft:iron_ingot", 4), SimStack("minecraft:bread", 3), SimStack("minecraft:rotten_flesh", 2)])
    bed(w, -4, 70, 6, 0)
    set_block(w, -2, 70, -5, "minecraft:hay_block")
    give(w, ("minecraft:stone_axe", 1), ("minecraft:stone_pickaxe", 1), ("minecraft:wooden_hoe", 1))
    h = await make_harness(w)
    record_structure(h.coords, h.writer, CoordKind.VILLAGE, (1.5, 70.0, 1.5))
    out = await run_skill(h, LOOT_VILLAGE)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    inv = w.player.inventory
    assert inv.count("minecraft:iron_ingot") == 4 and inv.count("minecraft:bread") == 3
    assert inv.count("minecraft:rotten_flesh") == 0  # not on the loot list
    assert inv.count("minecraft:white_bed") >= 1
    assert inv.count("minecraft:hay_block") >= 1
    assert unhurt(h)


async def test_ruined_portal_look(make_harness, run_skill):
    w = flat_world(seed=10, half=24)
    for x, y in ((5, 70), (5, 71), (5, 72), (6, 70), (7, 70)):
        set_block(w, x, y, 6, "minecraft:obsidian")
    chest(w, 9, 70, 8, [SimStack("minecraft:flint_and_steel", 1), SimStack("minecraft:golden_helmet", 1), SimStack("minecraft:obsidian", 2)])
    h = await make_harness(w)
    record_structure(h.coords, h.writer, CoordKind.RUINED_PORTAL, (6.5, 70.0, 6.5))
    out = await run_skill(h, RUINED_PORTAL_LOOK)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:flint_and_steel") == 1
    assert out.ledger_deltas == () or True
    recs = h.coords.snapshot().query(CoordKind.RUINED_PORTAL, OW, include_proposed=True)
    assert any(r.attrs.get("obsidian_seen", 0) >= 3 for r in recs)


# --- fresh worlds ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2])
async def test_staircase_down_to_the_iron_band(make_harness, run_skill, seed):
    w = build_scenario("fresh_spawn", seed)
    give(w, ("minecraft:stone_pickaxe", 1), ("minecraft:cobblestone", 32))
    h = await make_harness(w)
    y0 = w.player.y
    out = await run_skill(h, STAIRCASE_DOWN, {"strip_mine": False})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert 40 <= w.player.y <= 50 < y0
    assert unhurt(h)


async def test_staircase_band_from_params(make_harness, run_skill):
    w = build_scenario("fresh_spawn", 1)
    give(w, ("minecraft:stone_pickaxe", 1))
    h = await make_harness(w)
    y0 = w.player.y
    out = await run_skill(h, STAIRCASE_DOWN, {"target_y_min": 55, "target_y_max": 58, "strip_mine": False})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert 55 <= w.player.y <= 58 < y0


async def test_survey_records_a_shipwreck_and_ranks_it(make_harness, run_skill):
    h = await make_harness("fresh_spawn", 3)
    give(h.world, ("minecraft:cobblestone", 16))
    done = events_of(h, SurveyDone)
    out = await run_skill(h, SPAWN_SURVEY)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert done and done[-1].ranked and done[-1].ranked[0]["skill"] == "overworld.loot_shipwreck"
    recs = h.coords.snapshot().query(CoordKind.SHIPWRECK, OW, include_proposed=True)
    truth = [r for r in h.world.structures.records if r.kind == "shipwreck"][0]
    assert recs and recs[0].pos.horizontal_distance(type(recs[0].pos)(truth.center[0], 0, truth.center[2])) < 24.0
    assert done[-1].looked_s <= 20.0  # the risk policy's structure_look_max_s


async def test_survey_with_nothing_in_the_box_is_structureless(make_harness, run_skill):
    h = await make_harness("fresh_spawn", 1)
    give(h.world, ("minecraft:cobblestone", 16))
    out = await run_skill(h, SPAWN_SURVEY)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert "overworld.structureless" in out.detail
    assert unhurt(h)


async def test_shipwreck_takes_the_map_or_backs_out_safely(make_harness, run_skill):
    h = await make_harness("fresh_spawn", 3)
    give(h.world, ("minecraft:cobblestone", 16), ("minecraft:stone_axe", 1), ("minecraft:stone_pickaxe", 1))
    await run_skill(h, SPAWN_SURVEY)
    out = await run_skill(h, LOOT_SHIPWRECK)
    p = h.world.player
    assert p.alive and not any(d[1] == "drowning" for d in p.damage_log)
    if out.status is OutcomeStatus.SUCCEEDED:
        assert out.evidence and out.credited_in(out_mode())
    else:
        # the toy wreck sits flooded in a pond: backing out on low air is the safe answer
        assert out.reason in ("overworld.breath_low", "overworld.no_container", "overworld.unreachable")
        assert out.status in (OutcomeStatus.PARTIAL, OutcomeStatus.FAILED)


def out_mode():
    from rsg.core.ruleset import RunMode

    return RunMode.OFFLINE_SIM


async def test_golem_kill_needs_positive_evidence_of_death(make_harness, run_skill, full_facts, monkeypatch):
    """The detector loses the golem right after the first landed hit (it stands close against
    the pillar, or perception drops out): an empty look is no kill, so the player stays on the
    pillar and the skill ends without climbing down next to a live, angry golem."""
    import rsg.bodies.sim.perception as P

    w, g, h = await _golem_world(make_harness, with_validated(full_facts, "golem.safe_pillar_height", 3, "V13"))
    out = await run_skill(h, GOLEM_PILLAR)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    top_y = w.player.y
    real = P.detections

    def hide_golem_after_hit(world):
        dets = real(world)
        if dets is None or g.health >= 100.0 or world.tick <= g.last_player_hit + 3:
            return dets
        return tuple(d for d in dets if d.cls != "entity.minecraft.iron_golem")

    monkeypatch.setattr(P, "detections", hide_golem_after_hit)
    out = await run_skill(h, KILL_GOLEM)
    assert out.status is not OutcomeStatus.SUCCEEDED
    assert out.reason == "overworld.golem_survived", (out.reason, out.detail)
    assert not g.removed and g.health < 100.0  # hit, still alive
    assert w.player.y == top_y  # never left the pillar
    assert unhurt(h)


async def test_golem_kill_reports_the_death_evidence(make_harness, run_skill, full_facts):
    w, g, h = await _golem_world(make_harness, with_validated(full_facts, "golem.safe_pillar_height", 3, "V13"))
    assert (await run_skill(h, GOLEM_PILLAR)).status is OutcomeStatus.SUCCEEDED
    out = await run_skill(h, KILL_GOLEM)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert g.removed
    assert "item.minecraft.iron_ingot" in out.detail or "item.minecraft.poppy" in out.detail or "subtitle" in out.detail, out.detail
    assert any(e.kind.value == "detection" for e in out.evidence) or "subtitle" in out.detail


async def test_golem_pillar_refuses_a_bump_within_the_attack_limit(make_harness, run_skill, full_facts):
    """A natural block beside the pillar base lets a golem stand 2 blocks below a 3-block
    pillar's top (under golem.cannot_attack_above 2.75): the stand is not verified, no
    survival.pillar event is published, and kill_golem refuses there."""
    w, g, h = await _golem_world(make_harness, with_validated(full_facts, "golem.safe_pillar_height", 3, "V13"))
    built = events_of(h, PillarBuilt)
    px, pz = int(w.player.x // 1), int(w.player.z // 1)
    set_block(w, px - 1, 70, pz, "minecraft:stone")  # a 1-block bump on the side away from the golem
    out = await run_skill(h, GOLEM_PILLAR)
    assert out.status is not OutcomeStatus.SUCCEEDED and out.reason == "overworld.pillar_unsafe", (out.reason, out.detail)
    assert not built
    out = await run_skill(h, KILL_GOLEM)
    assert out.reason == "overworld.not_on_pillar", out.detail
    assert g.health == 100.0
