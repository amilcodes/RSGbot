"""Markdown / JSON reports, RULESET.md declaration and the six-build checklist."""

import json

import pytest

from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import ResetRegime, Ruleset, TimingTier
from rsg.eval.ablations import AblationMatrix, evaluate_matrix
from rsg.eval.campaign import Campaign, CampaignSpec
from rsg.eval.errors import RegimeMixError
from rsg.eval.field_tests import BastionFinderTrial, BearingClaim, FieldTestConfig, FieldTestResult, score_trial, summarize
from rsg.eval.reports import (
    BuildStatus,
    attempts_table_markdown,
    build_campaign_report,
    campaign_ruleset,
    declaration_consistency,
    render_ablation_markdown,
    render_campaign_markdown,
    render_checklist_markdown,
    render_field_test_markdown,
    render_scenarios_markdown,
    render_verify_markdown,
    six_build_checklist,
    training_spend_allowed,
    write_report_bundle,
)
from rsg.eval.scenarios import scenario_report, score_scenarios
from rsg.eval.sources import OracleOrigin, ScenarioOutcome, ScenarioRecordTruth
from rsg.eval.testing import SOURCE_HASH, death, make_attempt, make_manifest
from rsg.eval.verify_run import VerifyInputs, declaration_hash, declaration_hash_line, verify_run


def campaign(n_done: int = 3, regime: ResetRegime = ResetRegime.NO_RESET) -> Campaign:
    c = Campaign(CampaignSpec(campaign_id="c1", regime=regime, tier=TimingTier.PAUSE, n_seeds=100, source_tree_hash=SOURCE_HASH, model_ids={"strategist": "m1"}))
    for i in range(n_done):
        c.record(make_attempt(f"r{i}", index=i, seed=str(i), deaths=[death("pearls")] if i == 0 else [], igt_s=3000 + i * 60, regime=regime, resets=5 if regime is ResetRegime.PIXEL_SEED_SELECTION else 0, wall_clock_total_s=4000.0))
    c.record(make_attempt(f"r{n_done}", index=n_done, outcome=AttemptOutcome.STALLED, phases_reached=4, seed="x", regime=regime, verified=None))
    return c


def test_checklist():
    items = six_build_checklist({"B1_validation_world": BuildStatus.PASSED, "B2_overlay_reader": (BuildStatus.IN_PROGRESS, "runs/b2")})
    assert [i.id for i in items][:2] == ["B1_validation_world", "B2_overlay_reader"] and len(items) == 6
    assert items[1].evidence == "runs/b2" and items[2].status is BuildStatus.NOT_STARTED
    assert not training_spend_allowed(items)
    assert training_spend_allowed(six_build_checklist({i.id: BuildStatus.PASSED for i in items}))
    md = render_checklist_markdown(items)
    assert "[x] **B1_validation_world**" in md and "Training spend allowed: no" in md
    with pytest.raises(KeyError):
        six_build_checklist({"B7_vibes": BuildStatus.PASSED})


def test_campaign_report_and_bundle(tmp_path):
    c = campaign()
    rs = campaign_ruleset(c.spec)
    manifests = {f"r{i}": make_manifest(f"r{i}", rs.model_copy(update={"run_id": f"r{i}"})) for i in range(4)}
    manifests["bad"] = make_manifest("bad", Ruleset.ruleset_run(TimingTier.PAUSE, run_id="bad", igt_cap_minutes=200))
    report = build_campaign_report(c, manifests=manifests, build_statuses={"B6_ruleset_declaration": BuildStatus.PASSED})
    assert report.pass_bar.status.value == "incomplete" and len(report.attempts) == 4
    assert report.ruleset_hash == rs.ruleset_hash() and f"Ruleset hash: {rs.ruleset_hash()}" in report.ruleset_declaration
    assert f"{declaration_hash_line(rs)}" in report.ruleset_declaration and report.declaration_hash == declaration_hash(rs)
    assert set(report.attempt_declarations) == {"r0", "r1", "r2", "r3", "bad"}
    assert f"Source hash (frozen build): {SOURCE_HASH}" in report.ruleset_declaration and "Model strategist: m1" in report.ruleset_declaration
    checks = {d.run_id: d for d in report.declaration_checks}
    assert not checks["r0"].problems and checks["bad"].problems and not checks["bad"].matches_campaign
    md = render_campaign_markdown(report)
    for needle in ("# Campaign c1", "## Pass bar", "INCOMPLETE", "## Every attempt", "| r3 |", "pending", "## Splits against the MCSR Elo-band table", "2100+", "## Death attribution", "bastion", "B6_ruleset_declaration", "bad:"):
        assert needle in md, needle
    paths = write_report_bundle(tmp_path / "out", report)
    doc = json.loads(paths["json"].read_text())
    assert doc["spec"]["campaign_id"] == "c1" and doc["pass_bar"]["status"] == "incomplete"
    assert paths["ruleset"].read_text() == report.ruleset_declaration
    assert paths["markdown"].read_text().startswith("# Campaign c1")
    assert f"Ruleset hash: {manifests['r1'].ruleset_hash}" in paths["ruleset:r1"].read_text()
    # an attempt without a manifest makes the bar INVALID (B6) and is listed
    partial = {k: v for k, v in manifests.items() if k != "r3"}
    rep2 = build_campaign_report(c, manifests=partial)
    assert rep2.pass_bar.status.value == "invalid" and any(d.run_id == "r3" and d.problems for d in rep2.declaration_checks)


