"""Ablation matrices: catalogue, overrides, scoring, ladder check, unmixed regimes."""

import pytest
from pydantic import ValidationError

from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import ResetRegime, RunMode, TimingTier
from rsg.eval.ablations import AXIS_ARBITER, AXIS_PERCEPTION, AblationCell, AblationMatrix, cell_overrides, evaluate_matrix, summarize_cell
from rsg.eval.errors import CampaignIntegrityError, RegimeMixError
from rsg.eval.testing import death, make_attempt


def runs(prefix: str, completed: int, total: int, **kw):
    return [make_attempt(f"{prefix}{i}", index=i, outcome=AttemptOutcome.COMPLETED if i < completed else AttemptOutcome.STALLED, phases_reached=4, **kw) for i in range(total)]


def test_catalogued_matrices():
    arb = AblationMatrix.arbiter()
    assert [c.cell_id for c in arb.cells()] == ["arbiter=coded", "arbiter=jev_hosted_or_openjev", "arbiter=random"]
    b4 = AblationMatrix.knowledge_x_pause()
    assert len(b4.cells()) == 6 and b4.baseline_cell().cell_id == "knowledge=phase_cards|pause=pause"
    assert b4.mode is RunMode.RULESET_PAUSE
    assert b4.run_mode(AblationCell.of(knowledge="none", pause="no_pause")) is RunMode.RULESET_REALTIME
    assert b4.run_mode(AblationCell.of(knowledge="none", pause="pause")) is RunMode.RULESET_PAUSE
    ladder = AblationMatrix.perception_ladder()
    assert len(ladder.cells()) == 6 and ladder.mode is RunMode.REHEARSAL
    assert AblationMatrix.pause().run_mode(AblationCell.of(pause="no_pause")) is RunMode.REHEARSAL


def test_matrix_validation():
    with pytest.raises(ValidationError):
        AblationMatrix(matrix_id="x", axes=(("vibes", ("a",)),))
    with pytest.raises(ValidationError):
        AblationMatrix(matrix_id="x", axes=((AXIS_ARBITER, ("coded", "oracle")),))
    with pytest.raises(ValidationError):
        AblationMatrix(matrix_id="x", axes=((AXIS_ARBITER, ("coded",)), (AXIS_ARBITER, ("random",))))
    with pytest.raises(ValidationError):
        AblationMatrix(matrix_id="x", axes=((AXIS_PERCEPTION, ("state_all",)),), mode=RunMode.RULESET_PAUSE)
    with pytest.raises(ValidationError):
        AblationMatrix(matrix_id="x", axes=((AXIS_ARBITER, ("coded",)),), baseline=AblationCell.of(arbiter="random"))


def test_cell_overrides():
    o = cell_overrides(AblationCell.of(arbiter="jev_hosted_or_openjev"), jev_variant="openjev")
    assert o.settings == {"models.arbiter": "openjev"} and o.notes
    assert cell_overrides(AblationCell.of(arbiter="random")).settings == {"models.arbiter": "random"}
    o = cell_overrides(AblationCell.of(knowledge="large_static_kb", pause="no_pause"))
    assert o.timing_tier is TimingTier.REALTIME and o.settings["run.timing_tier"] == "realtime" and o.knowledge_mode == "large_static_kb"
    s = cell_overrides(AblationCell.of(perception_ladder="state_all"))
    assert s.body_kind == "state" and s.pixel_channels == ()
    f3 = cell_overrides(AblationCell.of(perception_ladder="overlay_f3"))
    assert f3.body_kind == "hybrid" and f3.pixel_channels == ("f3", "pie_chart")
    det = cell_overrides(AblationCell.of(perception_ladder="detector_entities"))
    assert "detections" in det.pixel_channels and det.detector_scope == "entities"
    allp = cell_overrides(AblationCell.of(perception_ladder="pixel_all"))
    assert "audio" not in allp.pixel_channels and len(allp.pixel_channels) == 11
    with pytest.raises(ValueError):
        cell_overrides(AblationCell.of(arbiter="coded"), jev_variant="gpt")


def test_evaluate_arbiter_matrix():
    m = AblationMatrix.arbiter()
    data = {"arbiter=coded": runs("c", 18, 20), "arbiter=jev_hosted_or_openjev": runs("j", 17, 20), "arbiter=random": runs("r", 2, 20)}
    res = evaluate_matrix(m, data)
    cells = {c.cell_id: c for c in res.cells}
    assert res.baseline == "arbiter=coded" and cells["arbiter=coded"].p_vs_baseline is None
    assert cells["arbiter=random"].delta_points_vs_baseline == pytest.approx(-80.0) and cells["arbiter=random"].p_vs_baseline < 1e-5
    assert cells["arbiter=jev_hosted_or_openjev"].p_vs_baseline > 0.5
    assert cells["arbiter=coded"].milestone_reach["dragon.killed"] == pytest.approx(0.9)
    assert res.ladder_max_drop_points is None and res.source_hash is not None


