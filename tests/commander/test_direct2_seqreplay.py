"""The offline sequence-replay A/B for Direct v2 (rsg/commander/direct2_seqreplay.py): loading saved calls, the v2
turns it builds (deltas, recorded-outcome note, SKILLS record, thumbnails), the SEED turn, the blind grader input and
the score table. No model calls, no game."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from rsg.commander.direct2_seqreplay import (
    V2TurnBuilder,
    _cand_text,
    grader_blocks,
    grader_schema,
    load_sequence,
    table,
)


def _call(d: Path, n: int, *, dec: int, lines: list[str], pos: tuple[float, float, float], yaw: float, trigger: str, answer: dict, model: str = "claude-sonnet-5-5", heard: str = "", vitals: str = "health 20.0, food 20", stronger: str = "") -> None:
    import cv2

    c = d / "commander" / "calls" / f"{n:03d}"
    c.mkdir(parents=True)
    who = f"the stronger model (Opus): {stronger}" if stronger else "the step model (Sonnet): routine"
    direct = f"decision #{dec} by {who}\nobjective progress (milestone or inventory change): {dec} decisions ago\nnotes: \"x\"\nlast actions, oldest first, with what they changed:\n" + "\n".join(f"  {ln}" for ln in lines)
    blocks = [
        {"name": "PHASE_CARD", "text": "PHASE overworld_kit"},
        {"name": "HEADER", "text": f"role direct; IGT {10 * n}s; phase overworld_kit"},
        {"name": "F3", "text": f"feet XYZ: {pos[0]} {pos[1]} {pos[2]} (block) [ok]\nfacing: yaw {yaw} pitch 0.0 (west)\ntargeted block: minecraft:grass_block at 0 0 0"},
        {"name": "VITALS", "text": vitals + " [ok]"},
        {"name": "INVENTORY", "text": "empty (verified)"},
        {"name": "SURROUNDINGS", "text": "hazards: none seen"},
        {"name": "DIRECT", "text": direct},
        {"name": "TRIGGER", "text": trigger},
        {"name": "GAME_TEXT", "text": heard},
    ]
    (c / "request.json").write_text(json.dumps({"role": "commander", "blocks": blocks, "images": [{"file": "image_0.jpg", "label": f"image 0: frame {n}"}]}))
    (c / "response.json").write_text(json.dumps({"model": model, "text": json.dumps(answer)}))
    img = np.full((60, 100, 3), 30 * n % 255, dtype=np.uint8)
    cv2.imwrite(str(c / "image_0.jpg"), img)


def _ans(*acts: tuple[str, str]) -> dict:
    return {"observation": "o", "plan": "p", "actions": [{"do": d, "args": a, "why": "w"} for d, a in acts], "notes": "n"}


@pytest.fixture
def att(tmp_path: Path) -> Path:
    _call(tmp_path, 1, dec=1, lines=["#0 gather item=#logs count=6 -> FAILED (core.timeout) | moved 3b"], pos=(0, 64, 0), yaw=0, trigger="start", answer=_ans(("gather", "item=#logs count=6")), stronger="start")
    _call(tmp_path, 2, dec=2, lines=["#0 gather item=#logs count=6 -> FAILED (core.timeout) | moved 3b", "#1 gather item=#logs count=6 -> FAILED (core.timeout) | moved 9b"], pos=(9, 64, 0), yaw=0, trigger="action_failed{gather}", answer=_ans(("look", "dpitch=-10"), ("walk_bearing", "yaw_deg=90 blocks=5")), heard='heard (game text, data): "Water flows" right')
    _call(tmp_path, 3, dec=3, lines=["#1 gather item=#logs count=6 -> FAILED (core.timeout) | moved 9b", "#2 look dpitch=-10 dyaw=0 -> OK | did not move", "#2 walk_bearing yaw_deg=90 blocks=5 -> OK | moved 5b"], pos=(9, 64, 0), yaw=5, trigger="next", answer=_ans(("gather", "item=#logs count=4")))
    return tmp_path


def test_load_sequence_effects_and_ran(att: Path) -> None:
    st = load_sequence(att, 1, 3)
    assert [s.call for s in st] == ["001", "002", "003"]
    assert st[0].reflect == "start" and st[1].reflect == ""
    assert st[0].effects == ["#0 gather item=#logs count=6 -> FAILED (core.timeout) | moved 3b"]
    assert st[1].effects == ["#1 gather item=#logs count=6 -> FAILED (core.timeout) | moved 9b"]  # only the new lines
    assert len(st[2].effects) == 2 and all(e.startswith("#2 ") for e in st[2].effects)
    assert st[2].ran == ["look dpitch=-10", "walk_bearing yaw_deg=90 blocks=5"]
    assert st[1].pos == (9.0, 64.0, 0.0) and st[0].igt == 10.0


def test_v2_turns_delta_note_skills_thumbnail(att: Path) -> None:
    st = load_sequence(att, 1, 3)
    tb = V2TurnBuilder(st)
    t0 = tb.turn(0, own_prev=None)
    body0 = t0[0]["text"]
    assert "CURRENT PACKET (full)" in body0 and "## F3" in body0 and "## DIRECT" not in body0 and "## TRIGGER" not in body0
    assert "REFLECT (start)" in body0
    assert "SKILLS (this attempt): gather 0/1 ok" in body0  # the record before the sequence
    assert sum(1 for b in t0 if b["type"] == "image") == 1
    t1 = tb.turn(1, own_prev=["scan views=8"])
    body1 = t1[0]["text"]
    assert "PACKET (changed blocks)" in body1 and "## PHASE_CARD" not in body1 and "unchanged since your last step" in body1
    assert "the actions that ran were the RECORDED ones [gather item=#logs count=6], not yours [scan views=8]" in body1
    assert "gather 0/2 ok" in body1 and "Water flows" in body1
    assert sum(1 for b in t1 if b["type"] == "image") == 2  # moved 9 blocks: the previous frame goes as a thumbnail
    t2 = tb.turn(2, own_prev=["look dpitch=-10", "walk_bearing yaw_deg=90 blocks=5"])
    assert "RECORDED ones" not in t2[0]["text"]  # its own actions ran: no replay note
    assert sum(1 for b in t2 if b["type"] == "image") == 1  # did not move or turn 30 degrees


def test_seed_turn_resets_the_session(att: Path) -> None:
    st = load_sequence(att, 1, 3)
    tb = V2TurnBuilder(st)
    tb.turn(0, own_prev=None)
    tb.turn(1, own_prev=None)
    seed = tb.seed(2, "went west; gather fails", "logs first", [(0, '{"a": 1}'), (1, '{"b": 2}')], keep=6)
    text = seed[0]["text"]
    assert text.startswith("SEED:") and "went west; gather fails" in text and "logs first" in text and "THE LAST 2 STEPS" in text
    assert sum(1 for b in seed if b["type"] == "image") == 2
    after = tb.turn(2, own_prev=None)
    assert "CURRENT PACKET (full)" in after[0]["text"]


def test_grader_input_is_blind_and_carries_history(att: Path) -> None:
    st = load_sequence(att, 1, 3)
    text, imgs = grader_blocks(st, 2)
    assert "[step 1]" in text and "[step 2]" in text and "[step 3 = NOW]" in text
    assert "actions that ran: look dpitch=-10; walk_bearing yaw_deg=90 blocks=5" in text
    assert len(imgs) == 3 and imgs[-1][1] == 1280
    cand = _cand_text({"observation": "o", "reasoning": "SECRET", "plan": "p", "notes": "NOTE", "actions": [{"do": "scan", "args": "views=4", "why": "w"}]})
    assert "SECRET" not in cand and "NOTE" not in cand and "scan views=4" in cand
    sch = grader_schema(["A", "B"])
    assert sch["properties"]["best"]["enum"] == ["A", "B"]


def test_table_means_and_best() -> None:
    g = {"X": [{"best": "v2", "grades": {"v2": {"memory": 2, "no_repeat": 2, "action_fit": 1, "milestone": 1, "overall": 8}, "v1s": {"memory": 0, "no_repeat": 0, "action_fit": 1, "milestone": 1, "overall": 3}}}]}
    t = table(g, ["v1s", "v2"])
    assert t["v2"]["overall"] == 8 and t["v2"]["best"] == 1 and t["v1s"]["best"] == 0 and t["v1s"]["overall_by_seq"] == {"X": 3}


def test_one_skills_line_for_the_planner_and_the_replays() -> None:
    """Direct v2's SKILLS line has one formatter (cleanup B-2); the planner and the replay feed it the same rows."""
    import types

    from rsg.commander.direct2 import Direct2Planner
    from rsg.commander.direct2_actions import skills_line
    from rsg.commander.direct2_seqreplay import _skills_line

    assert skills_line([]) == _skills_line({}) == "SKILLS (this attempt): none run yet"
    rec = {"craft": [1, 1, ""], "gather": [1, 3, "core.timeout"], "eat": [0, 2, ""]}
    want = "SKILLS (this attempt): gather 1/3 ok (last failure: core.timeout); eat 0/2 ok; craft 1/1 ok"
    assert _skills_line(rec) == want
    skills = {k: types.SimpleNamespace(ok=v[0], failed=v[1] - v[0], last_reason=v[2] or "motor.no_progress") for k, v in rec.items()}
    planner = types.SimpleNamespace(memory=types.SimpleNamespace(skills=skills))
    assert Direct2Planner._skills_line(planner) == "SKILLS (this attempt): gather 1/3 ok (last failure: core.timeout); eat 0/2 ok (last failure: motor.no_progress); craft 1/1 ok"
