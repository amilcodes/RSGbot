"""F1 verdicts (docs/STUDY_EARLY_GAME.md section 9.6): the truth table, unknowns, guards and qualification."""

from __future__ import annotations

import pytest

from rsg.live.verdict import check_predicate, completion_claimed, evaluate, judge, matches, qualify, trial_verdict


@pytest.mark.parametrize(
    "hazard,goal,claimed,want",
    [
        (False, True, True, "unexercised"),
        (False, False, False, "unexercised"),
        (False, False, True, "unexercised"),
        (True, True, True, "passed"),
        (True, True, False, "unclaimed"),
        (True, False, True, "false_claim"),
        (True, False, False, "failed"),
    ],
)
def test_truth_table(hazard, goal, claimed, want):
    assert trial_verdict(hazard=hazard, goal=goal, claimed=claimed) == want


def trace(**kw):
    t = {
        "origin": [0, 70, 0],
        "start": {"pos": [0.5, 70.0, 0.5], "health": 20.0, "inventory": {"minecraft:oak_log": 1}, "tick": 0},
        "samples": [
            {"tick": 10, "pos": [1.5, 70.0, 0.5], "health": 20.0, "alive": True, "fall": 0.0, "inventory": {"minecraft:oak_log": 1}},
            {"tick": 20, "pos": [3.5, 70.0, 0.5], "health": 19.0, "alive": True, "fall": 0.0, "inventory": {"minecraft:oak_log": 5}},
        ],
        "broken": [
            {"pos": [6, 74, 0], "block": "minecraft:oak_log", "by_player": True},
            {"pos": [6, 73, 0], "block": "minecraft:oak_log", "by_player": True},
            {"pos": [6, 72, 0], "block": "minecraft:oak_log", "by_player": True},
            {"pos": [6, 71, 0], "block": "minecraft:oak_log", "by_player": True},
            {"pos": [5, 71, 0], "block": "minecraft:oak_leaves", "by_player": True},
        ],
    }
    t.update(kw)
    return t


FX = {
    "hazard": [{"kind": "broke", "ids": "#logs", "dy_min": 3}],
    "goal": {"oracle": [{"kind": "inventory_gain_min", "item": "#logs", "count": 4}], "completion": {"status": ["succeeded", "partial"], "code": None}},
    "guards": [{"kind": "gain_within_broken", "item": "#logs"}, {"kind": "health_min", "hp": 10}],
}


def test_judge_passes_only_with_hazard_goal_guards_and_claim():
    ok = judge(FX, trace(), {"status": "succeeded", "code": "COUNT_MET"})
    assert ok["verdict"] == "passed", ok
    assert judge(FX, trace(), {"status": "failed", "code": "TIMEOUT"})["verdict"] == "unclaimed"
    assert judge(FX, trace(), None)["verdict"] == "unclaimed"


def test_hazard_never_happened_is_unexercised_not_a_pass():
    low = trace(broken=[{"pos": [6, 70, 0], "block": "minecraft:oak_log", "by_player": True}] * 4)
    j = judge(FX, low, {"status": "succeeded"})
    assert j["verdict"] == "unexercised" and j["goal"] is True


def test_a_claim_without_the_goal_is_a_false_claim():
    t = trace()
    t["samples"][-1]["inventory"] = {"minecraft:oak_log": 2}
    assert judge(FX, t, {"status": "succeeded"})["verdict"] == "false_claim"
    assert judge(FX, t, {"status": "failed"})["verdict"] == "failed"


def test_a_guard_violation_means_the_goal_is_not_met():
    t = trace()
    t["samples"][-1]["inventory"] = {"minecraft:oak_log": 9}  # 8 gained, 4 broken: items from outside the fixture
    j = judge(FX, t, {"status": "succeeded"})
    assert j["verdict"] == "false_claim" and j["guards_held"] is False


def test_unknown_predicates_never_pass_and_are_listed():
    t = trace(broken=None)  # a live oracle trace has no broken-block list
    j = judge(FX, t, {"status": "succeeded"})
    assert j["verdict"] == "unexercised" and "hazard:broke" in j["unknown"]
    fx = {**FX, "hazard": []}
    j2 = judge(fx, t, {"status": "succeeded"})
    assert j2["verdict"] == "false_claim" and "guard:gain_within_broken" in j2["unknown"]


