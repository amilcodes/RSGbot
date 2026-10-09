"""F1 compile-practice (docs/STUDY_EARLY_GAME.md section 9.4): validated scenario / kit overrides and command lines only."""

from __future__ import annotations

import copy
import json

import pytest

from rsg.live.incident import load_fixture
from rsg.practice.command_policy import required_channels
from rsg.practice.errors import PracticeBadRequest
from rsg.practice.incident_setup import check_command, compile_practice, fill_tiles, write_practice
from rsg.practice.scenarios import KIT_ID_RE, SCENARIO_ID_RE

DOC = {
    "schema": "rsg/incident@1",
    "id": "test_practice",
    "incident": {"date": "2026-10-07", "what": "test", "attempt": "S1_wood_to_stone/x"},
    "site": {"dimension": "minecraft:overworld"},
    "start": {"pos": [-614.459, 75.098, 726.47], "yaw": -119.1, "pitch": 5.1, "health": 14.0, "food": 17, "day_time": 25678,
              "inventory": [{"slot": "hotbar.0", "item": "minecraft:oak_log", "count": 6},
                            {"slot": "hotbar.1", "item": "minecraft:wooden_pickaxe", "damage": 17},
                            {"slot": "offhand", "item": "minecraft:stone_axe"}]},
    "terrain": {"source": "synthetic", "origin": [-615, 75, 726], "base": {"kind": "flat", "half": 4, "clear": 6},
                "fills": [[3, 0, -1, 5, 2, 1, "minecraft:stone"]], "blocks": [[6, 0, 0, "minecraft:oak_log[axis=y]"], [5, 1, 0, "minecraft:oak_leaves"]]},
    "task": {"skill": "overworld.gather", "params": {"item": "minecraft:oak_log", "count": 4}, "budget_ticks": 1200},
    "goal": {"oracle": [{"kind": "inventory_gain_min", "item": "#logs", "count": 4}]},
}


def test_scenario_kit_and_commands():
    out = compile_practice(load_fixture(DOC))
    sc, kit, cmds = out["scenario"], out["kit"], out["commands"]
    assert SCENARIO_ID_RE.match(sc["id"]) and KIT_ID_RE.match(kit["id"]) and sc["kit"] == kit["id"] == "incident_test_practice"
    assert sc["procedure"] == "static" and sc["day_time"] == 1678 and sc["player"]["health"] == 14.0 and sc["player"]["food"] == 17
    assert sc["time_limit_s"] == 120 and sc["fail"] == [{"kind": "event", "event": "death"}]
    assert kit["items"] == [{"slot": "hotbar.0", "item": "minecraft:oak_log", "count": 6},
                            {"slot": "hotbar.1", "item": "minecraft:wooden_pickaxe", "nbt": "{Damage:17}"},
                            {"slot": "offhand", "item": "minecraft:stone_axe"}]
    assert "tool durability unknown in the fixture: the kit gives new tools" in out["notes"]
    assert cmds[0] == "/rsgp scenario start incident.test_practice" and cmds[-1] == "/tp @p -614.459 75.098 726.47 -119.1 5.1"
    assert "/setblock -609 75 726 minecraft:oak_log[axis=y] replace" in cmds and "/fill -612 75 725 -610 77 727 minecraft:stone replace" in cmds
    for c in cmds:
        assert check_command(c) == c and required_channels(c) == frozenset()


def test_golden_and_none_terrain_emit_no_block_commands():
    for src in ("golden", "none"):
        d = copy.deepcopy(DOC)
        d["terrain"] = {"source": src, "origin": [-615, 75, 726], "golden": {"instance": 1, "set": "s1_clean", "anchor": "a"} if src == "golden" else None}
        out = compile_practice(load_fixture(d))
        assert [c.split(" ")[0] for c in out["commands"]] == ["/rsgp", "/tp"] and out["notes"]


@pytest.mark.parametrize(
    "cmd",
    [
        "/tp @a 0 70 0",
        "/setblock 0 70 0 minecraft:stone replace; /op x",
        "/setblock 0 70 0 minecraft:stone\n/seed",
        "/execute run seed",
        "/rsgp tick freeze",
        "/rsgp scenario start Incident.X",
        "/give @p minecraft:diamond 64",
        "/fill 0 0 0 1 1 1 minecraft:stone",
        "/setblock 0 70 0 stone replace",
        "/function rsg:anything",
    ],
)
def test_only_validated_shapes_pass(cmd):
    with pytest.raises(PracticeBadRequest):
        check_command(cmd)


def test_injection_through_the_fixture_is_refused():
    for path, value in ((("terrain", "blocks"), [[0, 0, 0, "minecraft:stone run seed"]]), (("start", "inventory"), [{"slot": "hotbar.0", "item": "minecraft:stone}"}])):
        d = copy.deepcopy(DOC)
        d[path[0]][path[1]] = value
        with pytest.raises(PracticeBadRequest):
            compile_practice(d)


def test_fill_tiles_respect_the_limit():
    tiles = fill_tiles(-40, 60, -40, 40, 100, 40)
    assert all((t[3] - t[0] + 1) * (t[4] - t[1] + 1) * (t[5] - t[2] + 1) <= 32768 for t in tiles)
    assert sum((t[3] - t[0] + 1) * (t[4] - t[1] + 1) * (t[5] - t[2] + 1) for t in tiles) == 81 * 41 * 81
    big = fill_tiles(0, 0, 0, 299, 0, 199)
    assert all((t[3] - t[0] + 1) * (t[5] - t[2] + 1) <= 32768 for t in big) and sum((t[3] - t[0] + 1) * 200 for t in big) == 300 * 200


def test_write_practice(tmp_path):
    out = compile_practice(load_fixture(DOC))
    paths = write_practice(out, tmp_path)
    assert json.loads(open(paths["scenario"]).read())["id"] == "incident.test_practice"
    assert open(paths["commands"]).read().splitlines() == out["commands"]
