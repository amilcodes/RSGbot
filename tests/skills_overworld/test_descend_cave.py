"""The cave-lava route stops above the 1.16 lava-flooded cave layer and looks down into it.

``overworld.staircase_down`` with ``cave_lava: true`` targets the band just above the flooded
layer (fact ``caves.lava_flood_y_range``: Y 1-10, so feet at Y 11-12), and
``portal.find_lava(cave=True)`` accepts exactly that band: the agent is never level with the
hazard it is looking for. Iron is gathered only at or below its height range.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.skills.overworld import GATHER
from rsg.skills.overworld.descend import StaircaseParams, cave_band, default_band, target_band
from rsg.skills.overworld.facts import FieldFacts
from rsg.skills.portal import FIND_LAVA


def test_cave_band_sits_just_above_the_flooded_layer(full_facts):
    top = FieldFacts(full_facts).cave_lava_y_max
    assert top == 10
    assert cave_band(top) == (11, 12)
    assert target_band(StaircaseParams(cave_lava=True), top, default_band()) == (11, 12)


def test_default_and_explicit_bands():
    assert default_band() == (40, 50)
    assert target_band(StaircaseParams(), 10, (40, 50)) == (40, 50)
    assert target_band(StaircaseParams(target_y_min=55, target_y_max=58), 10, (40, 50)) == (55, 58)
    assert target_band(StaircaseParams(target_y_max=30), 10, (40, 50)) == (30, 30)
    assert target_band(StaircaseParams(target_y_min=45), 10, (40, 50)) == (45, 50)


def test_cave_band_takes_no_explicit_band():
    with pytest.raises(ValidationError):
        StaircaseParams(cave_lava=True, target_y_max=10)


async def test_cave_lava_is_not_searched_from_the_surface(make_harness, run_skill):
    h = await make_harness(flat_world(seed=11))
    out = await run_skill(h, FIND_LAVA, {"cave": True})
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.no_lava"
    assert "just above the flooded layer" in out.detail


async def test_cave_lava_found_looking_down_from_the_band(make_harness, run_skill):
    w = flat_world(seed=12, floor_y=12, half=16)
    # a flooded hollow in the floor: lava sources at Y 10 under an open Y 11, walled by stone
    fill(w, 3, 11, -3, 8, 11, 2, "minecraft:air")
    fill(w, 3, 10, -3, 8, 10, 2, "minecraft:lava")
    h = await make_harness(w)
    out = await run_skill(h, FIND_LAVA, {"cave": True})
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    p = w.player
    assert p.alive and p.health == 20.0 and p.y >= 11.0


async def test_iron_is_never_mined_above_its_height_range(make_harness, run_skill):
    w = flat_world(seed=13)  # feet at Y 70, above the iron range (fact ore.iron_y_range: up to 63)
    for y in (70, 71):
        set_block(w, 3, y, 2, "minecraft:iron_ore")
    give(w, ("minecraft:stone_pickaxe", 1))
    h = await make_harness(w)
    x0, z0 = w.player.x, w.player.z
    out = await run_skill(h, GATHER, {"item": "minecraft:iron_ore", "count": 1})
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.iron_above_range", (out.reason, out.detail)
    assert w.player.inventory.count("minecraft:iron_ore") == 0
    assert abs(w.player.x - x0) < 0.5 and abs(w.player.z - z0) < 0.5  # never walked toward it
    assert w.block_name(w.player.dim, 3, 70, 2) == "minecraft:iron_ore"