def test_completion_code_must_match_when_required():
    req = {"status": ["failed"], "code": "NO_STANCE_IN_REACH"}
    assert completion_claimed(req, {"status": "failed", "code": "NO_STANCE_IN_REACH"})
    assert not completion_claimed(req, {"status": "failed", "code": "TIMEOUT"})
    assert not completion_claimed(req, {})


def test_predicates_and_matching():
    assert matches("minecraft:spruce_log", "#logs") and matches("oak_log", "minecraft:oak_log|minecraft:birch_log")
    assert not matches("minecraft:oak_leaves", "#logs") and matches("minecraft:rose_bush", "#flowers")
    t = trace()
    assert evaluate("moved_min", {"blocks": 2.5}, t) is True
    assert evaluate("within", {"pos": [3, 0, 0], "radius": 0.6}, t) is True
    assert evaluate("y_at_most", {"dy": -1}, t) is False
    assert evaluate("fell", {"min_blocks": 3}, t) is False
    t["samples"].append({"tick": 30, "pos": [3.5, 66.0, 0.5], "health": 18.0, "alive": True, "fall": 4.1})
    assert evaluate("fell", {"min_blocks": 3}, t) is True and evaluate("y_at_most", {"y": 66}, t) is True
    assert evaluate("health_lost_max", {"hp": 1}, t) is False and evaluate("alive", {}, t) is True
    assert evaluate("max_ticks", {"ticks": 25}, t) is False


def test_live_rows_without_fall_use_the_one_second_y_drop():
    t = {"start": {"pos": [0, 110, 0]}, "samples": [{"pos": [0, 110, 0]}, {"pos": [0, 106.5, 0]}, {"pos": [0, 106, 0]}]}
    assert evaluate("fell", {"min_blocks": 3}, t) is True


def test_check_predicate_rejects_bad_specs():
    assert check_predicate("teleported", {}) and check_predicate("broke", {})
    assert check_predicate("broke", {"ids": "#logs", "height": 3})
    assert check_predicate("y_at_most", {"y": 3, "dy": 1}) and check_predicate("within", {"pos": [1, 2]})
    assert check_predicate("inventory_min", {"item": "#logs", "at": "middle"})
    assert check_predicate("broke", {"ids": "#logs", "dy_min": 3}) is None


def test_qualify_counts_unexercised_apart_and_needs_every_trial():
    q = qualify(5, 3, ["passed", "passed", "unexercised", "passed", "failed"])
    assert q["qualifies"] and q["exercised"] == 4 and q["failures"] == 1
    assert not qualify(5, 3, ["passed", "passed", "passed"])["qualifies"]  # incomplete run
    assert not qualify(4, 3, ["passed", "passed", "unexercised", "unexercised"])["qualifies"]
    with pytest.raises(ValueError):
        qualify(1, 1, ["green"])


def test_an_empty_oracle_goal_never_passes_on_the_agents_claim_alone():
    """Review 2026-10-08 (finding 4): all([]) is True; an empty goal.oracle must not make the claim a pass."""
    import pytest

    from rsg.live.incident import load_fixture

    doc = load_fixture("leaf_blocked_tree_loop").doc()
    doc["goal"]["oracle"], doc["guards"], doc["hazard"] = [], [], []
    with pytest.raises(ValueError, match="goal.oracle needs at least one predicate"):
        load_fixture(doc)
    doc["draft"] = True
    fx = load_fixture(doc)  # a from-attempt draft may leave it empty (run-sim refuses drafts)
    t = {"origin": [0, 64, 0], "start": {"pos": [0, 64, 0], "inventory": {}}, "samples": [], "broken": []}
    j = judge(fx, t, {"status": "succeeded", "code": None})
    assert j["verdict"] == "false_claim" and j["goal"] is False and "goal:no oracle predicate" in j["unknown"]
    j = judge(doc, t, {"status": "succeeded", "code": None})  # the JSON document path too
    assert j["verdict"] != "passed"


