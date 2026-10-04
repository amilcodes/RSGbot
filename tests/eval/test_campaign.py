"""Campaign spec, append-only ledger, pass-bar math and seed-selection accounting."""

import pytest
from pydantic import ValidationError

from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import ResetRegime, Ruleset, RunMode, TimingTier
from rsg.eval import benchmarks as bm
from rsg.eval.campaign import BarKind, Campaign, CampaignSpec, PassBarStatus, campaign_ruleset, evaluate_pass_bar, load_attempts_jsonl, seed_selection_accounting
from rsg.eval.errors import CampaignIntegrityError, RegimeMixError
from rsg.eval.testing import SOURCE_HASH, death, make_attempt, make_manifest


def spec(**kw) -> CampaignSpec:
    base = dict(campaign_id="c1", regime=ResetRegime.NO_RESET, tier=TimingTier.PAUSE, n_seeds=100, source_tree_hash=SOURCE_HASH)
    base.update(kw)
    return CampaignSpec(**base)


def fill(c: Campaign, outcomes, *, start: int = 0, **kw):
    for i, o in enumerate(outcomes, start=start):
        c.record(make_attempt(f"r{i}", index=i, outcome=o, seed=str(1000 + i), igt_s=kw.get("igt_s", 3600.0), verified=kw.get("verified", True), tier=c.spec.tier, regime=c.spec.regime))


def test_spec_validation():
    s = spec()
    assert s.cap_minutes == 90 and len(s.spec_hash()) == 64
    assert spec(tier=TimingTier.REALTIME, mode=RunMode.RULESET_REALTIME).cap_minutes == 60
    with pytest.raises(ValidationError):
        spec(n_seeds=50)
    assert spec(n_seeds=5, smoke=True).smoke
    with pytest.raises(ValidationError):
        spec(source_tree_hash="xyz")
    with pytest.raises(ValidationError):
        spec(tier=TimingTier.REALTIME)  # RULESET_PAUSE mode with a realtime tier
    with pytest.raises(ValidationError):
        spec(body_kind="state")  # ruleset runs are pixel only
    with pytest.raises(ValidationError):
        spec(body_kind="teleporter")
    with pytest.raises(ValidationError):
        spec(mode=RunMode.VALIDATION)
    with pytest.raises(ValidationError):
        spec(mode=RunMode.OFFLINE_SIM, body_kind="sim", regime=ResetRegime.PIXEL_SEED_SELECTION)
    assert spec(mode=RunMode.REHEARSAL, body_kind="state").mode is RunMode.REHEARSAL


def test_ledger_integrity_rules():
    c = Campaign(spec())
    c.record(make_attempt("r0", index=0))
    with pytest.raises(CampaignIntegrityError):
        c.record(make_attempt("r2", index=2))  # skipped index: every attempt is published in order
    with pytest.raises(CampaignIntegrityError):
        c.record(make_attempt("r0", index=1))  # duplicate run
    with pytest.raises(CampaignIntegrityError):
        c.record(make_attempt("r1", index=1, campaign_id="other"))
    with pytest.raises(RegimeMixError):
        c.record(make_attempt("r1", index=1, regime=ResetRegime.PIXEL_SEED_SELECTION))
    with pytest.raises(RegimeMixError):
        c.record(make_attempt("r1", index=1, tier=TimingTier.REALTIME))
    with pytest.raises(CampaignIntegrityError):
        c.record(make_attempt("r1", index=1, source_hash="b" * 64))  # not the frozen build
    with pytest.raises(CampaignIntegrityError):
        c.record(make_attempt("r1", index=1, resets=1))  # a reset in the no-reset regime
    c.record(make_attempt("r1", index=1))
    assert len(c) == 2 and c.next_index() == 2 and not hasattr(c, "delete")


