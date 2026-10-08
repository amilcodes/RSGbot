"""The offline advisory-vs-guarded replay's framing (rsg/commander/advisory_replay.py): pure mappings only, no files,
no model calls."""

from __future__ import annotations

from rsg.commander.advisory import Advisory
from rsg.commander.advisory_replay import _advisory_cmd_lines, advisories_from_events, advisory_line, advisory_trigger, detector_reports, neutral


def test_outcome_lines_become_yields() -> None:
    g = "#13 gather item=#logs count=6 -> CANCELLED (core.aborted) [\"abort condition commander.no_progress {'seconds': 20.0}\"] | did not move; 21.5s IGT"
    assert "-> YIELDED (guard commander.no_progress)" in advisory_line(g)
    s = "#23 gather item=#logs count=4 -> CANCELLED (interrupted (replan:supervisor_interrupt)) [\"x\"] | did not move; 5.1s IGT"
    assert "-> YIELDED (advisory)" in advisory_line(s)
    ran = "#15 gather item=#logs count=6 -> DROPPED (dropped: supervisor_interrupt) | moved 5.4b (dy -4.0); 16.2s IGT"
    assert "-> YIELDED (advisory)" in advisory_line(ran)
    queued = "#2 look dpitch=-35 dyaw=0 -> DROPPED (dropped: supervisor_interrupt) | did not move; 0.4s IGT"
    assert "-> DROPPED (dropped: advisory)" in advisory_line(queued)
    ok = "#9 look dpitch=-10 -> OK | did not move; 2.9s IGT"
    assert advisory_line(ok) == ok


def test_triggers_and_commander_lines() -> None:
    adv = [Advisory("alarm", "alarm:alarm.falling", "high", "alarm.falling: falling 6.0 blocks")]
    assert advisory_trigger("supervisor_interrupt{replan forced: DANGER fall: x}", adv, []) == "advisory{[high] alarm: alarm.falling: falling 6.0 blocks}"
    assert advisory_trigger("supervisor_interrupt{loop: reflex.retreat_and_eat}", [], []).startswith("next{")
    y = advisory_trigger("action_failed{gather item=#logs count=6 -> CANCELLED (core.aborted)}", [], ["#13 gather -> YIELDED (guard commander.no_progress) | did not move; 21.5s IGT"])
    assert y.startswith("yielded{gather item=#logs count=6 yielded after 21.5s") and "not a failure" in y
    assert advisory_trigger("next{actions of decision #5 done}", adv, []) == "next{actions of decision #5 done}"
    lines = _advisory_cmd_lines(["STEP 1/5 approach -> x", "ABORT guard no_progress(8s,2b) step 1/5 approach", "VERIFY approach: near: FAILED", "FALLBACK coded takes 3 decisions"])
    assert lines == ["STEP 1/5 approach -> x", "YIELDED step 1/5 approach: guard no_progress(8s,2b); handed back with its progress (not a failure)"]


def test_events_become_advisories_without_forced_loops() -> None:
    evs = [
        {"kind": "alarm_raised", "alarm_id": "alarm.lava_in_view", "detail": "lava at 0.0 blocks (margin 2)"},
        {"kind": "supervisor.forced_action", "source": "alarm", "source_id": "alarm.health_drop", "skill": "reflex.retreat_and_eat", "reason": "health 14 -> 10"},
        {"kind": "loop_detected", "skill": "reflex.retreat_and_eat", "failures": 3, "detail": "no_threat"},
        {"kind": "replan_forced", "reason": "loop: reflex.retreat_and_eat {} failed 3 times"},
        {"kind": "replan_forced", "reason": "DANGER fall: falling 4.0 blocks; keys released, no aid"},
    ]
    advs = advisories_from_events(evs, "no_progress_global{no milestone}")
    srcs = [a.source for a in advs]
    assert srcs == ["alarm", "alarm", "sentinel", "watchdog"]  # the forced reflex's own loop is not posted
    assert "recommends reflex.retreat_and_eat" in advs[1].what and advs[1].severity == "high"
    assert detector_reports(evs)[0] == "alarm alarm.lava_in_view: lava at 0.0 blocks (margin 2)"
    assert neutral("the advisory says the gather YIELDED") == "the report says the gather report"