def test_cell_summary_metrics():
    atts = runs("a", 1, 2) + [make_attempt("nc", index=9, outcome=AttemptOutcome.NOT_CONFIGURED)]
    atts[1] = atts[1].model_copy(update={"deaths": (death("pearls"), death("pearls"))})
    r = summarize_cell(AblationCell.of(arbiter="coded"), atts)
    assert r.n == 2 and r.completions == 1 and r.deaths_per_attempt == 1.0
    assert r.terminal_phases == {"dragon": 1, "pearls": 1} and r.tier == "pause"
    empty = summarize_cell(AblationCell.of(arbiter="coded"), [])
    assert empty.n == 0 and empty.completion_rate is None and empty.median_igt_s is None


def test_perception_ladder_drop_check():
    m = AblationMatrix.perception_ladder()
    rates = {"state_all": 18, "overlay_f3": 18, "overlay_plus_hud_gui": 17, "detector_entities": 17, "detector_blocks": 12, "pixel_all": 10}
    data = {f"perception_ladder={k}": runs(k, v, 20) for k, v in rates.items()}
    res = evaluate_matrix(m, data)
    assert res.ladder_max_drop_points == 5
    assert res.ladder_holds["overlay_plus_hud_gui"] and res.ladder_holds["detector_entities"]  # 90% -> 85%: exactly 5 points
    assert not res.ladder_holds["detector_blocks"] and res.ladder_first_failing_rung == "detector_blocks"


def test_regimes_builds_and_tiers_never_mixed():
    m = AblationMatrix.arbiter()
    with pytest.raises(RegimeMixError):
        evaluate_matrix(m, {"arbiter=coded": runs("c", 1, 2, regime=ResetRegime.PIXEL_SEED_SELECTION)})
    with pytest.raises(CampaignIntegrityError):
        evaluate_matrix(m, {"arbiter=coded": runs("c", 1, 2), "arbiter=random": runs("r", 1, 2, source_hash="b" * 64)})
    with pytest.raises(CampaignIntegrityError):
        evaluate_matrix(m, {"arbiter=oracle": runs("c", 1, 2)})
    b4 = AblationMatrix.knowledge_x_pause()
    with pytest.raises(RegimeMixError):
        evaluate_matrix(b4, {"knowledge=none|pause=no_pause": runs("n", 1, 2)})  # pause-tier records in a no-pause cell
    ok = evaluate_matrix(b4, {"knowledge=none|pause=no_pause": runs("n", 1, 2, tier=TimingTier.REALTIME), "knowledge=phase_cards|pause=pause": runs("p", 2, 2)})
    assert {c.cell_id: c.tier for c in ok.cells}["knowledge=none|pause=no_pause"] == "realtime"


def test_ruleset_matrix_counts_only_verified_completions():
    m = AblationMatrix.knowledge_x_pause()
    assert m.mode is RunMode.RULESET_PAUSE and not m.counts_unverified
    cell = "knowledge=phase_cards|pause=pause"
    atts = runs("v", 4, 6) + [make_attempt(f"u{i}", index=10 + i, verified=None) for i in range(3)] + [make_attempt("f", index=20, verified=False)]
    res = evaluate_matrix(m, {cell: atts})
    c = next(x for x in res.cells if x.cell_id == cell)
    assert c.completions == 4 and c.pending_verification == 3 and c.n == 10
    assert not res.count_unverified and res.mode is RunMode.RULESET_PAUSE
    rehearsal = AblationMatrix.arbiter()
    assert rehearsal.counts_unverified
    r2 = evaluate_matrix(rehearsal, {"arbiter=coded": atts})
    c2 = next(x for x in r2.cells if x.cell_id == "arbiter=coded")
    assert c2.completions == 7 and c2.pending_verification == 0  # rejected runs never count
    explicit = AblationMatrix.arbiter(count_unverified=False)
    assert next(x for x in evaluate_matrix(explicit, {"arbiter=coded": atts}).cells if x.cell_id == "arbiter=coded").completions == 4
    from rsg.eval.reports import render_ablation_markdown

    assert "only verify-run-certified completions counted" in render_ablation_markdown(res)
    assert "unverified completions counted" in render_ablation_markdown(r2)
