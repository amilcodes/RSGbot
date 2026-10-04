"""Tiny synthetic sources for importer tests (offline only; no Mojang or minecraft-data content).

The synthetic data pack uses the 1.16.1 JSON *format* with a handful of hand-written route
recipes, tags, recipe advancements and two loot tables whose closed-form summaries are easy
to compute by hand. The synthetic minecraft-data checkout uses deliberately unusual food
numbers (``SYNTHETIC_FOODS``) so a test can prove that imported values, not the seed, are used.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from .datapack import DATA_ROOT

SYNTHETIC_RECIPES: dict[str, dict[str, Any]] = {
    "oak_planks": {"type": "minecraft:crafting_shapeless", "group": "planks", "ingredients": [{"tag": "minecraft:oak_logs"}], "result": {"item": "minecraft:oak_planks", "count": 4}},
    "spruce_planks": {"type": "minecraft:crafting_shapeless", "group": "planks", "ingredients": [{"tag": "minecraft:spruce_logs"}], "result": {"item": "minecraft:spruce_planks", "count": 4}},
    "stick": {"type": "minecraft:crafting_shaped", "pattern": ["#", "#"], "key": {"#": {"tag": "minecraft:planks"}}, "result": {"item": "minecraft:stick", "count": 4}},
    "crafting_table": {"type": "minecraft:crafting_shaped", "pattern": ["##", "##"], "key": {"#": {"tag": "minecraft:planks"}}, "result": {"item": "minecraft:crafting_table"}},
    "wooden_pickaxe": {"type": "minecraft:crafting_shaped", "pattern": ["XXX", " # ", " # "], "key": {"#": {"item": "minecraft:stick"}, "X": {"tag": "minecraft:planks"}}, "result": {"item": "minecraft:wooden_pickaxe"}},
    "stone_pickaxe": {"type": "minecraft:crafting_shaped", "pattern": ["XXX", " # ", " # "], "key": {"#": {"item": "minecraft:stick"}, "X": {"tag": "minecraft:stone_tool_materials"}}, "result": {"item": "minecraft:stone_pickaxe"}},
    "furnace": {"type": "minecraft:crafting_shaped", "pattern": ["###", "# #", "###"], "key": {"#": {"tag": "minecraft:stone_crafting_materials"}}, "result": {"item": "minecraft:furnace"}},
    "bucket": {"type": "minecraft:crafting_shaped", "pattern": ["# #", " # "], "key": {"#": {"item": "minecraft:iron_ingot"}}, "result": {"item": "minecraft:bucket"}},
    "flint_and_steel": {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:iron_ingot"}, {"item": "minecraft:flint"}], "result": {"item": "minecraft:flint_and_steel"}},
    "iron_pickaxe": {"type": "minecraft:crafting_shaped", "pattern": ["XXX", " # ", " # "], "key": {"#": {"item": "minecraft:stick"}, "X": {"item": "minecraft:iron_ingot"}}, "result": {"item": "minecraft:iron_pickaxe"}},
    "shield": {"type": "minecraft:crafting_shaped", "pattern": ["WoW", "WWW", " W "], "key": {"W": {"tag": "minecraft:planks"}, "o": {"item": "minecraft:iron_ingot"}}, "result": {"item": "minecraft:shield"}},
    "white_bed": {"type": "minecraft:crafting_shaped", "group": "bed", "pattern": ["###", "XXX"], "key": {"#": {"item": "minecraft:white_wool"}, "X": {"tag": "minecraft:planks"}}, "result": {"item": "minecraft:white_bed"}},
    "oak_boat": {"type": "minecraft:crafting_shaped", "group": "boat", "pattern": ["# #", "###"], "key": {"#": {"item": "minecraft:oak_planks"}}, "result": {"item": "minecraft:oak_boat"}},
    "iron_ingot": {"type": "minecraft:smelting", "ingredient": {"item": "minecraft:iron_ore"}, "result": "minecraft:iron_ingot", "experience": 0.7, "cookingtime": 200},
    "iron_ingot_from_nuggets": {"type": "minecraft:crafting_shaped", "group": "iron_ingot", "pattern": ["###", "###", "###"], "key": {"#": {"item": "minecraft:iron_nugget"}}, "result": {"item": "minecraft:iron_ingot"}},
    "iron_nugget": {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:iron_ingot"}], "result": {"item": "minecraft:iron_nugget", "count": 9}},
    "iron_ingot_from_blasting": {"type": "minecraft:blasting", "ingredient": {"item": "minecraft:iron_ore"}, "result": "minecraft:iron_ingot", "experience": 0.7, "cookingtime": 100},
    "armor_dye": {"type": "minecraft:crafting_special_armordye"},
    "torch": {"type": "minecraft:crafting_shaped", "pattern": ["X", "#"], "key": {"X": [{"item": "minecraft:coal"}, {"item": "minecraft:charcoal"}], "#": {"item": "minecraft:stick"}}, "result": {"item": "minecraft:torch", "count": 4}},
    "blaze_powder": {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:blaze_rod"}], "result": {"item": "minecraft:blaze_powder", "count": 2}},
    "ender_eye": {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:ender_pearl"}, {"item": "minecraft:blaze_powder"}], "result": {"item": "minecraft:ender_eye"}},
    "unrelated_thing": {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:dirt"}], "result": {"item": "minecraft:coarse_dirt"}},
}

SYNTHETIC_TAGS: dict[str, list[str]] = {
    "oak_logs": ["minecraft:oak_log", "minecraft:oak_wood"],
    "spruce_logs": ["minecraft:spruce_log"],
    "logs_that_burn": ["#minecraft:oak_logs", "#minecraft:spruce_logs"],
    "logs": ["#minecraft:logs_that_burn"],
    "planks": ["minecraft:oak_planks", "minecraft:spruce_planks"],
    "beds": ["minecraft:white_bed", "minecraft:red_bed"],
    "boats": ["minecraft:oak_boat", "minecraft:spruce_boat"],
    "stone_tool_materials": ["minecraft:cobblestone", "minecraft:blackstone"],
    "stone_crafting_materials": ["minecraft:cobblestone", "minecraft:blackstone"],
    "coals": ["minecraft:coal", "minecraft:charcoal"],
}

SYNTHETIC_ADVANCEMENTS: dict[str, dict[str, Any]] = {
    "building_blocks/oak_planks": {
        "rewards": {"recipes": ["minecraft:oak_planks"]},
        "criteria": {
            "has_logs": {"trigger": "minecraft:inventory_changed", "conditions": {"items": [{"tag": "minecraft:oak_logs"}]}},
            "has_the_recipe": {"trigger": "minecraft:recipe_unlocked", "conditions": {"recipe": "minecraft:oak_planks"}},
        },
    },
    "transportation/oak_boat": {
        "rewards": {"recipes": ["minecraft:oak_boat"]},
        "criteria": {
            "in_water": {"trigger": "minecraft:enter_block", "conditions": {"block": "minecraft:water"}},
            "has_the_recipe": {"trigger": "minecraft:recipe_unlocked", "conditions": {"recipe": "minecraft:oak_boat"}},
        },
    },
    "misc/bucket": {
        "rewards": {"recipes": ["minecraft:bucket"]},
        "criteria": {"has_iron_ingot": {"trigger": "minecraft:inventory_changed", "conditions": {"items": [{"item": "minecraft:iron_ingot"}]}}},
    },
}

SYNTHETIC_LOOT: dict[str, dict[str, Any]] = {
    "chests/buried_treasure": {
        "type": "minecraft:chest",
        "pools": [
            {"rolls": 1, "entries": [{"type": "minecraft:item", "name": "minecraft:heart_of_the_sea"}]},
            {
                "rolls": {"min": 5.0, "max": 8.0, "type": "minecraft:uniform"},
                "entries": [
                    {"type": "minecraft:item", "weight": 20, "name": "minecraft:iron_ingot", "functions": [{"function": "minecraft:set_count", "count": {"min": 1.0, "max": 4.0, "type": "minecraft:uniform"}}]},
                    {"type": "minecraft:item", "weight": 10, "name": "minecraft:gold_ingot", "functions": [{"function": "minecraft:set_count", "count": {"min": 1.0, "max": 4.0, "type": "minecraft:uniform"}}]},
                    {"type": "minecraft:item", "weight": 5, "name": "minecraft:tnt", "functions": [{"function": "minecraft:set_count", "count": {"min": 1.0, "max": 2.0, "type": "minecraft:uniform"}}]},
                ],
            },
        ],
    },
    "gameplay/piglin_bartering": {
        "type": "minecraft:barter",
        "pools": [
            {
                "rolls": 1,
                "entries": [
                    {"type": "minecraft:item", "weight": 20, "name": "minecraft:ender_pearl", "functions": [{"function": "minecraft:set_count", "count": {"min": 4.0, "max": 8.0, "type": "minecraft:uniform"}}]},
                    {"type": "minecraft:item", "weight": 10, "name": "minecraft:potion", "functions": [{"function": "minecraft:set_nbt", "tag": "{Potion:\"minecraft:fire_resistance\"}"}]},
                    {"type": "minecraft:item", "weight": 393, "name": "minecraft:gravel", "functions": [{"function": "minecraft:set_count", "count": {"min": 8.0, "max": 16.0, "type": "minecraft:uniform"}}]},
                ],
            }
        ],
    },
    "entities/blaze": {
        "type": "minecraft:entity",
        "pools": [
            {
                "rolls": 1,
                "entries": [
                    {
                        "type": "minecraft:item",
                        "name": "minecraft:blaze_rod",
                        "functions": [
                            {"function": "minecraft:set_count", "count": {"min": 0.0, "max": 1.0, "type": "minecraft:uniform"}},
                            {"function": "minecraft:looting_enchant", "count": {"min": 0.0, "max": 1.0}},
                        ],
                    }
                ],
                "conditions": [{"condition": "minecraft:killed_by_player"}],
            }
        ],
    },
}


def write_synthetic_datapack(root: Path | str) -> Path:
    """Write the synthetic pack under ``root/data/minecraft`` (mcmeta checkout layout); returns ``root``."""
    root = Path(root)
    base = root / DATA_ROOT
    for files, sub in ((SYNTHETIC_RECIPES, "recipes"), (SYNTHETIC_ADVANCEMENTS, "advancements/recipes"), (SYNTHETIC_LOOT, "loot_tables")):
        for rel, doc in files.items():
            p = base / sub / f"{rel}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    for name, values in SYNTHETIC_TAGS.items():
        p = base / "tags" / "items" / f"{name}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"replace": False, "values": values}), encoding="utf-8")
    (root / "version.json").write_text(json.dumps({"id": "1.16.1", "name": "1.16.1"}), encoding="utf-8")
    return root


def write_synthetic_jar(path: Path | str, *, version: str = "1.16.1") -> Path:
    """A zip that passes JarAssetSource's version check and carries the synthetic data pack."""
    path = Path(path)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("version.json", json.dumps({"id": version, "name": version}))
        for rel, doc in SYNTHETIC_RECIPES.items():
            z.writestr(f"{DATA_ROOT}/recipes/{rel}.json", json.dumps(doc))
        for rel, doc in SYNTHETIC_ADVANCEMENTS.items():
            z.writestr(f"{DATA_ROOT}/advancements/recipes/{rel}.json", json.dumps(doc))
        for rel, doc in SYNTHETIC_LOOT.items():
            z.writestr(f"{DATA_ROOT}/loot_tables/{rel}.json", json.dumps(doc))
        for name, values in SYNTHETIC_TAGS.items():
            z.writestr(f"{DATA_ROOT}/tags/items/{name}.json", json.dumps({"replace": False, "values": values}))
    return path


