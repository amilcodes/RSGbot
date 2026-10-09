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


# -- the results store and run-sim ------------------------------------------------------------------------------------------

import os

from rsg.live.incident import PlanMissing, ResultsStore, outcome_completion, run_sim, source_identity

BARE = {
    "schema": "rsg/incident@1",
    "id": "test_bare_trunk",
    "incident": {"date": "2026-10-08", "what": "a bare trunk in the open (control)"},
    "start": {"pos": [0.5, 70.0, 0.5]},
    "terrain": {"source": "synthetic", "origin": [0, 70, 0], "base": {"kind": "flat", "half": 12, "clear": 16, "floor": "minecraft:stone"},
                "blocks": [[4, dy, 2, "minecraft:oak_log"] for dy in range(4)]},
    "task": {"skill": "overworld.gather", "params": {"item": "minecraft:oak_log", "count": 2}, "budget_ticks": 1200},
    "hazard": [{"kind": "within", "pos": [4, 0, 2], "radius": 3.5}],
    "goal": {"oracle": [{"kind": "inventory_gain_min", "item": "#logs", "count": 2}], "completion": {"status": ["succeeded"]}},
    "guards": [{"kind": "alive"}, {"kind": "gain_within_broken", "item": "#logs"}],
    "plan": {"n": 1, "pass_min": 1},
}

IDENT = {"head": "abc", "dirty": [], "dirty_sha": {}, "tree": "t1"}


def test_results_need_a_declared_plan_first(tmp_path):
    fx = load_fixture(BARE)
    st = ResultsStore(tmp_path, fx.id)
    with pytest.raises(PlanMissing):
        st.append("r1", {"fixture_sha": fx.sha(), "verdict": "passed"})
    assert not st.results.exists()
    st.declare(fx, n=2, pass_min=2, seeds=[0, 1], arm="off", flags={}, identity=IDENT, run_id="r1")
    with pytest.raises(ValueError):
        st.declare(fx, n=2, pass_min=2, seeds=[0, 1], arm="off", flags={}, identity=IDENT, run_id="r1")
    with pytest.raises(PlanMissing):
        st.append("r1", {"fixture_sha": "other", "verdict": "passed"})
    st.append("r1", {"fixture_sha": fx.sha(), "verdict": "failed"})
    st.append("r1", {"fixture_sha": fx.sha(), "verdict": "passed"})
    with pytest.raises(PlanMissing):
        st.append("r1", {"fixture_sha": fx.sha(), "verdict": "passed"})  # beyond the declared n: no retry to green
    st.declare(fx, n=1, pass_min=1, seeds=[0], arm="off", flags={}, identity=IDENT, run_id="r2")
    st.append("r2", {"fixture_sha": fx.sha(), "verdict": "passed"})
    runs = st.runs()
    assert [r["run_id"] for r in runs] == ["r1", "r2"]
    assert runs[0]["summary"]["failures"] == 1 and not runs[0]["summary"]["qualifies"] and runs[1]["summary"]["qualifies"]
    assert [r["trial"] for r in st.result_rows()] == [0, 1, 0]


def test_source_identity_names_head_and_tree():
    a = source_identity()
    assert a["head"] and len(a["tree"]) == 16 and a["files"] > 100 and isinstance(a["dirty"], list)
    assert source_identity()["tree"] == a["tree"]


def test_outcome_completion_maps_statuses():
    from rsg.core.outcome import Outcome, OutcomeStatus

    from types import SimpleNamespace

    assert outcome_completion(SimpleNamespace(status=OutcomeStatus.SUCCEEDED, reason="core.ok", detail=""))["status"] == "succeeded"
    assert outcome_completion(SimpleNamespace(status=OutcomeStatus.UNVERIFIED, reason="core.ok", detail=""))["status"] == "unverified"
    c = outcome_completion(Outcome(call_id="c", skill="s", status=OutcomeStatus.FAILED, reason="core.timeout", detail="x"))
    assert c["status"] == "failed" and c["code"] == "TIMEOUT"


async def test_run_sim_judges_declared_trials_and_records_the_source(tmp_path):
    fx = load_fixture(BARE)
    before = os.environ.get("RSG__COMMANDER__COLLECT_LOOP")
    res = await run_sim(fx, root=tmp_path, flags={"collect_loop": True, "pending_drops": False}, arm="r4", identity=IDENT)
    assert os.environ.get("RSG__COMMANDER__COLLECT_LOOP") == before  # the arm's env is restored
    assert res["counts"]["passed"] == 1 and res["qualifies"], res
    st = ResultsStore(tmp_path, fx.id)
    plan, row = st.plan_rows()[0], st.result_rows()[0]
    assert plan["flags"] == {"collect_loop": True, "pending_drops": False} and plan["source"]["head"] == "abc" and plan["fixture_sha"] == fx.sha()
    assert row["verdict"] == "passed" and row["completion"]["status"] == "succeeded" and row["head"] == "abc" and row["tree"] == "t1"
    assert {c["kind"]: c["result"] for c in row["checks"]} == {"within": True, "inventory_gain_min": True, "alive": True, "gain_within_broken": True}


async def test_run_sim_refuses_drafts_and_missing_terrain(tmp_path):
    doc = copy.deepcopy(BARE)
    doc["draft"] = True
    with pytest.raises(ValueError, match="draft"):
        await run_sim(load_fixture(doc), root=tmp_path, identity=IDENT)
    doc = copy.deepcopy(BARE)
    doc["terrain"] = {"source": "none", "origin": [0, 70, 0]}
    with pytest.raises(ValueError, match="terrain"):
        await run_sim(load_fixture(doc), root=tmp_path, identity=IDENT)
    assert not (tmp_path / "test_bare_trunk" / "plans.jsonl").exists()


def test_sim_params_move_absolute_targets_with_the_scene():
    from rsg.live.incident import resolve_skill, sim_params

    assert sim_params({"x": -622.0, "z": 738.0, "tol": 3.0}, -632, 727) == {"x": 10.0, "z": 11.0, "tol": 3.0}
    assert sim_params({"item": "minecraft:oak_log", "count": 5}, -632, 727) == {"item": "minecraft:oak_log", "count": 5}
    assert resolve_skill("direct.prims").spec.name == "direct.prims"
    with pytest.raises(KeyError):
        resolve_skill("nether.bastion_loot")


def test_r1_receipt_rows_match_the_f1_parser():
    """docs/STUDY_EARLY_GAME.md 10.4: F1 reads receipts only as JSON; R1's Receipt.row() must parse."""
    from rsg.skills.receipt import Measure, Receipt

    r = Receipt(call_id="c1", skill="overworld.gather", status="partial", code="FRUITLESS_ROUTES", reason="core.ok",
                measures=(Measure("gained.oak_log", 2, "items"), Measure("routes.fruitless", 5, "routes", confirmed=False)), unconfirmed=("routes.fruitless",))
    row = json.loads(json.dumps(r.row()))
    got = parse_receipt_row(row)
    assert got == {"status": "partial", "code": "FRUITLESS_ROUTES", "skill": "overworld.gather", "call_id": "c1",
                   "measures": {"gained.oak_log": 2, "routes.fruitless": 5}, "unconfirmed": ["routes.fruitless"]}