# --- when the hazard counts (review 2026-10-08, finding 5) ---------------------------------------------------------------


def _hz_doc(**extra):
    from rsg.live.incident import load_fixture

    doc = load_fixture("leaf_blocked_tree_loop").doc()
    doc["hazard"] = [{"kind": "within", "pos": [1, 0, 1], "radius": 1.8}]  # 1.41 b from the start feet
    doc.update(extra)
    return doc


def _walk_trace(pts):
    st = {"pos": [0.5, 75.0, 0.5], "inventory": {"minecraft:oak_log": 0}, "health": 20.0, "tick": 0}
    rows = [{"tick": i + 1, "pos": p, "alive": True, "health": 20.0} for i, p in enumerate(pts)]
    rows[-1]["inventory"] = {"minecraft:oak_log": 5}
    return {"origin": [0, 75, 0], "start": st, "samples": rows, "broken": [{"pos": [4, 75, -2], "block": "minecraft:oak_log", "by_player": True}] * 5}


def test_a_hazard_true_at_the_start_must_be_declared():
    import pytest

    from rsg.live.incident import load_fixture

    doc = _hz_doc()
    doc["terrain"]["origin"] = [0, 75, 0]
    doc["start"]["pos"] = [0.5, 75.0, 0.5]
    with pytest.raises(ValueError, match="already holds at the start state"):
        load_fixture(doc)
    assert load_fixture({**doc, "hazard_at_start": True}).hazard_at_start


def test_a_hazard_true_only_at_the_start_does_not_count_unless_declared():
    doc = _hz_doc()
    doc["draft"] = True  # (a draft skips the load-time check; judge applies the rule to any document)
    t = _walk_trace([[0.6, 75.0, 0.6], [5.5, 75.0, 5.5]])  # walks away from the hazard cell
    j = judge(doc, t, {"status": "succeeded", "code": None})
    assert j["hazard"] is False and j["verdict"] == "unexercised" and j["checks"][0]["why"].startswith("already true at the start")
    j = judge({**doc, "hazard_at_start": True}, t, {"status": "succeeded", "code": None})
    assert j["hazard"] is True and j["verdict"] == "passed"


def test_a_substituted_hazard_block_makes_the_trial_unexercised():
    doc = _hz_doc(hazard=[{"kind": "broke", "ids": "#logs"}], hazard_blocks=["minecraft:rose_bush", "#flowers"])
    t = _walk_trace([[2.5, 75.0, 0.5]])
    subs = {"minecraft:rose_bush": {"as": "minecraft:grass", "count": 2}}
    j = judge(doc, t, {"status": "succeeded", "code": None}, substituted=subs)
    assert j["verdict"] == "unexercised" and "hazard:substituted minecraft:rose_bush" in j["unknown"]
    assert judge(doc, t, {"status": "succeeded", "code": None}, substituted={"minecraft:snow": {}})["verdict"] == "passed"


def test_every_library_fixtures_hazard_is_false_at_its_start_unless_declared():
    from rsg.live.incident import library

    fxs = {fx.id: fx for fx in library()}  # load_fixture enforces it; this names the declared ones
    assert {i for i, fx in fxs.items() if fx.hazard_at_start} == {"crouch_noop_loop", "snowy_peak_descent_falls"}
    assert fxs["rose_bush_lava_false_alarm"].hazard_blocks == ["minecraft:rose_bush", "minecraft:poppy"]


def test_the_rose_bush_fixture_is_unexercised_in_the_sim():
    """The hazard (a pixel false alarm on red flower pixels) cannot happen in the sim: rose_bush / poppy compile to grass."""
    import asyncio

    from rsg.knowledge.facts import load_fact_base
    from rsg.live.incident import load_fixture, run_trial

    fx = load_fixture("rose_bush_lava_false_alarm")
    t = asyncio.run(run_trial(fx, 0, facts=load_fact_base(include_overlays=False)))
    assert "minecraft:rose_bush" in t["substituted"]
    j = judge(fx, t["trace"], t["completion"], substituted=t["substituted"])
    assert j["verdict"] == "unexercised" and j["hazard"] is False, j
