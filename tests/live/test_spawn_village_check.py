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
