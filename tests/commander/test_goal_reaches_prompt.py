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
