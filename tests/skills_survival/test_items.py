"""Pure item planning: labels, banking sets, spare kits."""

from rsg.skills.survival.items import (
    from_labels,
    irreplaceables_to_bank,
    is_fire_resistance,
    label,
    labels,
    objectives_to_bank,
    parse_label,
    plan_spare_kit,
    shortfall,
)
from rsg.supervisor.signals import parse_contents

PEARL = ("minecraft:ender_pearl", None)
ROD = ("minecraft:blaze_rod", None)
FIRE = ("minecraft:potion", "fire_resistance")
LONG_FIRE = ("minecraft:potion", "long_fire_resistance")
SPLASH_FIRE = ("minecraft:splash_potion", "fire_resistance")
COBBLE = ("minecraft:cobblestone", None)


def test_labels_round_trip_and_match_the_supervisor_parser():
    counts = {PEARL: 12, FIRE: 2, COBBLE: 0, ("modded:thing", None): 1}
    lab = labels(counts)
    assert lab == {"ender_pearl": 12, "modded:thing": 1, "potion[fire_resistance]": 2}
    assert from_labels(lab) == {PEARL: 12, FIRE: 2, ("modded:thing", None): 1}
    assert parse_contents(lab) == from_labels(lab)  # the supervisor reads what we write
    assert label(FIRE) == "potion[fire_resistance]" and parse_label("potion[fire_resistance]") == FIRE
    assert parse_label("Bad Label!") is None
    assert from_labels({"ender_pearl": "x", "rod": -1}) == {}


def test_objectives_keep_one_drinkable_fire_resistance():
    counts = {PEARL: 14, ROD: 0, SPLASH_FIRE: 1, FIRE: 1, LONG_FIRE: 1, COBBLE: 64}
    deposit, keep = objectives_to_bank(counts, keep_fire_resistance=1)
    assert keep == {LONG_FIRE: 1}  # drinkable, longest first
    assert deposit == {PEARL: 14, SPLASH_FIRE: 1, FIRE: 1}
    deposit, keep = objectives_to_bank({PEARL: 3, FIRE: 2}, keep_fire_resistance=0)
    assert keep == {} and deposit == {PEARL: 3, FIRE: 2}
    deposit, keep = objectives_to_bank({PEARL: 3}, keep_fire_resistance=1)
    assert deposit == {PEARL: 3} and keep == {}
    assert is_fire_resistance(SPLASH_FIRE) and not is_fire_resistance(("minecraft:potion", "swiftness"))


def test_irreplaceables_to_bank():
    counts = {PEARL: 2, ROD: 7, ("minecraft:ender_eye", None): 3, COBBLE: 10, ("minecraft:blaze_powder", None): 0}
    assert irreplaceables_to_bank(counts) == {PEARL: 2, ROD: 7, ("minecraft:ender_eye", None): 3}


PICKS = ("minecraft:diamond_pickaxe", "minecraft:iron_pickaxe", "minecraft:stone_pickaxe", "minecraft:golden_pickaxe", "minecraft:wooden_pickaxe")
FOODS = ("minecraft:bread", "minecraft:cooked_beef")
BLOCKS = ("minecraft:cobblestone", "minecraft:dirt")


def kit(counts, **kw):
    args = dict(pickaxes=PICKS, foods=FOODS, blocks=BLOCKS, food_items=4, block_items=16, keep_food_items=4, keep_blocks=16)
    args.update(kw)
    return plan_spare_kit(counts, **args)


def test_spare_kit_full():
    counts = {("minecraft:iron_pickaxe", None): 1, ("minecraft:stone_pickaxe", None): 1, ("minecraft:bread", None): 10, ("minecraft:cooked_beef", None): 2, COBBLE: 64, ("minecraft:white_bed", None): 2}
    p = kit(counts)
    assert p.missing == ()
    assert p.put[("minecraft:stone_pickaxe", None)] == 1 and ("minecraft:iron_pickaxe", None) not in p.put
    assert sum(n for k, n in p.put.items() if k[0] in FOODS) == 4
    assert p.put[COBBLE] == 16 and p.put[("minecraft:white_bed", None)] == 1


def test_spare_kit_never_strips_the_player():
    counts = {("minecraft:iron_pickaxe", None): 1, ("minecraft:bread", None): 5, COBBLE: 20, ("minecraft:white_bed", None): 1}
    p = kit(counts)
    assert set(p.missing) == {"pickaxe", "bed"}
    assert sum(n for k, n in p.put.items() if k[0] in FOODS) == 1  # 5 held, 4 kept
    assert p.put[COBBLE] == 4  # 20 held, 16 kept
    assert kit({}).empty and set(kit({}).missing) == {"pickaxe", "food", "blocks", "bed"}


def test_shortfall():
    assert shortfall({PEARL: 12, ROD: 7}, {PEARL: 12, ROD: 5}) == {ROD: 2}
    assert shortfall({PEARL: 1}, {PEARL: 3}) == {}
