"""Reports: JSON (machine-readable, stable) and Markdown (published with every result).

* :func:`build_campaign_report` / :func:`render_campaign_markdown`: the campaign table
  (every attempt, one regime and tier only), the pass-bar verdict, seed-selection
  accounting, Elo-band split comparison, death attribution, the RULESET.md declaration
  with its hash and the six-build checklist.
* :func:`render_verify_markdown`, :func:`render_field_test_markdown`,
  :func:`render_ablation_markdown`, :func:`render_scenarios_markdown`.
* :func:`write_report_bundle` writes ``report.json``, ``REPORT.md``, ``RULESET.md`` (the
  campaign declaration, carrying the run-id-free declaration hash every attempt's
  manifest is checked against) and ``rulesets/<run_id>.md`` (each attempt's own
  declaration with its exact ruleset hash) when manifests were supplied.

Tables never mix regimes or tiers (:func:`attempts_table_markdown` raises
``RegimeMixError``).
"""

import hashlib
import json
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.records import AttemptRecord, RunManifest
from rsg.core.ruleset import ResetRegime, Ruleset

from . import benchmarks as bm
from .ablations import AblationResults
from .attribution import DeathAttribution, SegmentComparison, attribute_deaths, campaign_split_comparison
from .benchmarks import format_mmss
from .campaign import BarKind, Campaign, CampaignSpec, PassBarResult, PassBarStatus, SeedSelectionAccounting, campaign_ruleset, manifest_declaration_problems
from .errors import RegimeMixError
from .field_tests import FieldTestResult
from .logs import LoggedEvent
from .scenarios import ScenarioReport
from .verify_run import VerifyReport, declaration_hash, declaration_hash_line


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100.0 * x:.1f}%"


def _ci(ci: tuple[float, float] | None) -> str:
    return "-" if ci is None else f"[{100 * ci[0]:.1f}%, {100 * ci[1]:.1f}%]"


def _num(x: float | None, fmt: str = "{:.2f}") -> str:
    return "-" if x is None else fmt.format(x)


def _table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    for r in rows:
        lines.append("| " + " | ".join(str(c).replace("|", "\\|") for c in r) + " |")
    return lines


# --- six builds ---------------------------------------------------------------------------------------