def test_published_ruleset_md_verifies_every_attempt(tmp_path):
    """The campaign RULESET.md (and each per-attempt file) satisfies verify-run's declaration_hash check."""
    c = campaign()
    rs = campaign_ruleset(c.spec)
    manifests = {a.run_id: make_manifest(a.run_id, rs.model_copy(update={"run_id": a.run_id})) for a in c.attempts}
    paths = write_report_bundle(tmp_path / "out", build_campaign_report(c, manifests=manifests))
    for run_id, m in manifests.items():
        for md_path in (paths["ruleset"], paths[f"ruleset:{run_id}"]):
            rep = verify_run(VerifyInputs(manifest=m, attempt=next(a for a in c.attempts if a.run_id == run_id), declaration_markdown=md_path.read_text()))
            assert rep.by_id("declaration_hash").status.value == "pass", (run_id, md_path)
    assert paths["ruleset"].read_text().count(f"Ruleset hash: {manifests['r0'].ruleset_hash}") == 0  # the template's own hash differs


def test_seed_selection_report_has_accounting():
    c = campaign(regime=ResetRegime.PIXEL_SEED_SELECTION)
    md = render_campaign_markdown(build_campaign_report(c))
    assert "## Seed-selection accounting" in md and "NOT_APPLICABLE" in md and "discarded by the agent's own pixels" in md


def test_tables_never_mix_regimes():
    a = make_attempt("a")
    b = make_attempt("b", regime=ResetRegime.PIXEL_SEED_SELECTION)
    with pytest.raises(RegimeMixError):
        attempts_table_markdown([a, b])
    with pytest.raises(RegimeMixError):
        attempts_table_markdown([a, make_attempt("c", tier=TimingTier.REALTIME)])
    md = attempts_table_markdown([a])
    assert "| a |" in md and "3600" not in md and "1:00:00*" in md


def test_declaration_consistency_flags_other_builds():
    c = campaign()
    rs = campaign_ruleset(c.spec).model_copy(update={"run_id": "r9"})
    out = declaration_consistency(c.spec, {"r9": make_manifest("r9", rs, source_hash="b" * 64)})
    assert any("source hash" in p for p in out[0].problems)
    tampered = make_manifest("r8", rs).model_copy(update={"ruleset_hash": "0" * 64})
    assert any("mismatch" in p for p in declaration_consistency(c.spec, {"r8": tampered})[0].problems)


def test_other_renderers():
    v = verify_run(VerifyInputs())
    assert "REJECTED" in render_verify_markdown(v)
    cfg = FieldTestConfig(detection_radius_blocks=100)
    scores = (score_trial(BastionFinderTrial(trial_id="t", origin=(0, 70, 0), claim=BearingClaim(detected=False)), [], cfg),)
    md = render_field_test_markdown(FieldTestResult(summary=summarize(scores, cfg, unscored={"u": "missing world"}), scores=scores))
    assert "Bastion-finder field test" in md and "u: missing world" in md
    m = AblationMatrix.perception_ladder()
    res = evaluate_matrix(m, {"perception_ladder=state_all": [make_attempt("s")], "perception_ladder=pixel_all": [make_attempt("p", outcome=AttemptOutcome.STALLED, phases_reached=2)]})
    md = render_ablation_markdown(res)
    assert "(baseline)" in md and "DROPS" in md and "First failing rung: pixel_all" in md
    rec = ScenarioRecordTruth(origin=OracleOrigin.FIXTURE, run_id="x", scenario="portal.lava_pool_cast", outcome=ScenarioOutcome.SUCCESS)
    md = render_scenarios_markdown(scenario_report(score_scenarios([rec]), required=["end.dragon_perch"]))
    assert "portal.lava_pool_cast" in md and "Missing scenarios: end.dragon_perch" in md
