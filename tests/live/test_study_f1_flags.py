"""F1 (docs/STUDY_EARLY_GAME.md section 9): the results row lists all seven study flags, OFF by default."""

from __future__ import annotations

from rsg.live.flags import COMMANDER_FLAGS, STUDY_FLAGS, feature_flags

SEVEN = ("coded_results", "resumable_skills", "progress_stop", "collect_loop", "pending_drops", "layered_stuck", "incident_capture")


def test_the_seven_study_flags_are_listed():
    assert STUDY_FLAGS == SEVEN
    assert set(SEVEN) <= set(COMMANDER_FLAGS)
    assert COMMANDER_FLAGS[:4] == ("progression_context", "objective_tree", "spatial_memory", "search_policy")


def test_flags_off_by_default_leave_the_on_list_empty():
    f = feature_flags(None, env={})
    assert f["on"] == []
    for k in SEVEN:
        assert f["commander"].get(k) is False, (k, f)
