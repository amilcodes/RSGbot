"""The segment goal vs. a live strategist (SegmentDirector._keep_goal).

A working strategist owns the directive: its directives are never overwritten by the segment
goal. But while it has no directive in force (still thinking, timing out, or its directive
expired) the goal is resubmitted so the picker and the coded scheduler stay on task.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from rsg.live.director import GOAL_MODEL_ID, SegmentDirector


def _director(current: Any, *, live: bool) -> tuple[SegmentDirector, list[str]]:
    d = SegmentDirector.__new__(SegmentDirector)
    submitted: list[str] = []
    phase = object()
    d.agent = SimpleNamespace(supervisor=SimpleNamespace(directive=lambda: current, phase=phase))  # type: ignore[attr-defined]
    d.spec = SimpleNamespace(start_phase=phase)  # type: ignore[attr-defined]
    d.w = SimpleNamespace(directives_submitted=0)  # type: ignore[attr-defined]
    d._strategist_live = lambda: live  # type: ignore[method-assign]
    d.submit_goal = lambda: submitted.append("goal") or "accepted"  # type: ignore[method-assign]
    return d, submitted


def test_a_live_strategist_directive_is_never_overwritten() -> None:
    d, submitted = _director(SimpleNamespace(model_id="claude-opus-5-5"), live=True)
    d._keep_goal()
    assert submitted == []


def test_a_live_strategist_without_a_directive_gets_the_goal_back() -> None:
    d, submitted = _director(None, live=True)
    d._keep_goal()
    assert submitted == ["goal"]


def test_without_a_strategist_the_goal_is_kept_in_force() -> None:
    d, submitted = _director(SimpleNamespace(model_id="something-else"), live=False)
    d._keep_goal()
    assert submitted == ["goal"]
    d2, submitted2 = _director(SimpleNamespace(model_id=GOAL_MODEL_ID), live=False)
    d2._keep_goal()
    assert submitted2 == []
