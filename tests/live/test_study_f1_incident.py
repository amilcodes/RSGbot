"""F1 incident fixtures (docs/STUDY_EARLY_GAME.md section 9): the model, from-attempt, the results store."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from rsg.live.incident import IncidentFixture, dump_fixture, load_fixture, save_fixture

MINIMAL = {
    "schema": "rsg/incident@1",
    "id": "test_leafy_tree",
    "incident": {"date": "2026-10-07", "what": "walks round a tree whose leaves hang at head height"},
    "start": {
        "pos": [0.5, 70.0, 0.5],
        "inventory": [{"slot": "hotbar.0", "item": "minecraft:oak_log", "count": 2}, {"slot": "hotbar.1", "item": "minecraft:wooden_axe", "damage": 12}],
    },
    "terrain": {"source": "synthetic", "origin": [0, 70, 0], "blocks": [[6, 0, 0, "minecraft:oak_log"]]},
    "task": {"skill": "overworld.gather", "params": {"item": "minecraft:oak_log", "count": 4}},
    "hazard": [{"kind": "broke", "ids": "#leaves"}],
    "goal": {"oracle": [{"kind": "inventory_gain_min", "item": "#logs", "count": 4}], "completion": {"status": ["succeeded"]}},
    "plan": {"n": 3, "pass_min": 2},
    "fidelity": {"terrain": "synthetic", "position": "recorded"},
}


def test_round_trip_through_yaml(tmp_path):
    fx = load_fixture(MINIMAL)
    p = save_fixture(fx, tmp_path / "f.yaml")
    text = p.read_text()
    assert text.startswith("# incident fixture test_leafy_tree: 2026-10-07")
    back = load_fixture(p)
    assert back == fx and back.sha() == fx.sha()
    assert back.start.counts() == {"minecraft:oak_log": 2, "minecraft:wooden_axe": 1}
    assert back.start.inventory[1].damage == 12
    assert dump_fixture(back) == text


@pytest.mark.parametrize(
    "path,value",
    [
        (("id",), "Bad Id"),
        (("schema",), "rsg/incident@0"),
        (("start", "inventory", 0, "slot"), "hotbar.9"),
        (("start", "inventory", 0, "count"), 65),
        (("start", "inventory", 0, "item"), "oak_log"),
        (("hazard", 0, "kind"), "teleported"),
        (("goal", "completion", "status"), ["green"]),
        (("plan", "pass_min"), 4),
        (("fidelity", "terrain"), "made_up"),
    ],
)
def test_invalid_fixtures_are_refused(path, value):
    doc = copy.deepcopy(MINIMAL)
    cur = doc
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    with pytest.raises(ValidationError):
        load_fixture(doc)


def test_a_slot_used_twice_is_refused():
    doc = copy.deepcopy(MINIMAL)
    doc["start"]["inventory"][1]["slot"] = "hotbar.0"
    with pytest.raises(ValidationError):
        load_fixture(doc)


def test_the_sha_changes_with_the_plan():
    a = load_fixture(MINIMAL)
    doc = copy.deepcopy(MINIMAL)
    doc["plan"]["pass_min"] = 3
    assert load_fixture(doc).sha() != a.sha()
    assert isinstance(a, IncidentFixture) and a.header().startswith("2026-10-07: walks round")