def test_ledger_persistence_and_reload(tmp_path):
    c = Campaign(spec(), tmp_path / "c1")
    fill(c, [AttemptOutcome.COMPLETED] * 3)
    again = Campaign.open(tmp_path / "c1")
    assert [a.run_id for a in again.attempts] == ["r0", "r1", "r2"] and again.seeds_seen() == {"1000", "1001", "1002"}
    assert len(load_attempts_jsonl(tmp_path / "c1" / Campaign.LEDGER)) == 3
    with pytest.raises(CampaignIntegrityError):
        Campaign(spec(campaign_id="c1", n_seeds=200), tmp_path / "c1")  # another spec in the same directory
    ledger = tmp_path / "c1" / Campaign.LEDGER
    lines = ledger.read_text().splitlines()
    ledger.write_text("\n".join([lines[0], lines[2]]) + "\n")  # an attempt removed after the fact
    with pytest.raises(CampaignIntegrityError):
        Campaign.open(tmp_path / "c1")
    ledger.write_text("{not json\n")
    with pytest.raises(CampaignIntegrityError):
        Campaign.open(tmp_path / "c1")
    with pytest.raises(CampaignIntegrityError):
        Campaign.open(tmp_path / "missing")


def test_pass_at_exactly_ninety_of_hundred():
    c = Campaign(spec())
    fill(c, [AttemptOutcome.COMPLETED] * 90 + [AttemptOutcome.DIED_UNRECOVERABLE] * 10)
    r = c.evaluate()
    assert r.status is PassBarStatus.PASS and r.completions == 90 and r.completion_rate == 0.9
    assert r.completions_needed == 90 and r.completion_ci95[0] < 0.9 < r.completion_ci95[1]
    assert r.outcomes == {"completed": 90, "died_unrecoverable": 10}


def test_fail_at_eighty_nine_and_early_fail():
    c = Campaign(spec())
    fill(c, [AttemptOutcome.COMPLETED] * 89 + [AttemptOutcome.STALLED] * 11)
    assert c.evaluate().status is PassBarStatus.FAIL
    early = Campaign(spec())
    fill(early, [AttemptOutcome.CRASHED] * 11)
    r = early.evaluate()
    assert r.status is PassBarStatus.FAIL and any("reachable" in x for x in r.reasons)
    on_track = Campaign(spec())
    fill(on_track, [AttemptOutcome.CRASHED] * 10)
    assert on_track.evaluate().status is PassBarStatus.INCOMPLETE


def test_over_cap_and_failed_verification_count_as_failures():
    c = Campaign(spec())
    fill(c, [AttemptOutcome.COMPLETED] * 88)
    fill(c, [AttemptOutcome.COMPLETED] * 2, start=88, igt_s=95 * 60.0)
    fill(c, [AttemptOutcome.COMPLETED] * 10, start=90, verified=False)
    r = c.evaluate()
    assert r.status is PassBarStatus.FAIL and r.completed_over_cap == 2 and r.failed_verification == 10 and r.completions == 88


def test_pending_verification_keeps_bar_incomplete():
    c = Campaign(spec())
    fill(c, [AttemptOutcome.COMPLETED] * 95)
    fill(c, [AttemptOutcome.COMPLETED] * 5, start=95, verified=None)
    r = c.evaluate()
    assert r.status is PassBarStatus.INCOMPLETE and r.pending_verification == 5


def test_not_configured_excluded_only_when_verified_never_played():
    c = Campaign(spec())
    c.record(make_attempt("nc", index=0, outcome=AttemptOutcome.NOT_CONFIGURED, verified=True))
    fill(c, [AttemptOutcome.COMPLETED] * 100, start=1)
    r = c.evaluate()
    assert r.status is PassBarStatus.PASS and r.excluded_not_configured == 1 and r.window_attempts == 100
    assert any("NOT_CONFIGURED" in x for x in r.reasons)


def test_unverified_not_configured_blocks_pass():
    c = Campaign(spec())
    c.record(make_attempt("nc", index=0, outcome=AttemptOutcome.NOT_CONFIGURED, verified=None))
    fill(c, [AttemptOutcome.COMPLETED] * 100, start=1)
    r = c.evaluate()
    assert r.status is PassBarStatus.INCOMPLETE and r.not_configured_pending == 1 and r.excluded_not_configured == 0


