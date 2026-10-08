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


# -- from-attempt on a trimmed copy of attempt 20261007-162022-commander ----------------------------------------------------

import json
import shutil
from pathlib import Path

from rsg.live.incident import failure_events, from_attempt, parse_receipt_row, slots_from_counts

ATTEMPT = Path(__file__).parent / "data" / "study_f1_attempt" / "S1_wood_to_stone" / "20261007-162022-commander"


def _rows(name):
    return [json.loads(x) for x in (ATTEMPT / name).read_text().splitlines() if x.strip()]


def test_failure_events_list_the_leaf_blocked_gather_timeout():
    ev = failure_events(ATTEMPT)
    kinds = [(e["kind"], e["detail"]) for e in ev]
    assert ("skill_finished", "overworld.gather failed core.timeout (1201 ticks)") in kinds
    assert all(e["detail"] != "overworld.gather cancelled core.preempted (186 ticks)" for e in ev)  # an alarm's preemption is not the skill's failure
    assert [e["index"] for e in ev] == list(range(len(ev))) and ev == sorted(ev, key=lambda e: e["t"])


def test_from_attempt_takes_the_state_at_the_start_of_the_failing_skill():
    fx = from_attempt(ATTEMPT)
    assert fx.draft and fx.id.startswith("20261007_162022_commander")
    ev = fx.source.event
    assert ev["skill"] == "overworld.gather" and ev["reason"] == "core.timeout"
    started = [r for r in _rows("decisions.jsonl") if r["kind"] == "skill_started" and r["t"] <= ev["t"]][-1]
    sample = [r for r in _rows("oracle.jsonl") if r["wall"] <= started["t"]][-1]
    assert tuple(fx.start.pos) == tuple(sample["pos"]) and fx.start.yaw == sample["yaw"] and fx.start.food == sample["food"]
    assert fx.start.counts() == {k: v for k, v in sample["inventory"].items() if v}
    assert fx.task.skill == "overworld.gather" and fx.task.params == {"item": "minecraft:oak_log", "count": 5} and fx.task.budget_ticks == 1200
    assert fx.site.scenario == "spawn.structureless" and fx.site.variant == 1 and fx.site.kind == "scenario"
    assert fx.terrain.source == "none" and any("terrain" in n for n in fx.needs_live) and fx.fidelity["terrain"] == "unknown"
    assert fx.fidelity["durability"] == "unknown" and fx.fidelity["day_time"] == "estimated"
    first = _rows("oracle.jsonl")[0]
    assert fx.start.day_time == (1000 + sample["igt_ticks"] - first["igt_ticks"]) % 24000
    assert fx.incident.attempt == "S1_wood_to_stone/20261007-162022-commander" and fx.incident.date == "2026-10-07"
    assert fx.goal.oracle[0].kind == "inventory_gain_min" and fx.guards[1].kind == "gain_within_broken"


def test_at_igt_and_event_choose_other_moments():
    ev = failure_events(ATTEMPT)
    alarm = next(e for e in ev if e["kind"] == "alarm_raised")
    fx = from_attempt(ATTEMPT, event=alarm["index"], fixture_id="low_air_moment")
    assert fx.id == "low_air_moment" and "alarm.low_air" in fx.incident.what
    igt = [r for r in _rows("oracle.jsonl") if r.get("igt_used_s")][5]["igt_used_s"]
    fx2 = from_attempt(ATTEMPT, at_igt=igt, fixture_id="at_igt")
    assert fx2.incident.igt_s == igt and fx2.source.moment == f"--at IGT {igt}s"
    with pytest.raises(ValueError):
        from_attempt(ATTEMPT, event=999)


def test_a_captured_terrain_and_an_anchor_site_are_used(tmp_path):
    d = tmp_path / "S1_wood_to_stone" / "x-commander"
    shutil.copytree(ATTEMPT, d)
    fx0 = from_attempt(d)
    ox, oy, oz = fx0.terrain.origin
    (d / "incident_blocks.jsonl").write_text(json.dumps({"t": 1.0, "radius": 8, "blocks": [{"pos": [ox + 2, oy + 3, oz - 1], "id": "minecraft:oak_leaves"}]}) + "\n")
    fx = from_attempt(d)
    assert fx.terrain.source == "capture" and fx.terrain.blocks == [(2, 3, -1, "minecraft:oak_leaves")] and fx.fidelity["terrain"] == "recorded"
    (d / "incident_blocks.jsonl").unlink()
    setup = json.loads((d / "setup.json").read_text())
    setup["anchor"] = {"set": "s1_clean", "id": "oak_forest"}
    (d / "setup.json").write_text(json.dumps(setup))
    fx = from_attempt(d)
    assert fx.site.kind == "anchor" and fx.terrain.source == "golden" and fx.terrain.golden == {"instance": 1, "set": "s1_clean", "anchor": "oak_forest"}


def test_hud_slots_and_tool_stacks():
    slots, note = slots_from_counts({"minecraft:oak_log": 70, "minecraft:stick": 2, "minecraft:wooden_pickaxe": 2}, ["minecraft:stick", None, "minecraft:oak_log"] + [None] * 6)
    by = {s.slot: (s.item, s.count, s.source) for s in slots}
    assert by["hotbar.0"] == ("minecraft:stick", 2, "oracle+hud") and by["hotbar.2"] == ("minecraft:oak_log", 64, "oracle+hud")
    assert sorted(c for (i, c, _s) in by.values() if i == "minecraft:wooden_pickaxe") == [1, 1]  # tools: one per slot
    assert sum(c for (i, c, _s) in by.values() if i == "minecraft:oak_log") == 70 and "durability unknown" in note


def test_receipt_rows_are_read_as_json_only():
    row = {"kind": "receipt", "v": 1, "call_id": "c1", "skill": "overworld.gather", "status": "partial", "code": "FRUITLESS_ROUTES",
           "measures": [{"name": "gained.oak_log", "value": 2, "unit": "items", "confirmed": True}], "unconfirmed": ["result"]}
    r = parse_receipt_row(row)
    assert r["status"] == "partial" and r["code"] == "FRUITLESS_ROUTES" and r["measures"] == {"gained.oak_log": 2}
    assert parse_receipt_row({"kind": "line"}) is None and parse_receipt_row({**row, "v": 2}) is None


def test_failed_receipts_are_failure_events(tmp_path):
    import time

    d = tmp_path / "S1_wood_to_stone" / "r-commander"
    shutil.copytree(ATTEMPT, d)
    epoch0 = time.mktime(time.strptime("2026-10-07T16:20:22", "%Y-%m-%dT%H:%M:%S"))
    rows = [{"t": epoch0 + 900.0, "kind": "receipt", "v": 1, "call_id": "c9", "skill": "overworld.gather", "status": "failed", "code": "NO_STANCE_IN_REACH", "reason": "overworld.no_stand"},
            {"t": epoch0 + 901.0, "kind": "receipt", "v": 1, "call_id": "c10", "skill": "overworld.gather", "status": "succeeded", "code": "COUNT_MET"}]
    (d / "commander.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    ev = [e for e in failure_events(d) if e["kind"] == "receipt"]
    assert len(ev) == 1 and "[NO_STANCE_IN_REACH]" in ev[0]["detail"] and abs(ev[0]["wall_s"] - 900.0) < 0.01
