"""F1 compile-sim (docs/STUDY_EARLY_GAME.md section 9.4): a fixture becomes a SimWorld block by block and slot by slot."""

from __future__ import annotations

import copy

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.incident import compile_world, sim_block, world_from_fixture
from rsg.core.units import Dimension

OW = Dimension.OVERWORLD

DOC = {
    "schema": "rsg/incident@1",
    "id": "test_world",
    "incident": {"date": "2026-10-07", "what": "test"},
    "site": {"dimension": "minecraft:overworld"},
    "start": {
        "pos": [-614.46, 75.0, 726.47],
        "yaw": -119.1,
        "pitch": 5.1,
        "health": 14.0,
        "food": 17,
        "day_time": 5678,
        "selected": 2,
        "inventory": [
            {"slot": "hotbar.0", "item": "minecraft:oak_log", "count": 6},
            {"slot": "hotbar.2", "item": "minecraft:wooden_pickaxe", "count": 1, "damage": 17},
            {"slot": "main.4", "item": "minecraft:stick", "count": 2},
            {"slot": "offhand", "item": "minecraft:shield", "count": 1, "damage": 3},
        ],
    },
    "terrain": {
        "source": "synthetic",
        "origin": [-615, 75, 726],
        "base": {"kind": "flat", "floor": "minecraft:grass_block", "under": "minecraft:dirt", "half": 8, "clear": 20},
        "fills": [[3, 0, -1, 5, 2, 1, "minecraft:stone"]],
        "blocks": [[6, 0, 0, "minecraft:spruce_log"], [6, 1, 0, "minecraft:spruce_log"], [5, 1, 0, "minecraft:spruce_leaves"],
                   [2, 0, 2, "minecraft:rose_bush"], [1, 0, 3, "minecraft:snow"], [-2, 0, 0, "minecraft:andesite"]],
    },
    "task": {"skill": "overworld.gather", "params": {"item": "minecraft:oak_log", "count": 1}},
}


def test_blocks_fills_and_substitutions():
    w, rep = compile_world(DOC, seed=3)
    assert rep["offset"] == [-615, 0, 726] and rep["origin"] == [-615, 75, 726]
    assert w.block_name(OW, 6, 75, 0) == "minecraft:spruce_log" and w.block_name(OW, 5, 76, 0) == "minecraft:spruce_leaves"
    assert w.block_name(OW, 4, 77, 0) == "minecraft:stone"  # the fill
    assert w.block_name(OW, 0, 74, 0) == "minecraft:grass_block" and w.block_name(OW, 0, 73, 0) == "minecraft:dirt"  # the flat base
    assert w.block_name(OW, 2, 75, 2) == "minecraft:grass" and w.block_name(OW, 1, 75, 3) == "minecraft:air"
    assert w.block_name(OW, -2, 75, 0) == "minecraft:stone"
    assert rep["substituted"] == {"minecraft:rose_bush": {"as": "minecraft:grass", "count": 1}, "minecraft:snow": {"as": "minecraft:air", "count": 1}, "minecraft:andesite": {"as": "minecraft:stone", "count": 1}}


def test_player_state_and_inventory_slot_by_slot():
    w = world_from_fixture(DOC, seed=0)
    p = w.player
    assert (round(p.x, 2), p.y, round(p.z, 2)) == (0.54, 75.0, 0.47) and (p.yaw, p.pitch) == (-119.1, 5.1)
    assert p.health == 14.0 and p.hunger == 17 and w.day_time == 5678
    inv = p.inventory
    assert (inv.main[0].item, inv.main[0].count) == ("minecraft:oak_log", 6)
    assert (inv.main[2].item, inv.main[2].damage) == ("minecraft:wooden_pickaxe", 17)
    assert inv.main[1] is None and (inv.main[13].item, inv.main[13].count) == ("minecraft:stick", 2)
    assert (inv.offhand.item, inv.offhand.damage) == ("minecraft:shield", 3) and inv.selected == 2
    assert w.scenario_meta["incident"] == "test_world"


def test_golden_and_capture_terrain():
    doc = copy.deepcopy(DOC)
    doc["terrain"] = {"source": "golden", "origin": [-615, 75, 726], "base": {"kind": "none"}, "golden": {"instance": 2, "set": "s1_clean", "anchor": "x"}}
    with pytest.raises(ValueError):
        compile_world(doc)
    golden = {(-615 + dx, 74, 726 + dz): "minecraft:grass_block" for dx in range(-3, 4) for dz in range(-3, 4)}
    golden[(-612, 75, 726)] = "minecraft:birch_log"
    w, rep = compile_world(doc, golden=golden)
    assert w.block_name(OW, 3, 75, 0) == "minecraft:birch_log" and w.block_name(OW, 0, 74, 0) == "minecraft:grass_block"
    assert w.block_name(OW, 0, 75, 0) == "minecraft:air" and rep["blocks_placed"] == 50
    cap = copy.deepcopy(DOC)
    cap["terrain"] = {"source": "capture", "origin": [-615, 75, 726], "base": {"kind": "none"}, "blocks": [[0, -1, 0, "minecraft:stone"], [2, 2, 2, "minecraft:oak_leaves"]]}
    w2, _ = compile_world(cap)
    assert w2.block_name(OW, 0, 74, 0) == "minecraft:stone" and w2.block_name(OW, 2, 77, 2) == "minecraft:oak_leaves"
    assert w2.block_name(OW, 1, 75, 1) == "minecraft:air"  # the capture box is cleared: air is omitted from captures


def test_sim_block_rules():
    known = {"minecraft:oak_log": 1, "minecraft:stone": 2}
    assert sim_block("minecraft:oak_log", known) == "minecraft:oak_log" and sim_block("minecraft:acacia_log", known) == "minecraft:oak_log"
    assert sim_block("minecraft:jungle_leaves", known) == "minecraft:oak_leaves" and sim_block("minecraft:poppy", known) == "minecraft:grass"
    assert sim_block("minecraft:oak_log[axis=y]", known) == "minecraft:oak_log" and sim_block("minecraft:diamond_ore", known) == "minecraft:stone"


async def test_an_observed_harness_reads_the_compiled_hotbar():
    w = world_from_fixture(DOC, seed=0)
    h = await SimHarness.create(w, inventory_mode="observed")
    await h.views.refresh()
    assert h.world is w and w.player.inventory.count("minecraft:oak_log") == 6
