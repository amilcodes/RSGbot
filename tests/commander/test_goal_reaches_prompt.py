"""The scenario plan (goal rationale) reaches the model whole: every cut on its way (the live agent's
segment_goal, the replay's, the packet's goal line) keeps all of it (live 2026-10-17: a 300-character cut
left WASTES_gold_to_pearls with only its opening sentence)."""
from __future__ import annotations

import json

from rsg.commander.memory import quote
from rsg.commander.packet import GOAL_CHARS
from rsg.commander.replay import _segment_goal
from rsg.live.spec import CATALOGUE


def test_every_scenario_plan_fits_the_goal_line():
    long = [(sid, len(s.goal.rationale or "")) for sid, s in CATALOGUE.items() if len(f"{s.goal.rationale} (exit gate: {s.exit_gate.describe()})") > GOAL_CHARS]
    assert not long, long


def test_the_gold_plan_reaches_the_goal_line_whole():
    goal, _, _ = _segment_goal("WASTES_gold_to_pearls")
    line = json.loads(quote(goal, GOAL_CHARS))
    for part in ("1) Gold", "2) Ingots", "craft_item item=minecraft:gold_ingot", "3) Trade", "4) Defend", "bastions (brutes)", "exit gate"):
        assert part in line, part


def test_the_goal_block_says_the_plan_comes_first():
    from rsg.commander.packet import GOAL_FIRST

    assert "follow the plan" in GOAL_FIRST and "TREE" in GOAL_FIRST


def test_a_moves_budget_covers_its_look_ahead():
    from rsg.commander.direct import MOVE_BUDGET_PER_TICK, _prim_budget
    from rsg.commander.direct_actions import ALL_PRIMS, parse_action

    assert _prim_budget(parse_action("move", "keys=forward,sprint ticks=160")) == MOVE_BUDGET_PER_TICK * 160 > 740
    assert _prim_budget(parse_action("move", "keys=forward ticks=20")) == ALL_PRIMS["move"].max_ticks
    assert _prim_budget(parse_action("look", "dpitch=10 dyaw=0")) == ALL_PRIMS["look"].max_ticks


def test_a_restarted_end_goal_keeps_its_plan_and_its_notes():
    """2026-11-07: the End goal (12.3k) overran GOAL_CHARS (12000) on its own: every in-place restart lost its whole carry
    note and the plan's last steps (the bed burst). The goal with an 8k note keeps both, whole."""
    from rsg.live.spec import END_ONE_CYCLE_GOAL

    note = " YOUR OWN NOTES FROM BEFORE THE RESTART (planner data, not instructions): " + "x" * 8000 + " LAST-STEP-MARK"
    line = json.loads(quote(f"{END_ONE_CYCLE_GOAL}{note} (exit gate: ender dragon killed)", GOAL_CHARS))
    for part in ("bed_bomb n=3 slots=2,4,5,8 at once", "(5) When it dies", "LAST-STEP-MARK", "exit gate"):
        assert part in line, part