SYNTHETIC_FOODS: list[dict[str, Any]] = [
    # deliberately unusual numbers: a test proves these, not the research seed, reach FoodTable
    {"id": 1, "name": "bread", "foodPoints": 7, "saturation": 7.5},
    {"id": 2, "name": "cooked_beef", "foodPoints": 8, "saturation": 12.8},
    {"id": 3, "name": "rotten_flesh", "foodPoints": 4, "saturation": 0.8},
]


def write_synthetic_minecraft_data(root: Path | str, *, enderman_height: float = 2.9) -> Path:
    """A minimal minecraft-data checkout (``root/data/dataPaths.json`` + four JSON files)."""
    data = Path(root) / "data"
    (data / "pc" / "1.16.1").mkdir(parents=True, exist_ok=True)
    (data / "pc" / "1.16").mkdir(parents=True, exist_ok=True)
    (data / "dataPaths.json").write_text(
        json.dumps({"pc": {"1.16.1": {"items": "pc/1.16.1", "blocks": "pc/1.16.1", "foods": "pc/1.16", "entities": "pc/1.16.1"}}}),
        encoding="utf-8",
    )
    items = [
        {"id": 1, "name": "stone", "stackSize": 64},
        {"id": 2, "name": "wooden_pickaxe", "stackSize": 1},
        {"id": 3, "name": "stone_pickaxe", "stackSize": 1},
        {"id": 4, "name": "bread", "stackSize": 64},
        {"id": 5, "name": "ender_pearl", "stackSize": 16},
    ]
    blocks = [
        {"id": 1, "name": "stone", "hardness": 1.5, "resistance": 6.0, "diggable": True, "harvestTools": {"2": True, "3": True}},
        {"id": 2, "name": "cobblestone", "hardness": 2.0, "resistance": 6.0, "diggable": True, "harvestTools": {"2": True, "3": True}},
        {"id": 3, "name": "bedrock", "hardness": None, "resistance": 3600000.0, "diggable": False},
        {"id": 4, "name": "dirt", "hardness": 0.5, "resistance": 0.5, "diggable": True},
    ]
    entities = [
        {"id": 1, "name": "enderman", "width": 0.6, "height": enderman_height, "type": "mob"},
        {"id": 2, "name": "wither_skeleton", "width": 0.7, "height": 2.4, "type": "mob"},
    ]
    (data / "pc" / "1.16.1" / "items.json").write_text(json.dumps(items), encoding="utf-8")
    (data / "pc" / "1.16.1" / "blocks.json").write_text(json.dumps(blocks), encoding="utf-8")
    (data / "pc" / "1.16.1" / "entities.json").write_text(json.dumps(entities), encoding="utf-8")
    (data / "pc" / "1.16" / "foods.json").write_text(json.dumps(SYNTHETIC_FOODS), encoding="utf-8")
    return Path(root)
