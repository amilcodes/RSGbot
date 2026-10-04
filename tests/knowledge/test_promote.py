"""Offline lesson review: REVIEWER only, new evidence, two confirmations to promote, expiry."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from rsg.core.errors import PrivilegedChannelForbidden, RulesetViolation
from rsg.core.knowledge import LessonScope, LessonStatus, LessonStore, PhaseId
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, _unsafe_reset_active_ruleset_for_tests, install_ruleset
from rsg.knowledge.promote import PromotionRefused, ReviewSession, confirming_episodes, main, require_offline_reviewer


def _candidate(root, text="Booth window must face solid floor.", run_id="r7", run_index=7, **kw):
    """Write a candidate exactly as the run loop would (agent ruleset), then leave no ruleset installed."""
    agent = Ruleset.ruleset_run(TimingTier.PAUSE)
    _unsafe_reset_active_ruleset_for_tests()
    install_ruleset(agent)
    store = LessonStore(root, agent.require(Channel.LESSON_CANDIDATE_WRITE))
    lesson = store.write_candidate(
        text=text,
        kind=kw.pop("kind", "observation"),
        scope=LessonScope(phases=(PhaseId.PEARLS,)),
        evidence_refs=[f"runs/{run_id}/events.jsonl#412"],
        run_id=run_id,
        run_index=run_index,
        **kw,
    )
    _unsafe_reset_active_ruleset_for_tests()
    return lesson


@pytest.fixture
def session(tmp_path, reviewer):
    return ReviewSession(tmp_path, reviewer, repo_root=_repo_with_test(tmp_path / "repo"))


def _repo_with_test(root):
    """A fake repository root holding one scripted test (the real check is filesystem based)."""
    t = root / "tests" / "skills_nether" / "test_booth.py"
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text("def test_window_floor():\n    assert True\n", encoding="utf-8")
    return root


def test_review_is_offline_reviewer_only(tmp_path):
    with pytest.raises(RulesetViolation):
        require_offline_reviewer(None)
    for rs in (Ruleset.ruleset_run(TimingTier.PAUSE), Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST)):
        with pytest.raises(RulesetViolation):
            ReviewSession(tmp_path, rs)
    # even a hand-built store in an agent process cannot promote
    agent = Ruleset.ruleset_run(TimingTier.PAUSE)
    with pytest.raises(PrivilegedChannelForbidden):
        agent.require(Channel.LESSON_PROMOTE)


def test_promotion_needs_two_confirmations(tmp_path):
    lesson = _candidate(tmp_path)
    rs = install_ruleset(Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER))
    s = ReviewSession(tmp_path, rs)
    assert [l.id for l in s.candidates()] == [lesson.id]
    with pytest.raises(PromotionRefused):
        s.promote(lesson.id, "gate.booth.solid_floor")  # zero confirmations, no test
    c1 = s.confirm(lesson.id, "runs/r8/events.jsonl#9", run_index=8)
    assert c1.status is LessonStatus.CONFIRMED and c1.confirmations == 1 and not c1.expires_at_run_end
    with pytest.raises(PromotionRefused):
        s.promote(lesson.id, "gate.booth.solid_floor")  # one confirmation
    with pytest.raises(PromotionRefused):
        s.confirm(lesson.id, "runs/r8/events.jsonl#9", run_index=9)  # same evidence again
    with pytest.raises(PromotionRefused):
        s.confirm(lesson.id, "runs/r8/events.jsonl#77", run_index=8)  # same episode again
    s.confirm(lesson.id, "runs/r9/events.jsonl#3", run_index=9)
    with pytest.raises(PromotionRefused):
        s.promote(lesson.id, "make it a rule")  # target must name a gate, risk field or test
    p = s.promote(lesson.id, "gate.booth.solid_floor")
    assert p.status is LessonStatus.PROMOTED and p.promoted_gate_id == "gate.booth.solid_floor" and p.confirmations == 2


def test_scripted_test_allows_promotion(session, tmp_path):
    lesson = _candidate(tmp_path)
    p = session.promote(lesson.id, "tests/skills_nether/test_booth.py::test_window_floor", scripted_test_ref="tests/skills_nether/test_booth.py::test_window_floor")
    assert p.status is LessonStatus.PROMOTED and p.scripted_test_ref


@pytest.mark.parametrize(
    "ref",
    [
        "tests/skills_nether/test_booth.py::test_made_up",  # node not defined
        "tests/skills_nether/test_nope.py",  # file missing
        "tests/../rsg/core/knowledge.py",  # escapes tests/
        "trust me",  # not a test reference
    ],
)
def test_made_up_scripted_tests_are_refused(session, tmp_path, ref):
    lesson = _candidate(tmp_path)
    with pytest.raises(PromotionRefused):
        session.promote(lesson.id, "gate.booth.solid_floor", scripted_test_ref=ref)
    assert session.show(lesson.id).status is LessonStatus.CANDIDATE


def test_two_confirmations_from_one_run_cannot_promote(session, tmp_path):
    lesson = _candidate(tmp_path, run_id="r7", run_index=7)
    with pytest.raises(TypeError):
        session.confirm(lesson.id, "runs/r8/e#2")  # type: ignore[call-arg]  # the episode is mandatory
    with pytest.raises(PromotionRefused):
        session.confirm(lesson.id, "runs/r7/e#2", run_index=7)  # the creating episode is the single loss itself
    with pytest.raises(PromotionRefused):
        session.confirm(lesson.id, "runs/r7/e#2", run_index=11)  # evidence path names the creating run
    session.confirm(lesson.id, "runs/r8/e#2", run_index=8)
    with pytest.raises(PromotionRefused):
        session.confirm(lesson.id, "runs/r8/e#3", run_index=12)  # same run under another index
    with pytest.raises(PromotionRefused):
        session.confirm(lesson.id, "recording-17.mp4", run_index=8)  # same episode, other evidence
    with pytest.raises(PromotionRefused):
        session.promote(lesson.id, "gate.booth.solid_floor")
    session.confirm(lesson.id, "recording-17.mp4", run_index=9, run_id="r9")
    with pytest.raises(PromotionRefused):
        session.confirm(lesson.id, "runs/r8/e#99", run_index=8)  # interleaving cannot reuse episode 8
    l = session.show(lesson.id)
    assert l.confirmations == 2 and confirming_episodes(l) == (8, 9)
    assert session.promote(lesson.id, "gate.booth.solid_floor").status is LessonStatus.PROMOTED


def test_risk_targets_must_match_a_risk_setting_lesson(session, tmp_path):
    obs = _candidate(tmp_path)
    risk = _candidate(tmp_path, text="Retreat from creepers a bit earlier.", kind="risk_setting", risk_field="creeper_retreat_blocks", risk_value=8.0)
    for lesson, run in ((obs, 8), (obs, 9), (risk, 8), (risk, 9)):
        session.confirm(lesson.id, f"runs/r{run}/e#{lesson.id}", run_index=run)
    with pytest.raises(PromotionRefused):
        session.promote(obs.id, "risk.creeper_retreat_blocks")  # an observation is not a risk setting
    with pytest.raises(PromotionRefused):
        session.promote(risk.id, "risk.retreat_health_hp")  # another field than the lesson's
    with pytest.raises(PromotionRefused):
        session.promote(risk.id, "risk.no_such_field")
    assert session.promote(risk.id, "risk.creeper_retreat_blocks").promoted_gate_id == "risk.creeper_retreat_blocks"


def test_rejected_claim_lessons_cannot_be_confirmed(session, tmp_path):
    bad = _candidate(tmp_path, text="Never pause: the game never pauses anyway.")
    with pytest.raises(PromotionRefused):
        session.confirm(bad.id, "runs/r8/x#1", run_index=8)


def test_close_run_and_single_loss_expiry(session, tmp_path):
    a = _candidate(tmp_path, run_id="r7")
    b = _candidate(tmp_path, text="Hoglins avoid warped fungus.", run_id="r7")
    c = _candidate(tmp_path, text="Bastion piglins follow the boots rule.", run_id="r8", run_index=8)
    session.confirm(a.id, "runs/r8/review#1", run_index=8, single_loss=True)
    expired = session.close_run("r7")
    assert [l.id for l in expired] == [b.id]
    assert session.show(a.id).status is LessonStatus.CONFIRMED and session.show(c.id).status is LessonStatus.CANDIDATE
    assert session.expire_stale(9) == []  # within its one-run expiry
    stale = session.expire_stale(10)
    assert [l.id for l in stale] == [a.id] and session.show(a.id).status is LessonStatus.EXPIRED
    with pytest.raises(PromotionRefused):
        session.confirm(a.id, "runs/r10/x#1", run_index=10)
    assert "candidate" in session.report() and c.id in session.report()


def test_risk_setting_lessons_stay_bounded(session, tmp_path):
    with pytest.raises(ValidationError):
        _candidate(tmp_path, text="Retreat much earlier.", kind="risk_setting", risk_field="creeper_retreat_blocks", risk_value=50.0)


def test_cli_round_trip(tmp_path, capsys):
    lesson = _candidate(tmp_path)
    assert main(["--root", str(tmp_path), "list", "--status", "candidate"]) == 0
    assert lesson.id in capsys.readouterr().out
    with pytest.raises(SystemExit):  # --run-index is required
        main(["--root", str(tmp_path), "confirm", lesson.id, "runs/r8/e#1"])
    capsys.readouterr()
    assert main(["--root", str(tmp_path), "confirm", lesson.id, "runs/r8/e#1", "--run-index", "8"]) == 0
    assert json.loads(capsys.readouterr().out)["confirmations"] == 1
    assert main(["--root", str(tmp_path), "promote", lesson.id, "gate.booth.solid_floor"]) == 1
    assert "refused" in capsys.readouterr().err
    assert main(["--root", str(tmp_path), "confirm", lesson.id, "runs/r9/e#2", "--run-index", "9"]) == 0
    assert main(["--root", str(tmp_path), "promote", lesson.id, "gate.booth.solid_floor"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["status"] == "promoted"
    assert main(["--root", str(tmp_path), "report"]) == 0
    assert "promoted 1" in capsys.readouterr().out