def test_relabelled_not_configured_counts_against_the_bar():
    # 20 bad worlds relabelled NOT_CONFIGURED (verify-run rejected them or they show play) cannot filter seeds
    c = Campaign(spec())
    for i in range(10):
        c.record(make_attempt(f"nc{i}", index=i, outcome=AttemptOutcome.NOT_CONFIGURED, verified=False))
    for i in range(10, 20):
        nc = make_attempt(f"nc{i}", index=i, outcome=AttemptOutcome.NOT_CONFIGURED, verified=True).model_copy(update={"deaths": (death("pearls"),)})
        c.record(nc)
    fill(c, [AttemptOutcome.COMPLETED] * 100, start=20)
    r = c.evaluate()
    assert r.status is PassBarStatus.FAIL and r.not_configured_counted == 20 and r.excluded_not_configured == 0
    assert r.completions == 80 and any("counted as failures" in x for x in r.reasons)


def test_invalid_windows():
    c = Campaign(spec())
    for i in range(100):
        c.record(make_attempt(f"r{i}", index=i, seed="same" if i < 2 else str(i)))
    assert c.evaluate().status is PassBarStatus.INVALID
    c2 = Campaign(spec())
    for i in range(100):
        c2.record(make_attempt(f"r{i}", index=i, seed=str(i), option_set_log=None if i == 5 else "o.jsonl"))
    r = c2.evaluate()
    assert r.status is PassBarStatus.INVALID and any("option set" in x for x in r.reasons)
    smoke = Campaign(spec(n_seeds=3, smoke=True))
    fill(smoke, [AttemptOutcome.COMPLETED] * 3)
    assert smoke.evaluate().status is PassBarStatus.INVALID
    big_cap = Campaign(spec(igt_cap_minutes=120))
    fill(big_cap, [AttemptOutcome.COMPLETED] * 100)
    assert big_cap.evaluate().status is PassBarStatus.INVALID


def test_missing_seeds_keep_incomplete():
    c = Campaign(spec())
    for i in range(100):
        c.record(make_attempt(f"r{i}", index=i, seed=None))
    r = c.evaluate()
    assert r.status is PassBarStatus.INCOMPLETE and any("seed" in x for x in r.reasons)


def test_seed_selection_is_not_judged_by_the_consistency_bar():
    s = spec(regime=ResetRegime.PIXEL_SEED_SELECTION)
    c = Campaign(s)
    for i in range(3):
        c.record(make_attempt(f"r{i}", index=i, regime=ResetRegime.PIXEL_SEED_SELECTION, resets=40, wall_clock_total_s=3600.0, igt_s=500.0 + i * 100, seed=str(i)))
    assert c.evaluate().status is PassBarStatus.NOT_APPLICABLE
    acc = c.accounting()
    assert acc.discarded_worlds == 120 and acc.worlds_generated == 123 and acc.completions == 3
    assert acc.wall_clock_total_s == 10800.0 and acc.wall_hours_per_completion == pytest.approx(1.0)
    assert acc.completions_under_minutes == {"15": 3, "10": 1}
    acc2 = seed_selection_accounting([make_attempt("x", regime=ResetRegime.PIXEL_SEED_SELECTION, wall_clock_total_s=None)], regime=ResetRegime.PIXEL_SEED_SELECTION)
    assert acc2.wall_clock_total_s is None and acc2.wall_clock_missing == 1
    # unverified completions are pending, never counted
    acc3 = seed_selection_accounting(
        [make_attempt("u", regime=ResetRegime.PIXEL_SEED_SELECTION, verified=None, igt_s=500.0), make_attempt("v", regime=ResetRegime.PIXEL_SEED_SELECTION, verified=True, igt_s=500.0)],
        regime=ResetRegime.PIXEL_SEED_SELECTION,
    )
    assert acc3.completions == 1 and acc3.pending_verification == 1 and acc3.completions_under_minutes["10"] == 1
    with pytest.raises(RegimeMixError):
        seed_selection_accounting([make_attempt("x")], regime=ResetRegime.PIXEL_SEED_SELECTION)


