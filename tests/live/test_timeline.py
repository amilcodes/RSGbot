"""rsg.live.timeline: the scoreboard's milestone timeline from an attempt's oracle.jsonl."""

from __future__ import annotations

import json
from pathlib import Path

from rsg.live.timeline import ORDER, line, main, timeline


def _write(d: Path, rows: list[dict]) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "oracle.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    return d


def test_first_igt_per_milestone_in_route_order(tmp_path: Path) -> None:
    rows = [
        {"igt_ticks": 1000, "inventory": {}, "pos": [0, 120, 0], "dimension": "minecraft:overworld"},
        {"igt_ticks": 1600, "inventory": {"minecraft:oak_log": 2}, "pos": [3, 118, 0]},
        {"igt_ticks": 2200, "inventory": {"minecraft:oak_log": 1, "minecraft:crafting_table": 1}},
        {"igt_ticks": 9000, "inventory": {"minecraft:coal": 1, "minecraft:cobblestone": 3}, "pos": [5, 60, 2]},
        {"igt_ticks": 9600, "inventory": {"minecraft:stone_pickaxe": 1}, "dimension": "minecraft:the_nether", "scenario_deaths": 0},
    ]
    t = timeline(_write(tmp_path / "a1", rows))
    assert t["milestones"] == {"log": 30, "table": 60, "cobble": 400, "spick": 430, "coal": 400, "nether": 430}
    assert list(t["milestones"]) == [k for k in ORDER if k in t["milestones"]]  # route order, not time order
    assert t["furthest"] == "nether"
    assert t["y_range"] == [60.0, 120.0]
    assert t["igt"] == 430.0
    assert line(t).startswith("log@30 table@60 cobble@400")


def test_kit_items_present_at_the_start_are_not_credited(tmp_path: Path) -> None:
    rows = [
        {"igt_used_s": 0.0, "inventory": {"minecraft:stone_pickaxe": 1, "minecraft:cobblestone": 32}},
        {"igt_used_s": 50.0, "inventory": {"minecraft:stone_pickaxe": 1, "minecraft:cobblestone": 30, "minecraft:iron_ore": 1}},
        {"igt_used_s": 90.0, "inventory": {"minecraft:stone_pickaxe": 1, "minecraft:cobblestone": 33}},
    ]
    t = timeline(_write(tmp_path / "a2", rows))
    assert t["milestones"] == {"cobble": 90, "iron_ore": 50}
    assert "spick" not in t["milestones"]


def test_missing_oracle_is_reported_not_raised(tmp_path: Path, capsys) -> None:
    t = timeline(tmp_path / "nothing")
    assert t["milestones"] == {} and t["error"] == "no oracle.jsonl"
    assert main([str(tmp_path / "nothing")]) == 0
    assert "nothing: - (IGT ? s)" in capsys.readouterr().out
