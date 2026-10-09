"""R3 progress policy (docs/STUDY_EARLY_GAME.md sections 5 and 10.3): the truth table of the stop rule."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.skills.progress import PROGRESS_EXTRAS_KEY, ProgressPolicy, ProgressSettings
from rsg.skills.receipt import ReceiptBuilder, receipt_codes

A, B, C = (1, 70, 1), (2, 70, 2), (3, 70, 3)


def test_count_met_wins_and_owes_nothing() -> None:
    p = ProgressPolicy(3)
    assert p.stop(0) is None and p.stop(2) is None
    assert p.stop(3) == "COUNT_MET" and p.owes(3) == "" and p.owes(1, "minecraft:oak_log") == "2 more oak_log"


def test_five_fruitless_routes_in_a_row_stop_and_blacklist_the_failing_targets() -> None:
    p = ProgressPolicy(4)
    for i in range(4):
        assert not p.note_route((i, 70, 0), gained=0, broke=False)
        assert p.stop(0) is None
    assert p.blacklisted((0, 70, 0)) and p.blacklisted((3, 70, 0)) and not p.blacklisted(A)
    assert p.note_route(A, gained=1, broke=True)  # a fruitful route resets the streak, its target is not blacklisted
    assert p.stop(1) is None and not p.blacklisted(A)
    for i in range(5):
        p.note_route((i, 71, 0), gained=0, broke=False)
    assert p.stop(1) == "FRUITLESS_ROUTES"
    assert p.state["fruitless_total"] == 9 and p.state["routes"] == 10


def test_a_broken_target_without_a_gain_is_not_fruitless() -> None:
    p = ProgressPolicy(2)
    for _ in range(6):
        assert p.note_route(B, gained=0, broke=True)  # broke it: the drop may still come (R5 owns the drop)
    assert p.stop(0) is None and not p.blacklisted(B)


def test_break_budget_is_count_plus_slack_and_soft_breaks_never_count() -> None:
    p = ProgressPolicy(3, ProgressSettings(break_slack=4))
    for _ in range(20):
        p.note_break(wanted=False)  # leaves on the line of sight
    assert p.stop(0) is None
    for _ in range(6):
        p.note_break(wanted=True)
    assert p.stop(1) is None
    p.note_break(wanted=True)  # 7 = 3 + 4
    assert p.stop(1) == "BREAK_BUDGET"
    assert p.stop(3) == "COUNT_MET"  # the count met still wins


def test_igt_cap_is_an_infrastructure_limit_after_the_progress_rules() -> None:
    p = ProgressPolicy(5, ProgressSettings(igt_cap_s=100.0), now_s=10.0)
    assert p.stop(1, now_s=109.0) is None
    assert p.stop(1, now_s=110.0) == "IGT_CAP"
    assert p.stop(5, now_s=500.0) == "COUNT_MET"


def test_state_and_blacklist_survive_a_resumed_attempt() -> None:
    state: dict = {}
    black: set = set()
    p1 = ProgressPolicy(4, None, state, black, now_s=0.0)
    for i in range(3):
        p1.note_route((i, 60, 0), gained=0, broke=False)
    p2 = ProgressPolicy(4, None, state, black, now_s=50.0)  # the next attempt of the same request
    assert p2.state["fruitless"] == 3 and p2.blacklisted((2, 60, 0)) and p2.state["start_s"] == 0.0
    p2.note_route(C, gained=0, broke=False)
    p2.note_route((9, 60, 9), gained=0, broke=False)
    assert p2.stop(0) == "FRUITLESS_ROUTES"


def test_settings_from_extras_and_report_to_the_receipt() -> None:
    assert ProgressSettings.from_extras({}) == ProgressSettings()
    s = ProgressSettings.from_extras({PROGRESS_EXTRAS_KEY: {"fruitless_max": 2, "break_slack": 1, "hang_net_s": 60.0, "igt_cap_s": 300.0, "unknown": 1}})
    assert (s.fruitless_max, s.break_slack, s.igt_cap_s) == (2, 1, 300.0)
    assert ProgressPolicy(1, SimpleNamespace(fruitless_max=3, break_slack=0, hang_net_s=60.0, igt_cap_s=600.0)).cfg.fruitless_max == 3
    p = ProgressPolicy(2)
    p.note_break(wanted=True)
    p.note_break(wanted=False)
    p.note_route(A, gained=1, broke=True)
    p.note_route(B, gained=0, broke=False)
    b = ReceiptBuilder("c", "overworld.gather")
    p.report(b)
    r = b.build(None, reason="core.timeout")
    assert (r.value("routes"), r.value("routes.fruitless"), r.value("broken.target"), r.value("broken.soft"), r.value("blacklisted")) == (2, 1, 1, 1, 1)
    assert {"COUNT_MET", "FRUITLESS_ROUTES", "BREAK_BUDGET", "IGT_CAP"} <= set(receipt_codes())
    b.exit("FRUITLESS_ROUTES", owes=p.owes(1, "cobblestone"))
    t = b.build(Outcome(call_id="c", skill="s", status=OutcomeStatus.FAILED, reason="core.partial_progress")).text()
    assert t.startswith("[FRUITLESS_ROUTES] failed: broke 1 target + 1 soft; routes 2 (1 fruitless); blacklisted 1; fix: go elsewhere") and t.endswith("owes 1 more cobblestone"), t


@pytest.mark.parametrize("flags,expect", [(frozenset(), False), (frozenset({"coded_results"}), False), (frozenset({"progress_stop"}), True), (frozenset({"collect_loop"}), True)])
def test_run_start_progress_only_with_its_flags(flags: frozenset, expect: bool) -> None:
    from rsg.skills.survival.base import SurvivalRun

    run = SurvivalRun.__new__(SurvivalRun)  # only the fields start_progress reads
    run.flags = flags
    run.ctx = SimpleNamespace(extras={PROGRESS_EXTRAS_KEY: {"fruitless_max": 2}}, clock=SimpleNamespace(igt_ticks=lambda: 200))
    run.progress = None
    p = run.start_progress(3)
    assert (p is not None) is expect
    if expect:
        assert run.progress is p and p.cfg.fruitless_max == 2 and p.state["start_s"] == 10.0


def test_the_break_budget_is_this_attempts_like_want_and_have() -> None:
    """Review 2026-10-08 (finding 1): a resumed attempt asks for the remainder; the earlier attempts' breaks stay in the
    request's totals (the receipt) but not against this attempt's budget."""
    state: dict = {}
    p1 = ProgressPolicy(5, None, state, set(), now_s=0.0)
    for _ in range(5):
        p1.note_break(wanted=True)
    assert p1.stop(4) is None  # 5 < 5 + 4
    p2 = ProgressPolicy(1, None, state, set(), now_s=40.0)  # the re-issue for the 1 owed
    assert p2.stop(0) is None and p2.breaks_this_attempt == 0 and p2.state["breaks_wanted"] == 5
    for _ in range(4):
        p2.note_break(wanted=True)
    assert p2.stop(0) is None
    p2.note_break(wanted=True)  # 5 = 1 + 4 this attempt
    assert p2.stop(0) == "BREAK_BUDGET"