def test_regimes_never_mixed_in_pass_bar():
    with pytest.raises(RegimeMixError):
        evaluate_pass_bar(spec(), [make_attempt("a", regime=ResetRegime.PIXEL_SEED_SELECTION)])
    with pytest.raises(RegimeMixError):
        evaluate_pass_bar(spec(), [make_attempt("a", tier=TimingTier.REALTIME)])


def test_realtime_median_target_reported():
    s = spec(tier=TimingTier.REALTIME, mode=RunMode.RULESET_REALTIME)
    c = Campaign(s)
    fill(c, [AttemptOutcome.COMPLETED] * 100, igt_s=30 * 60.0)
    r = c.evaluate()
    assert r.status is PassBarStatus.PASS and r.median_target_minutes == (20, 40) and r.median_target_met is True
    c2 = Campaign(s)
    fill(c2, [AttemptOutcome.COMPLETED] * 100, igt_s=50 * 60.0)
    r2 = c2.evaluate()
    assert r2.median_target_met is False and r2.status is PassBarStatus.PASS
    assert any("median" in x and "target" in x for x in r2.reasons)
    from rsg.eval.reports import pass_bar_headline

    assert pass_bar_headline(r2) == "PASS (median target missed)" and pass_bar_headline(r) == "PASS"


def test_rehearsal_campaign_judged_on_the_b5_bar():
    s = spec(mode=RunMode.REHEARSAL, body_kind="state")
    c = Campaign(s)
    fill(c, [AttemptOutcome.COMPLETED] * 100, verified=None)  # rehearsal runs have no verify-run
    r = c.evaluate()
    assert r.status is PassBarStatus.PASS and r.bar_kind is BarKind.REHEARSAL_STAGE1
    assert r.completion_rate_min == bm.load().rehearsal_stage1_completion_min
    assert any("B5" in x for x in r.reasons)
    from rsg.eval.reports import pass_bar_headline

    assert "stage-one rehearsal bar" in pass_bar_headline(r)
    c2 = Campaign(s)
    fill(c2, [AttemptOutcome.COMPLETED] * 100, verified=False)  # a rejected run never counts
    assert c2.evaluate().status is PassBarStatus.FAIL
    ruleset = Campaign(spec())
    fill(ruleset, [AttemptOutcome.COMPLETED] * 100)
    assert ruleset.evaluate().bar_kind is BarKind.RULESET_CONSISTENCY


def test_offline_sim_has_no_pass_bar():
    s = spec(mode=RunMode.OFFLINE_SIM, body_kind="sim")
    c = Campaign(s)
    fill(c, [AttemptOutcome.COMPLETED] * 100)
    assert c.evaluate().status is PassBarStatus.NOT_APPLICABLE


def test_manifests_enforce_the_declaration_b6():
    s = spec()
    c = Campaign(s)
    fill(c, [AttemptOutcome.COMPLETED] * 100)
    template = campaign_ruleset(s)
    manifests = {a.run_id: make_manifest(a.run_id, template.model_copy(update={"run_id": a.run_id})) for a in c.attempts}
    assert c.evaluate(manifests=manifests).status is PassBarStatus.PASS
    missing = dict(manifests)
    missing.pop("r3")
    r = c.evaluate(manifests=missing)
    assert r.status is PassBarStatus.INVALID and any("without a run manifest" in x for x in r.reasons)
    wrong = dict(manifests)
    wrong["r4"] = make_manifest("r4", Ruleset.ruleset_run(TimingTier.PAUSE, run_id="r4", igt_cap_minutes=60))
    r = c.evaluate(manifests=wrong)
    assert r.status is PassBarStatus.INVALID and any("campaign declaration" in x for x in r.reasons)
    other_run = dict(manifests)
    other_run["r5"] = manifests["r6"]  # a manifest naming another run
    assert c.evaluate(manifests=other_run).status is PassBarStatus.INVALID
