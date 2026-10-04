"""1.16.1 command builders and feedback parsers."""

import pytest

from rsg.core.units import Dimension
from rsg.validation import commands as C
from rsg.validation.errors import CommandFailed, ReplyParseError


def test_fmt_and_coordinates():
    assert C.fmt(3.0) == "3" and C.fmt(-2) == "-2" and C.fmt(0.125) == "0.125" and C.fmt(1e-7) == "0"
    assert C.xyz(1, 64.5, -3) == "1 64.5 -3"
    with pytest.raises(ValueError):
        C.fmt(float("nan"))
    with pytest.raises(TypeError):
        C.fmt(True)


def test_snbt_and_selectors():
    assert C.snbt({"NoAI": True, "Health": 20.0, "Count": 3, "id": 'a"b'}) == '{NoAI:1b,Health:20d,Count:3,id:"a\\"b"}'
    assert C.snbt([1, 2.5]) == "[1,2.5d]"
    assert C.selector("@e", type="blaze", tag="rsgv", limit=1) == "@e[type=minecraft:blaze,tag=rsgv,limit=1]"
    assert C.selector("@e", nbt={"Item": {"id": "minecraft:ender_eye"}}) == '@e[nbt={Item:{id:"minecraft:ender_eye"}}]'
    assert C.selector("@a") == "@a"


def test_builders_use_1_16_1_syntax():
    assert C.summon("blaze", 1, 2, 3) == 'summon minecraft:blaze 1 2 3 {Tags:["rsgv"]}'
    assert C.summon("blaze", 1, 2, 3, dimension=Dimension.NETHER).startswith("execute in minecraft:the_nether run summon")
    assert C.replaceitem("p", "weapon.offhand", "shield") == "replaceitem entity p weapon.offhand minecraft:shield 1"
    assert C.teleport("p", 1, 2, 3, 90, 10) == "tp p 1 2 3 90 10"
    assert C.setblock(1, 2, 3, "red_bed[part=head]") == "setblock 1 2 3 minecraft:red_bed[part=head] replace"
    assert C.setblock(0, 0, 0, 'spawner{SpawnData:{id:"minecraft:blaze"}}').startswith("setblock 0 0 0 minecraft:spawner{")
    assert C.locate("Stronghold") == "locate stronghold"
    assert C.locate("fortress", at=(0, 64, 0), dimension=Dimension.NETHER) == "execute in minecraft:the_nether positioned 0 64 0 run locate fortress"
    assert C.execute_if_block(1, 2, 3, "obsidian", dimension=Dimension.END) == "execute in minecraft:the_end if block 1 2 3 minecraft:obsidian"
    assert C.clear("p", "ender_pearl", 0) == "clear p minecraft:ender_pearl 0"
    assert C.give("p", "potion", 1, {"Potion": "minecraft:fire_resistance"}) == 'give p minecraft:potion{Potion:"minecraft:fire_resistance"} 1'
    assert C.attribute_base_set("p", "generic.max_health", 60) == "attribute p minecraft:generic.max_health base set 60"
    assert C.gamerule("doFireTick", False) == "gamerule doFireTick false"
    assert C.spreadplayers(10, -5, "p") == "spreadplayers 10 -5 0 1 false p"
    with pytest.raises(ValueError):
        C.difficulty("insane")
    with pytest.raises(ValueError):
        C.clear("p", max_count=0)


def test_entity_data_parsers():
    assert C.parse_entity_number("rsg_agent has the following entity data: 20.0f") == 20.0
    assert C.parse_entity_number("Health on rsg_agent after scale factor of 10 is 195") == 195.0
    assert C.parse_entity_vec3("rsg_agent has the following entity data: [0.5d, 64.0d, -3.25d]") == (0.5, 64.0, -3.25)
    assert C.parse_entity_string('rsg_agent has the following entity data: "minecraft:the_nether"') == "minecraft:the_nether"
    assert C.parse_attribute_value("Value of attribute minecraft:generic.max_health for entity p is 60.0") == 60.0
    with pytest.raises(ReplyParseError):
        C.parse_entity_number("No entity was found")
    with pytest.raises(ReplyParseError):
        C.parse_entity_vec3("x has the following entity data: [1d, 2d]")


def test_query_parsers():
    assert C.parse_time("The time is 13188") == 13188
    assert C.parse_execute_count("Test passed, count: 3") == 3
    assert C.parse_execute_count("Test failed") == 0 and C.parse_execute_count("Test passed") == 1
    loc = C.parse_locate("The nearest stronghold is at [1416, ~, -840] (1630 blocks away)")
    assert (loc.structure, loc.x, loc.y, loc.z, loc.distance) == ("stronghold", 1416, None, -840, 1630)
    assert C.parse_locate("Could not find that structure nearby") is None
    assert C.parse_clear_count("Found 12 matching items on player rsg_agent") == 12
    assert C.parse_clear_count("No items were found on player rsg_agent") == 0
    assert C.parse_score("rsg_agent has 45 [rsgv_dmg]") == 45
    assert C.parse_score("Can't get value of rsgv_dmg for rsg_agent; none is set") is None
    assert C.parse_seed("Seed: [-1234]") == -1234
    assert C.parse_difficulty("The difficulty is Easy") == "easy"
    for bad, fn in (("weird", C.parse_time), ("weird", C.parse_execute_count), ("weird", C.parse_locate), ("weird", C.parse_clear_count), ("weird", C.parse_score)):
        with pytest.raises(ReplyParseError):
            fn(bad)


def test_error_replies_raise():
    r = C.CommandReply("summon foo", "Unknown or incomplete command, see below for error\n...<--[HERE]")
    assert not r.ok
    with pytest.raises(CommandFailed):
        r.raise_for_error()
    assert C.CommandReply("time set 1", "Set the time to 1").raise_for_error().ok


def test_block_box_and_distance():
    assert len(list(C.block_box(0, 0, 0, 1, 1, 1))) == 8
    assert C.horizontal_distance((0, 0), (3, 4)) == 5.0
