"""The Commander DSL: clause grammar, program validation, wire schemas (docs/COMMANDER.md 5)."""

import json

import pytest

from rsg.commander.dsl import (
    OPS,
    DslError,
    format_args,
    parse_args,
    parse_expect,
    parse_guard,
    parse_landmark,
    parse_program,
    parse_target,
    program_wire_schema,
)
from rsg.commander.prompts import EXAMPLES
from rsg.commander.testing import program


def test_targets_parse_and_round_trip():
    assert parse_target("L3").kind == "landmark"
    assert parse_target("spot:t0").spot == "t0"
    assert parse_target("mark:c").mark == "C"
    assert parse_target("cell:E2").cell == "e2"
    t = parse_target("xyz:-961/64/12.5")
    assert t.xyz == (-961.0, 64.0, 12.5) and parse_target(t.clause()) == t
    b = parse_target("bearing:90/20")
    assert b.bearing_deg == 90 and b.distance == 20
    for bad in ("cell:z9", "mark:Q", "xyz:1/2", "bearing:200", "nowhere", "spot:x1"):
        with pytest.raises(DslError):
            parse_target(bad)


def test_guards_and_expects():
    g = parse_guard("no_progress(6s,1b)")
    assert (g.guard, g.seconds, g.blocks, g.effect) == ("no_progress", 6.0, 1.0, "fail")
    d = parse_guard("item_at_least(cobblestone,6):done")
    assert d.effect == "done" and d.item == "minecraft:cobblestone" and d.n == 6
    assert parse_guard("night").guard == "night"
    assert parse_guard(g.clause()) == g and parse_guard(d.clause()) == d
    with pytest.raises(DslError, match="only for item_at_least"):
        parse_guard("health_below(8):done")
    with pytest.raises(DslError, match="takes 2"):
        parse_guard("no_progress(6s)")
    with pytest.raises(DslError, match="unknown guard"):
        parse_guard("teleport(1)")
    e = parse_expect("has_item(#logs,4)")
    assert e.item == "#logs" and e.n == 4
    assert parse_expect("near(spot:t0,4)").target.spot == "t0"
    assert parse_expect("dimension(nether)").dimension == "minecraft:the_nether"
    assert parse_expect("fields_ok(vitals,f3)").fields == ("vitals", "f3")
    with pytest.raises(DslError):
        parse_expect("y_between(70,60)")


def test_args_are_typed_strictly():
    a = parse_args("craft", "items=wooden_pickaxe:1,stick:4")
    assert a["items"] == (("minecraft:wooden_pickaxe", 1), ("minecraft:stick", 4)) and a["gather"] is False
    assert parse_args("approach", "target=mark:B stop_within=3 expect_block=#logs")["stop_within"] == 3.0
    assert parse_args("mine_down", "")["target_y_min"] == 55
    with pytest.raises(DslError, match="missing argument item"):
        parse_args("gather", "count=4")
    with pytest.raises(DslError, match="unknown argument"):
        parse_args("gather", "item=oak_log count=4 speed=fast")
    with pytest.raises(DslError, match="out of range"):
        parse_args("walk_bearing", "yaw_deg=90 blocks=500")
    with pytest.raises(DslError, match="integer"):
        parse_args("gather", "item=oak_log count=2.5")
    u = parse_args("use_skill", 'skill=overworld.loot_village chests=2 params={"beds":true}')
    assert u == {"skill": "overworld.loot_village", "params": {"beds": True, "chests": 2}}
    assert "items=wooden_pickaxe:1" in format_args("craft", parse_args("craft", "items=wooden_pickaxe:1"))


def test_program_compact_form_and_rejections():
    good = program({"op": "gather", "args": "item=#logs count=5", "budget_s": 60, "guards": ["no_progress(20s,1b)"], "expect": ["has_item(#logs,5)"]})
    pr = parse_program(json.dumps(good))
    assert pr.ok and pr.program.steps[0].guards[0].guard == "no_progress"
    # NaN anywhere is a rejection (never coerced)
    assert not parse_program(json.dumps(good).replace('"confidence": 0.8', '"confidence": NaN')).ok
    bad = program({"op": "fly", "args": ""}, {"op": "gather", "args": "item=oak_log count=1", "budget_s": 9999}, {"op": "craft", "args": "items=stick:1", "on_fail": "skip"})
    pr = parse_program(json.dumps(bad))
    assert not pr.ok
    text = " | ".join(pr.errors)
    assert "unknown op 'fly'" in text and "exceeds the gather maximum" in text and "skip" not in text
    # on_fail skip on a non-optional op is read as replan (a warning), never a repair round
    sk = parse_program(json.dumps(program({"op": "craft", "args": "items=stick:1", "budget_s": 40, "on_fail": "skip"})))
    assert sk.ok and sk.program.steps[0].on_fail == "replan" and "read as replan" in sk.warnings[0]
    assert parse_program(json.dumps(program({"op": "spawn_survey", "args": "", "budget_s": 30, "on_fail": "skip"}))).program.steps[0].on_fail == "skip"
    six = program(*[{"op": "wait", "args": "seconds=1", "budget_s": 2}] * 6)
    assert any("at most 5" in e for e in parse_program(json.dumps(six)).errors)
    assert not parse_program("not json at all").ok
    # a fenced answer is the one lossless repair
    assert parse_program("```json\n" + json.dumps(good) + "\n```").ok


def test_program_typed_form():
    obj = {
        "intent": "t", "confidence": 0.9, "escalate": False, "strategy_change": False, "strategy": None, "landmarks": [], "replan_if": [],
        "steps": [{"op": "goto", "args_json": json.dumps({"target": "xyz:10/64/20", "tol": 2}), "why": "x", "budget_s": 30,
                   "guards": [{"guard": "no_progress", "effect": "fail", "hp": None, "n": None, "cls": None, "blocks": 2, "seconds": 8, "y": None, "item": None, "center": None}],
                   "expect": [{"expect": "has_item", "item": "oak_log", "n": 2, "target": None, "blocks": None, "dimension": None, "block": None, "milestone": None, "lo": None, "hi": None, "kind": None, "fields": None}],
                   "on_fail": "replan", "serves": None}],
    }
    pr = parse_program(json.dumps(obj), form="typed")
    assert pr.ok, pr.errors
    st = pr.program.steps[0]
    assert st.args["target"].xyz == (10.0, 64.0, 20.0) and st.guards[0].seconds == 8 and st.expect[0].item == "minecraft:oak_log"


def test_wire_schemas_are_closed_and_list_every_op():
    for form in ("compact", "typed"):
        s = program_wire_schema(form)
        json.dumps(s)
        assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
        step = s["properties"]["steps"]["items"]
        assert step["properties"]["op"]["enum"] == list(OPS)
        assert set(step["required"]) == set(step["properties"])


def test_the_prompt_examples_are_valid_programs():
    texts = []
    for chunk in EXAMPLES.split("\n\n"):
        i = chunk.find("{")
        if i >= 0:
            texts.append(chunk[i:])
    assert len(texts) == 6
    for t in texts:
        pr = parse_program(t)
        assert pr.ok, (t[:80], pr.errors)


def test_landmark_clause():
    lm = parse_landmark("name=birch_cluster kind=trees target=mark:B")
    assert lm.name == "birch_cluster" and lm.target.mark == "B"
    with pytest.raises(DslError):
        parse_landmark("name=a kind=b")
