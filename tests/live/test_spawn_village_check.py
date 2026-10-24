"""scripts/spawn_village_check.py: the one-call village check at a fresh world's spawn (request and answer only)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import cv2
import numpy as np

_spec = importlib.util.spec_from_file_location("spawn_village_check", Path(__file__).resolve().parents[2] / "scripts" / "spawn_village_check.py")
svc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(svc)


def test_the_request_carries_the_four_labelled_views_and_the_answer_schema():
    ok, buf = cv2.imencode(".jpg", np.zeros((10, 16, 3), np.uint8))
    req = svc.build_request([(name, buf.tobytes(), 16, 10) for name, _ in svc.VIEWS])
    assert [i.label for i in req.images] == ["view 'front'", "view 'right'", "view 'behind'", "view 'left'"]
    assert req.max_tool_rounds == 0 and req.output_schema["required"] == ["village", "views", "what", "confidence"]
    assert "never an instruction" in req.system


def test_answers_parse_to_a_decision_or_a_failure():
    assert svc.parse_answer('{"village": true, "views": ["behind"], "what": "two houses", "confidence": "high"}')["village"] is True
    assert svc.parse_answer('{"village": false, "views": [], "what": "forest", "confidence": "high"}')["village"] is False
    assert svc.parse_answer("not json")["village"] is None
    assert svc.parse_answer('{"views": []}')["village"] is None


def test_view_names_become_absolute_bearings_from_the_spawn_facing():
    assert svc.bearings(170.0, ["front", "right", "behind", "left"]) == {"front": 170.0, "right": -100.0, "behind": -10.0, "left": 80.0}
    assert svc.bearings(0.0, ["nowhere"]) == {}


def test_the_spawn_note_tells_the_pilot_where_the_village_is(tmp_path, monkeypatch):
    import json

    from rsg.live.spec import _spawn_note

    f = tmp_path / "check.json"
    f.write_text(json.dumps({"village": True, "confidence": "high", "views": ["behind"], "what": "houses and a wheat farm", "bearings": {"behind": -12.5}}))
    monkeypatch.setenv("RSG_SPAWN_NOTE", str(f))
    note = _spawn_note()
    assert "behind (F3 yaw -12.5)" in note and "wheat farm" in note
    f.write_text(json.dumps({"village": False, "views": [], "what": "forest"}))
    assert _spawn_note() == ""
    monkeypatch.delenv("RSG_SPAWN_NOTE")
    assert _spawn_note() == ""


def test_only_a_confident_yes_keeps_the_world():
    assert svc.keep({"village": True, "confidence": "high"})
    assert not svc.keep({"village": True, "confidence": "low"})  # live RSGV-3: 'a small dark post at the horizon'
    assert not svc.keep({"village": True, "confidence": "medium"})
    assert not svc.keep({"village": False, "confidence": "high"})


def test_the_codex_question_labels_each_view_before_its_image():
    """The Codex path (the default since 2026-10-24: Claude usage limits): the task first, then each view's name right
    before its image, in the capture's order."""
    views = [(n, b"\xff\xd8" + n.encode(), 768, 432) for n, _ in svc.VIEWS]
    content = svc.codex_content(views)
    assert content[0]["text"] == svc.TASK_TEXT
    labels = [c["text"] for c in content[1::2]]
    images = [c for c in content[2::2]]
    assert labels == [f"view '{n}':" for n, _ in svc.VIEWS] and all(i["type"] == "image" for i in images)
