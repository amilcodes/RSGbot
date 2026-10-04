"""Run-loop lesson candidates: evidence, never retrieved mid-run, deduplicated, capped, lint-clean."""

from __future__ import annotations

import pytest

from rsg.core.config import Settings
from rsg.core.events import (
    Death,
    EventBus,
    InvariantViolated,
    LessonCandidateWritten,
    LoopDetected,
    MemorySink,
    PhaseChanged,
    StallDetected,
)
from rsg.core.knowledge import LessonStatus, LessonStore, PhaseId
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.strategist.lessons import RunLessonRecorder
from rsg.strategist.parse import LessonNote


@pytest.fixture
def setup(tmp_path, lesson_tokens):
    write_token, read_token = lesson_tokens
    store = LessonStore(tmp_path, write_token, read_token)
    bus = EventBus(run_id="run-3")
    sink = MemorySink()
    bus.add_sink(sink)
    rec = RunLessonRecorder(store, run_id="run-3", run_index=3, bus=bus)
    rec.attach(bus)
    return store, bus, sink, rec


def test_code_observed_events_become_candidates(setup):
    store, bus, sink, rec = setup
    d = bus.publish(Death(cause="lava", dimension="nether", position=(1, 2, 3), phase="fortress", recoverable=False))
    bus.publish(LoopDetected(skill="nether.booth_barter", failures=3, detail="window blocked"))
    bus.publish(StallDetected(phase="pearls", seconds_without_progress=400, level=2))
    bus.publish(StallDetected(phase="pearls", seconds_without_progress=200, level=1))  # level 1: re-plan only
    bus.publish(InvariantViolated(invariant_id="INV-C", detail="objectives not banked before the fortress"))
    bus.publish(PhaseChanged(old=None, new="overworld_kit", stage_epoch=1))  # not a lesson source
    assert len(rec.written) == 4
    death = rec.written[0]
    assert death.status is LessonStatus.CANDIDATE and death.expires_at_run_end and death.created_by == "run_loop"
    assert death.evidence_refs == (f"event:run-3:{d.seq}",)
    assert death.scope.phases == (PhaseId.FORTRESS,) and death.scope.dimensions == ("nether",)
    assert death.created_run_index == 3
    assert rec.written[1].scope.skills == ("nether.booth_barter",)
    assert len(sink.of(LessonCandidateWritten)) == 4
    # candidates are stored but never retrieved during (or after) the run
    assert len(store.all()) == 4
    assert store.retrieve("fortress", dimension="nether") == []


def test_duplicates_and_cap(setup):
    store, bus, sink, rec = setup
    rec.max_per_run = 2
    for _ in range(3):
        bus.publish(LoopDetected(skill="nether.booth_barter", failures=3))
    assert len(rec.written) == 1 and any("duplicate" in s for s in rec.skipped)
    bus.publish(LoopDetected(skill="survival.eat", failures=3))
    bus.publish(LoopDetected(skill="nether.travel", failures=3))
    assert len(rec.written) == 2 and any("cap" in s for s in rec.skipped)


def test_rejected_claims_are_never_written(setup):
    store, bus, sink, rec = setup
    notes = [
        LessonNote(kind="procedure", text="Collect 7 iron and leave early.", evidence_refs=("event:1",)),
        LessonNote(kind="warning", text="Pearl onto the island to save time.", evidence_refs=("event:1",)),
        LessonNote(kind="warning", text="Wall the booth on all four sides.", evidence_refs=("event:1",), phase=PhaseId.PEARLS),
    ]
    written = rec.record_notes(notes, {"event:1": "event:run-3:1"})
    assert [l.text for l in written] == ["Wall the booth on all four sides."]
    assert written[0].evidence_refs == ("event:run-3:1",) and written[0].scope.phases == (PhaseId.PEARLS,)
    assert sum("rejected claims" in s for s in rec.skipped) == 2


def test_without_store_or_evidence_nothing_is_written(tmp_path):
    rec = RunLessonRecorder(None, run_id="r")
    assert not rec.enabled
    assert rec.write("text", "observation", __import__("rsg.core.knowledge", fromlist=["LessonScope"]).LessonScope(), ("e",)) is None
    assert rec.skipped and "no lesson store" in rec.skipped[0]


def test_from_settings_respects_the_grant(tmp_path):
    s = Settings.model_validate({"paths": {"lessons_dir": str(tmp_path / "lessons")}})
    agent = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, tier=TimingTier.PAUSE, run_id="run-9")
    rec = RunLessonRecorder.from_settings(s, agent)
    assert rec.enabled and rec.run_id == "run-9"
    lesson = rec.on_event(LoopDetected(skill="survival.eat", failures=3, seq=4))
    assert lesson is not None and (tmp_path / "lessons" / f"{lesson.id}.json").exists()
    evaluator = Ruleset.for_mode(RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR, tier=TimingTier.PAUSE)
    assert not RunLessonRecorder.from_settings(s, evaluator).enabled


def test_events_without_seq_are_ignored(setup):
    store, bus, sink, rec = setup
    assert rec.on_event(Death(cause="fall", dimension="overworld", position=None, phase="portal", recoverable=True)) is None



def test_a_failing_store_write_is_skipped_not_raised(setup, monkeypatch):
    store, bus, sink, rec = setup

    def disk_full(**kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store, "write_candidate", disk_full)
    d = bus.publish(Death(cause="lava", dimension="nether", position=None, phase="pearls", recoverable=False))  # bus handler must not raise
    assert d is not None and rec.written == []
    assert any("write failed (OSError" in s for s in rec.skipped)
    notes = [LessonNote(kind="warning", text="Wall both sides of a lava bridge.", evidence_refs=("event:1",))]
    assert rec.record_notes(notes, {"event:1": "event:run-3:1"}) == []
