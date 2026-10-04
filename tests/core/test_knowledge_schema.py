import pytest
import yaml
from pydantic import ValidationError

from rsg.core.errors import FactLintError, FactNotFound, PrivilegedChannelForbidden
from rsg.core.knowledge import (
    FactBase,
    FactStatus,
    Lesson,
    LessonScope,
    LessonStatus,
    LessonStore,
    PhaseCard,
    PhaseId,
    lint_fact_dict,
)
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset

GOOD = {
    "id": "test.value",
    "title": "A value",
    "value": 3,
    "version": "1.16.1",
    "source_url": "https://minecraft.wiki/w/Test",
    "status": "cited",
}


def test_fact_lint_rejects_missing_source_and_wrong_version():
    assert lint_fact_dict(GOOD) == []
    assert lint_fact_dict({**GOOD, "source_url": ""})
    assert lint_fact_dict({k: v for k, v in GOOD.items() if k != "source_url"})
    assert lint_fact_dict({**GOOD, "version": "1.16.5"})
    assert lint_fact_dict({**GOOD, "id": "NoNamespace"})
    assert lint_fact_dict({**GOOD, "status": "conflicting", "candidates": [1]})  # needs >= 2 candidates
    assert lint_fact_dict({**GOOD, "status": "untested", "safety_relevant": True})  # needs conservative_value
    assert lint_fact_dict({**GOOD, "status": "rejected"})  # rejected needs notes


def test_factbase_load_rejects_bad_file(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump({"version": "1.16.1", "facts": [{**GOOD, "source_url": "not a url"}]}))
    with pytest.raises(FactLintError):
        FactBase.load([p])
    p2 = tmp_path / "wrongver.yaml"
    p2.write_text(yaml.safe_dump({"version": "1.17", "facts": [GOOD]}))
    with pytest.raises(FactLintError):
        FactBase.load([p2])
    dup = tmp_path / "dup.yaml"
    dup.write_text(yaml.safe_dump({"version": "1.16.1", "facts": [GOOD, GOOD]}))
    with pytest.raises(FactLintError):
        FactBase.load([dup])


def test_conservative_value_until_validated_overlay(tmp_path):
    fb = FactBase.load_core()
    lk = fb.value("blaze.fireball_damage_easy")
    assert lk.value == 5 and lk.used_conservative and lk.status is FactStatus.CONFLICTING
    overlay = tmp_path / "v03.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "results": [
                    {
                        "fact_id": "blaze.fireball_damage_easy",
                        "validation_id": "V03",
                        "status": "validated",
                        "measured_value": 5,
                        "evidence_refs": ["runs/validation/v03/log.jsonl"],
                        "date": "2026-10-10",
                        "scenario": "rsg.validation.scenarios.v03_projectile_damage",
                    }
                ]
            }
        )
    )
    fb2 = FactBase.load_core(overlay_paths=[overlay])
    lk2 = fb2.value("blaze.fireball_damage_easy")
    assert lk2.status is FactStatus.VALIDATED and not lk2.used_conservative and lk2.value == 5


def test_rejected_fact_cannot_be_used():
    fb = FactBase.load_core()
    with pytest.raises(FactNotFound):
        fb.value("barter.pearl.weight_corrupted_40_of_469")
    assert fb.num("barter.pearl.weight") == 20


def test_phase_card_budget_and_version():
    card = PhaseCard(phase_id=PhaseId.PORTAL, title="Portal", entry="kit done", steps=("find lava",), exit="lit portal")
    assert "PHASE portal" in card.render()
    with pytest.raises(ValidationError):
        PhaseCard(phase_id=PhaseId.PORTAL, title="t", entry="e", steps=("x" * 6000,), exit="x")


def _lesson(**over):
    base = dict(
        id="L-1",
        kind="observation",
        text="Booth window must face solid floor.",
        scope=LessonScope(phases=(PhaseId.PEARLS,)),
        evidence_refs=("runs/r7/events.jsonl#412",),
        created_run="r7",
        created_by="run_loop",
        status=LessonStatus.CANDIDATE,
        expires_at_run_end=True,
    )
    base.update(over)
    return Lesson(**base)


def test_lesson_rules():
    _lesson()
    with pytest.raises(ValidationError):
        _lesson(status=LessonStatus.CONFIRMED)  # run loop cannot confirm its own lesson
    with pytest.raises(ValidationError):
        _lesson(expires_at_run_end=False)
    with pytest.raises(ValidationError):
        _lesson(created_by="offline_reviewer", status=LessonStatus.PROMOTED, confirmations=1, promoted_gate_id="gate.x")
    _lesson(created_by="offline_reviewer", status=LessonStatus.PROMOTED, confirmations=2, promoted_gate_id="gate.x", expires_at_run_end=False)
    with pytest.raises(ValidationError):  # bans are impossible: risk settings stay inside core bounds
        _lesson(kind="risk_setting", risk_field="creeper_retreat_blocks", risk_value=50.0)
    with pytest.raises(ValidationError):
        _lesson(created_by="offline_reviewer", status=LessonStatus.CONFIRMED, single_loss=True, expires_at_run_end=False)


def test_lesson_store_write_paths(tmp_path):
    agent = Ruleset.ruleset_run(TimingTier.PAUSE)
    install_ruleset(agent)
    store = LessonStore(tmp_path, agent.require(Channel.LESSON_CANDIDATE_WRITE), agent.require(Channel.LESSONS_READ))
    cand = store.write_candidate(
        text="Booth window must face solid floor.",
        kind="observation",
        scope=LessonScope(phases=(PhaseId.PEARLS,)),
        evidence_refs=["runs/r7/events.jsonl#412"],
        run_id="r7",
    )
    assert cand.status is LessonStatus.CANDIDATE and cand.expires_at_run_end
    assert store.retrieve("pearls") == []  # candidates are never retrieved mid-run
    with pytest.raises(PrivilegedChannelForbidden):
        store.confirm(cand.id, "runs/r8/events.jsonl#9")  # promotion is offline only
    with pytest.raises(PrivilegedChannelForbidden):
        agent.require(Channel.LESSON_PROMOTE)


def test_offline_reviewer_confirms_and_promotes(tmp_path):
    reviewer = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER)
    install_ruleset(reviewer)
    store = LessonStore(
        tmp_path,
        reviewer.require(Channel.LESSONS_READ),
        reviewer.require(Channel.LESSON_PROMOTE),
    )
    lesson = _lesson()
    store._save(lesson)
    c1 = store.confirm(lesson.id, "runs/r8/events.jsonl#9", run_index=8)
    assert c1.status is LessonStatus.CONFIRMED and c1.reviewed_by == "offline_reviewer"
    assert [l.id for l in store.retrieve("pearls")] == [lesson.id]
    with pytest.raises(ValidationError):
        store.promote(lesson.id, "gate.booth.solid_floor")  # only one confirmation
    store.confirm(lesson.id, "runs/r9/events.jsonl#3", run_index=9)
    promoted = store.promote(lesson.id, "gate.booth.solid_floor")
    assert promoted.status is LessonStatus.PROMOTED
    assert len(store.retrieve("pearls")) <= LessonStore.MAX_RETRIEVED