class BuildStatus(StrEnum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    PASSED = "passed"
    FAILED = "failed"


class BuildChecklistItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    what: str
    pass_criterion: str
    status: BuildStatus = BuildStatus.NOT_STARTED
    evidence: str | None = None


def six_build_checklist(statuses: Mapping[str, BuildStatus | tuple[BuildStatus, str | None]] | None = None) -> list[BuildChecklistItem]:
    """The ordered six builds with their status (unknown ids raise; missing ones are NOT_STARTED)."""
    statuses = dict(statuses or {})
    builds = bm.load().six_builds
    unknown = set(statuses) - {b.id for b in builds}
    if unknown:
        raise KeyError(f"unknown build ids: {sorted(unknown)}")
    out = []
    for b in builds:
        st = statuses.get(b.id, BuildStatus.NOT_STARTED)
        status, evidence = (st if isinstance(st, tuple) else (st, None))
        out.append(BuildChecklistItem(id=b.id, what=b.what, pass_criterion=b.pass_criterion, status=BuildStatus(status), evidence=evidence))
    return out


def training_spend_allowed(items: Sequence[BuildChecklistItem]) -> bool:
    """All six builds come before any training spend."""
    return bool(items) and all(i.status is BuildStatus.PASSED for i in items)


def render_checklist_markdown(items: Sequence[BuildChecklistItem]) -> str:
    mark = {BuildStatus.PASSED: "[x]", BuildStatus.FAILED: "[!]", BuildStatus.IN_PROGRESS: "[~]", BuildStatus.NOT_STARTED: "[ ]"}
    lines = ["## Six builds (before any training spend)", ""]
    for i in items:
        ev = f" Evidence: {i.evidence}." if i.evidence else ""
        lines.append(f"- {mark[i.status]} **{i.id}** ({i.status.value}): {i.what} Pass: {i.pass_criterion}{ev}")
    lines += ["", f"Training spend allowed: {'yes' if training_spend_allowed(items) else 'no'}", ""]
    return "\n".join(lines)


# --- ruleset declaration ----------------------------------------------------------------------------------


class DeclarationCheck(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    ruleset_hash: str
    hash_ok: bool
    matches_campaign: bool
    problems: tuple[str, ...] = ()


def declaration_consistency(spec: CampaignSpec, manifests: Mapping[str, RunManifest], attempts: Sequence[AttemptRecord] | None = None) -> list[DeclarationCheck]:
    """B6: every attempt's manifest carries a hash-matched ruleset equal to the campaign's (bar run id).

    With ``attempts``, an attempt without a manifest is listed as a failure too.
    """
    out = []
    for run_id, m in sorted(manifests.items()):
        hash_ok, same, problems = manifest_declaration_problems(spec, m, run_id=run_id)
        out.append(DeclarationCheck(run_id=run_id, ruleset_hash=m.ruleset_hash, hash_ok=hash_ok, matches_campaign=same, problems=tuple(problems)))
    for a in attempts or ():
        if a.run_id not in manifests:
            out.append(DeclarationCheck(run_id=a.run_id, ruleset_hash="", hash_ok=False, matches_campaign=False, problems=("no run manifest for this attempt",)))
    return out


def campaign_declaration_markdown(spec: CampaignSpec) -> str:
    """The campaign RULESET.md: the declared ruleset plus its run-id-free declaration hash.

    ``Ruleset hash`` in it is the campaign template's own (run id ``campaign:<id>``); the
    ``Declaration hash (run id excluded)`` line is what each attempt's manifest matches
    (verify-run's ``declaration_hash`` check accepts it).
    """
    rs = campaign_ruleset(spec)
    body = rs.declaration_markdown(source_hash=spec.source_tree_hash, config_hash=spec.config_hash, model_ids=spec.model_ids)
    lines = body.splitlines()
    at = next((i + 1 for i, line in enumerate(lines) if line.startswith("- Ruleset hash:")), len(lines))
    lines.insert(at, f"- {declaration_hash_line(rs)}")
    return "\n".join(lines) + ("\n" if body.endswith("\n") else "")


def attempt_declaration_markdown(manifest: RunManifest) -> str | None:
    """One attempt's own RULESET.md, rendered from its manifest (``None`` if the ruleset does not validate)."""
    try:
        rs = Ruleset.model_validate(manifest.ruleset)
    except Exception:
        return None
    return rs.declaration_markdown(source_hash=manifest.source_hash, config_hash=manifest.config_hash, model_ids=manifest.model_ids)


# --- campaign report ---------------------------------------------------------------------------------------


class AttemptRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int | None
    run_id: str
    seed: str | None
    outcome: str
    terminal_phase: str | None
    igt_s: float
    igt_source: str
    rta_s: float
    pauses: int
    paused_s: float
    retimed_igt_s: float | None
    over_cap: bool
    deaths: int
    milestones: int
    resets: int
    verified: bool | None


def attempt_rows(attempts: Sequence[AttemptRecord]) -> list[AttemptRow]:
    _require_one_regime(attempts)
    return [
        AttemptRow(
            index=a.attempt_index,
            run_id=a.run_id,
            seed=a.seed,
            outcome=a.outcome.value,
            terminal_phase=a.terminal_phase,
            igt_s=a.timing.igt_seconds,
            igt_source=a.timing.igt_source,
            rta_s=a.timing.rta_seconds,
            pauses=a.timing.pause_count,
            paused_s=a.timing.paused_seconds,
            retimed_igt_s=a.timing.retimed_igt_seconds if a.timing.retime_applies else None,
            over_cap=a.timing.over_cap,
            deaths=len(a.deaths),
            milestones=len({s.milestone_id for s in a.splits}),
            resets=a.resets,
            verified=a.verified,
        )
        for a in attempts
    ]


def _require_one_regime(attempts: Sequence[AttemptRecord]) -> None:
    regimes = {a.regime for a in attempts}
    tiers = {a.timing_tier for a in attempts}
    if len(regimes) > 1:
        raise RegimeMixError(f"one table may not mix regimes: {sorted(regimes)}")
    if len(tiers) > 1:
        raise RegimeMixError(f"one table may not mix timing tiers: {sorted(tiers)}")


def attempts_table_markdown(attempts: Sequence[AttemptRecord]) -> str:
    """Every attempt as one Markdown table (raises ``RegimeMixError`` on mixed regimes or tiers)."""
    return attempts_table_markdown_rows(attempt_rows(attempts))


class CampaignReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    generated_utc: str = Field(default_factory=_utc_now)
    spec: CampaignSpec
    spec_hash: str
    pass_bar: PassBarResult
    attempts: tuple[AttemptRow, ...]
    accounting: SeedSelectionAccounting
    splits: tuple[SegmentComparison, ...]
    deaths: DeathAttribution
    ruleset_declaration: str
    ruleset_hash: str
    declaration_hash: str  # run-id-free: equal for every attempt carrying the campaign declaration
    declaration_sha256: str
    declaration_checks: tuple[DeclarationCheck, ...] = ()
    attempt_declarations: dict[str, str] = Field(default_factory=dict)  # run id -> that attempt's RULESET.md
    checklist: tuple[BuildChecklistItem, ...] = ()


def build_campaign_report(
    campaign: Campaign,
    *,
    events_by_run: Mapping[str, Sequence[LoggedEvent]] | None = None,
    manifests: Mapping[str, RunManifest] | None = None,
    build_statuses: Mapping[str, BuildStatus | tuple[BuildStatus, str | None]] | None = None,
) -> CampaignReport:
    """The campaign report. With ``manifests``, B6 is enforced in the pass bar and each attempt's RULESET.md is included."""
    spec = campaign.spec
    attempts = list(campaign.attempts)
    rs = campaign_ruleset(spec)
    declaration = campaign_declaration_markdown(spec)
    per_attempt = {}
    for run_id, m in sorted((manifests or {}).items()):
        md = attempt_declaration_markdown(m)
        if md is not None:
            per_attempt[run_id] = md
    return CampaignReport(
        spec=spec,
        spec_hash=spec.spec_hash(),
        pass_bar=campaign.evaluate(manifests=manifests),
        attempts=tuple(attempt_rows(attempts)),
        accounting=campaign.accounting(),
        splits=tuple(campaign_split_comparison(attempts, events_by_run)),
        deaths=attribute_deaths(attempts),
        ruleset_declaration=declaration,
        ruleset_hash=rs.ruleset_hash(),
        declaration_hash=declaration_hash(rs),
        declaration_sha256=hashlib.sha256(declaration.encode()).hexdigest(),
        declaration_checks=tuple(declaration_consistency(spec, manifests, attempts) if manifests is not None else ()),
        attempt_declarations=per_attempt,
        checklist=tuple(six_build_checklist(build_statuses)),
    )


def render_splits_markdown(splits: Sequence[SegmentComparison]) -> str:
    table = bm.load().elo
    header = ["segment", "agent (median)", "n", *table.band_order, "equivalent band"]
    rows = []
    for s in splits:
        rows.append(
            (
                s.segment,
                format_mmss(s.agent_seconds),
                s.n,
                *(format_mmss(s.band_medians[b]) for b in table.band_order),
                s.equivalent_band or ("slower than all bands" if s.slower_than_all_bands else "-"),
            )
        )
    return "\n".join(["## Splits against the MCSR Elo-band table", "", f"Source: {table.source} (winners' median segment durations).", "", *_table(header, rows), ""])


def render_deaths_markdown(d: DeathAttribution) -> str:
    rows = [
        (c.category, c.deaths, _pct(c.observed_share), _pct(c.prior_share), _num(c.expected_deaths, "{:.1f}"), _num(c.ratio_to_prior), _num(c.p_value, "{:.3g}"))
        for c in d.categories
    ]
    per_run = [(r.name, f"{r.numerator}/{r.denominator}", _pct(r.rate), _ci(r.ci95), _pct(r.prior)) for r in d.per_run]
    causes = ", ".join(f"{k} {v}" for k, v in d.by_cause.items()) or "none"
    return "\n".join(
        [
            "## Death attribution against the MCSR prior",
            "",
            f"{d.total_deaths} deaths over {d.attempts} attempts ({d.unrecoverable} unrecoverable). Causes: {causes}.",
            "",
            *_table(["category", "deaths", "share", "prior share", "expected", "ratio", "p (exact binomial)"], rows),
            "",
            *_table(["per-run rate", "count", "rate", "95% CI", "MCSR prior"], per_run),
            "",
            f"Prior: {d.prior_source}. {d.note}",
            "",
        ]
    )


def pass_bar_headline(p: PassBarResult) -> str:
    """``PASS``, ``PASS (median target missed)``, ``FAIL`` ... with the bar's kind when it is not the headline bar."""
    head = p.status.value.upper()
    if p.status is PassBarStatus.PASS and p.median_target_met is False:
        head += " (median target missed)"
    if p.bar_kind is BarKind.REHEARSAL_STAGE1:
        head += " [stage-one rehearsal bar B5, not the ruleset consistency bar]"
    return head


def render_pass_bar_markdown(p: PassBarResult) -> str:
    lines = [
        "## Pass bar",
        "",
        f"**{pass_bar_headline(p)}**: {p.completions} verified completions in {p.window_attempts} of {p.n_required} attempts "
        f"(rate {_pct(p.completion_rate)}, 95% CI {_ci(p.completion_ci95)}); bar {_pct(p.completion_rate_min)} "
        f"({p.completions_needed} of {p.n_required}) inside {p.igt_cap_minutes:g} minutes IGT, tier {p.tier.value}, regime {p.regime.value}.",
        "",
        f"Median IGT of completions: {format_mmss(p.median_igt_completed_s)}"
        + (f" (target {p.median_target_minutes[0]:g}-{p.median_target_minutes[1]:g} min: {'met' if p.median_target_met else 'not met'})" if p.median_target_minutes and p.median_target_met is not None else ""),
        "",
    ]
    if p.reasons:
        lines += [f"- {r}" for r in p.reasons] + [""]
    if p.outcomes:
        lines += ["Outcomes: " + ", ".join(f"{k} {v}" for k, v in sorted(p.outcomes.items())), ""]
    return "\n".join(lines)


def render_accounting_markdown(a: SeedSelectionAccounting) -> str:
    if a.regime is ResetRegime.NO_RESET:
        return "\n".join(["## Seed accounting", "", f"No resets: {a.attempts} worlds played, {a.discarded_worlds} discarded; {a.completions} verified completions ({a.pending_verification} awaiting verify-run).", ""])
    return "\n".join(
        [
            "## Seed-selection accounting",
            "",
            f"Worlds generated {a.worlds_generated} ({a.discarded_worlds} discarded by the agent's own pixels), attempts {a.attempts}, verified completions {a.completions} ({a.pending_verification} awaiting verify-run, not counted).",
            f"All wall-clock time: {format_mmss(a.wall_clock_total_s)}" + (f" ({a.wall_clock_missing} attempt(s) missing wall time)" if a.wall_clock_missing else ""),
            f"Wall hours per completion: {_num(a.wall_hours_per_completion)}; worlds per completion: {_num(a.worlds_per_completion, '{:.1f}')}",
            "Completions under: " + ", ".join(f"{k} min: {v}" for k, v in a.completions_under_minutes.items()),
            "",
        ]
    )


def render_campaign_markdown(r: CampaignReport) -> str:
    s = r.spec
    head = [
        f"# Campaign {s.campaign_id}",
        "",
        f"- Regime: {s.regime.value}; tier: {s.tier.value}; mode: {s.mode.value}; body: {s.body_kind}",
        f"- Frozen build (source_tree_hash): {s.source_tree_hash}",
        f"- Config hash: {s.config_hash or '-'}",
        *(f"- Model {k}: {v}" for k, v in sorted(s.model_ids.items())),
        f"- Seeds: {s.n_seeds} consecutive fresh unfiltered{' (SMOKE: cannot pass the bar)' if s.smoke else ''}",
        f"- Spec hash: {r.spec_hash}",
        f"- Ruleset hash: {r.ruleset_hash}; declaration hash (run id excluded): {r.declaration_hash}; RULESET.md sha256: {r.declaration_sha256}",
        f"- Generated: {r.generated_utc}",
        "",
    ]
    parts = [
        "\n".join(head),
        render_pass_bar_markdown(r.pass_bar),
        render_accounting_markdown(r.accounting),
        "## Every attempt\n\n" + (attempts_table_markdown_rows(r.attempts) if r.attempts else "No attempts recorded.") + "\n",
        render_splits_markdown(r.splits),
        render_deaths_markdown(r.deaths),
    ]
    if r.declaration_checks:
        bad = [c for c in r.declaration_checks if c.problems]
        parts.append(
            "## Declaration checks (B6)\n\n"
            + (f"All {len(r.declaration_checks)} manifests carry the campaign ruleset with a matching hash.\n" if not bad else "\n".join(f"- {c.run_id}: {'; '.join(c.problems)}" for c in bad) + "\n")
        )
    if r.checklist:
        parts.append(render_checklist_markdown(r.checklist))
    parts.append(
        "## Ruleset declaration\n\nThe full RULESET.md is published beside this report (sha256 above); every attempt's manifest "
        "matches its run-id-free declaration hash."
        + (f" Each attempt's own declaration is under rulesets/ ({len(r.attempt_declarations)} files)." if r.attempt_declarations else "")
        + "\n"
    )
    return "\n".join(parts)


ATTEMPT_HEADER = ["#", "run", "seed", "outcome", "terminal phase", "IGT", "RTA", "pauses", "paused", "retimed IGT", "deaths", "milestones", "resets", "verified"]


def attempts_table_markdown_rows(rows: Sequence[AttemptRow]) -> str:
    header = ATTEMPT_HEADER
    body = [
        (
            r.index if r.index is not None else "-",
            r.run_id,
            r.seed or "-",
            r.outcome,
            r.terminal_phase or "-",
            format_mmss(r.igt_s) + ("" if r.igt_source == "speedrunigt_record" else "*"),
            format_mmss(r.rta_s),
            r.pauses,
            format_mmss(r.paused_s),
            format_mmss(r.retimed_igt_s),
            r.deaths,
            r.milestones,
            r.resets,
            {True: "yes", False: "FAILED", None: "pending"}[r.verified],
        )
        for r in rows
    ]
    return "\n".join(_table(header, body) + ["", "IGT marked * is the agent's estimate (no SpeedRunIGT record); retimed IGT is shown when the MCSR retime applies."])


# --- other reports ------------------------------------------------------------------------------------------


def render_verify_markdown(v: VerifyReport) -> str:
    verdict = {True: "VERIFIED", False: "REJECTED", None: "UNVERIFIABLE (evidence missing)"}[v.verified]
    rows = [(c.id, c.status.value, "yes" if c.required else "no", c.detail or "") for c in v.checks]
    return "\n".join(
        [
            f"# verify-run: {v.run_id}",
            "",
            f"**{verdict}**" + (f"; seed {v.seed}" if v.seed else "") + (f"; official IGT {format_mmss(v.official_igt_seconds)}" if v.official_igt_seconds is not None else ""),
            "",
            *_table(["check", "status", "required", "detail"], rows),
            "",
        ]
    )


def render_field_test_markdown(res: FieldTestResult) -> str:
    s = res.summary
    be = s.bearing_error
    lines = [
        "# Bastion-finder field test (B2)",
        "",
        f"Seeds scored: {s.seeds} (required {s.config.n_required}; headline = first claim per seed); claims scored: {s.n_claims}; detection radius {s.config.detection_radius_blocks:g} blocks; "
        f"bearing tolerance {s.config.bearing_tolerance_deg:g} degrees; coverage required to {s.config.coverage_radius_blocks:g} blocks; truth from {', '.join(s.oracle_origins) or '-'}.",
        f"Published: {'yes' if s.published else 'no'}" + (f" ({len(s.unscored)} trial(s) without ground truth)" if s.unscored else ""),
        "",
        *_table(["label", "seeds (headline)", "all claims"], [(k, v, s.claim_counts.get(k, 0)) for k, v in s.counts.items()]),
        "",
        f"Precision {_pct(s.precision)} {_ci(s.precision_ci95)}; recall {_pct(s.recall)} {_ci(s.recall_ci95)}; false-positive rate {_pct(s.false_positive_rate)}; kind confusions (pointed at a fortress) {s.kind_confusions}.",
        f"Bearing error (degrees): median {_num(be.get('median'), '{:.1f}')}, mean {_num(be.get('mean'), '{:.1f}')}, p90 {_num(be.get('p90'), '{:.1f}')}, max {_num(be.get('max'), '{:.1f}')}.",
        "",
    ]
    if s.recall_by_type:
        lines += _table(["bastion type", "recall"], [(k, _pct(v)) for k, v in s.recall_by_type.items()]) + [""]
    if s.unscored:
        lines += ["Unscored trials:"] + [f"- {k}: {v}" for k, v in s.unscored.items()] + [""]
    return "\n".join(lines)


def render_ablation_markdown(res: AblationResults) -> str:
    rows = [
        (
            c.cell_id + (" (baseline)" if c.cell_id == res.baseline else ""),
            c.tier or "-",
            c.n,
            f"{_pct(c.completion_rate)} {_ci(c.completion_ci95)}",
            c.pending_verification,
            _num(c.milestones_mean, "{:.1f}"),
            _num(c.deaths_per_attempt),
            format_mmss(c.median_igt_s),
            _num(c.delta_points_vs_baseline, "{:+.1f}"),
            _num(c.p_vs_baseline, "{:.3g}"),
        )
        for c in res.cells
    ]
    counting = "unverified completions counted (no verify-run in this mode)" if res.count_unverified else "only verify-run-certified completions counted"
    lines = [
        f"# Ablation: {res.matrix_id}",
        "",
        f"Regime {res.regime.value}; mode {res.mode.value}; one fixed build {res.source_hash or '-'}; {counting}.",
        "",
        *_table(["cell", "tier", "n", "completion", "pending verify", "milestones", "deaths/attempt", "median IGT", "delta pts", "p (Fisher)"], rows),
        "",
    ]
    if res.ladder_max_drop_points is not None:
        lines.append(f"Perception ladder: completion must hold within {res.ladder_max_drop_points:g} points of the all-state rung.")
        lines += [f"- {k}: {'holds' if v else 'DROPS'}" for k, v in res.ladder_holds.items()]
        if res.ladder_first_failing_rung:
            lines.append(f"First failing rung: {res.ladder_first_failing_rung}")
        lines.append("")
    return "\n".join(lines)


def render_scenarios_markdown(rep: ScenarioReport) -> str:
    yn = {True: "yes", False: "no", None: "-"}
    rows = [
        (s.scenario, s.trials, _pct(s.first_try_rate), f"{_pct(s.rate_after_retries)} {_ci(s.rate_ci95)}", s.max_retries, _pct(s.target), s.min_trials, yn[s.meets_target], yn[s.ci_lower_meets_target], format_mmss(s.median_success_igt_s), s.deaths, s.aborted)
        for s in rep.scores.values()
    ]
    lines = [
        "# Set pieces and scenarios",
        "",
        *_table(["scenario", "trials", "first try", "after retries", "retries", "target", "min trials", "meets", "95% CI lower meets", "median time", "deaths", "aborted"], rows),
        "",
    ]
    if rep.missing:
        lines.append("Missing scenarios: " + ", ".join(rep.missing))
    return "\n".join(lines)


def write_report_bundle(out_dir: Path | str, report: CampaignReport) -> dict[str, Path]:
    """Write ``report.json``, ``REPORT.md``, ``RULESET.md`` and ``rulesets/<run_id>.md`` into ``out_dir``.

    Returned keys: ``json``, ``markdown``, ``ruleset`` and ``ruleset:<run_id>`` per attempt.
    """
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    paths = {"json": d / "report.json", "markdown": d / "REPORT.md", "ruleset": d / "RULESET.md"}
    paths["json"].write_text(json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
    paths["markdown"].write_text(render_campaign_markdown(report), encoding="utf-8")
    paths["ruleset"].write_text(report.ruleset_declaration, encoding="utf-8")
    for run_id, md in sorted(report.attempt_declarations.items()):
        if not run_id or "/" in run_id or run_id in (".", ".."):
            raise ValueError(f"invalid run id for a declaration file: {run_id!r}")
        p = d / "rulesets" / f"{run_id}.md"
        p.parent.mkdir(exist_ok=True)
        p.write_text(md, encoding="utf-8")
        paths[f"ruleset:{run_id}"] = p
    return paths
