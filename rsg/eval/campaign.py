"""No-reset consistency campaigns on frozen builds, and their pass-bar evaluation.

A :class:`CampaignSpec` pins everything a published result depends on: the regime and
tier (never mixed), the number of consecutive fresh unfiltered seeds (at least the pass
bar's minimum from ``benchmarks.yaml``), the frozen build's ``source_tree_hash`` and the
model ids. A :class:`Campaign` is the append-only ledger of its attempts, one
:class:`~rsg.core.records.AttemptRecord` per world, in order. It refuses a record from
another campaign, regime, tier or build, a skipped or repeated index, and a reset in the
no-reset regime. There is no delete: every attempt is published.

:func:`evaluate_pass_bar` applies the tier's bar:

* only the no-reset regime is judged (``resets: none``); seed-selection campaigns get
  :class:`SeedSelectionAccounting` instead (discarded worlds and all wall time);
* ruleset campaigns are judged against the tier's consistency bar; REHEARSAL campaigns
  against the stage-one rehearsal bar (B5, ``rehearsal_stage1_completion_min``) and
  labelled so; OFFLINE_SIM campaigns are NOT_APPLICABLE;
* the window is the first N attempts that played a world. A NOT_CONFIGURED attempt is
  left out only when it provably never played (verify-run returned ``True`` and it has
  no splits, deaths or seed). An unverified one with no sign of play keeps the bar from
  passing; any other NOT_CONFIGURED attempt counts as a failure, so relabelling a bad
  world can never filter seeds;
* a completion counts only if its outcome is COMPLETED, it is under the IGT cap and
  verify-run returned ``True`` (rehearsal: not ``False``; there is no verify-run);
  ``None`` (unverified yet) keeps a ruleset bar INCOMPLETE;
* the window must have unique seeds (rotating seeds) and logged option sets; when the
  manifests are supplied, every window attempt needs one carrying the campaign's
  declaration (B6), else the bar is INVALID;
* FAIL is declared as soon as the bar is out of reach, PASS only once N attempts are in.
  The realtime median band is a target: a miss is reported in ``reasons`` and
  ``median_target_met`` but does not turn PASS into FAIL.
"""

import json
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest, canonical_hash
from rsg.core.registry import ALLOWED_BODIES, BODY_FACTORIES
from rsg.core.ruleset import ProcessRole, ResetRegime, Ruleset, RunMode, TimingTier

from . import benchmarks as bm
from .errors import CampaignIntegrityError, RegimeMixError
from .stats import median, min_successes_for_rate, rate, wilson_interval

CAMPAIGN_MODES = (RunMode.RULESET_PAUSE, RunMode.RULESET_REALTIME, RunMode.REHEARSAL, RunMode.OFFLINE_SIM)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CampaignSpec(BaseModel):
    """Everything a campaign result depends on. Frozen; hashed into the report."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    campaign_id: str = Field(min_length=1)
    regime: ResetRegime
    tier: TimingTier
    mode: RunMode = RunMode.RULESET_PAUSE
    body_kind: str = "pixel"
    n_seeds: int = Field(gt=0)
    source_tree_hash: str
    config_hash: str | None = None
    model_ids: dict[str, str] = Field(default_factory=dict)
    igt_cap_minutes: float | None = None  # defaults to the tier's pass-bar cap
    smoke: bool = False  # a smoke campaign may be smaller than the bar's N but can never pass it
    created_utc: str = Field(default_factory=_utc_now)
    notes: str = ""

    @field_validator("source_tree_hash")
    @classmethod
    def _hash(cls, v: str) -> str:
        if len(v) != 64 or any(ch not in "0123456789abcdef" for ch in v):
            raise ValueError("source_tree_hash must be a lowercase SHA-256 hex digest (rsg.core.records.source_tree_hash)")
        return v

    @model_validator(mode="after")
    def _check(self) -> "CampaignSpec":
        if self.mode not in CAMPAIGN_MODES:
            raise ValueError(f"campaigns run in {[m.value for m in CAMPAIGN_MODES]}, not {self.mode.value}")
        if self.mode is RunMode.RULESET_PAUSE and self.tier is not TimingTier.PAUSE:
            raise ValueError("RULESET_PAUSE campaigns are pause-tier")
        if self.mode is RunMode.RULESET_REALTIME and self.tier is not TimingTier.REALTIME:
            raise ValueError("RULESET_REALTIME campaigns are realtime-tier")
        if self.regime is ResetRegime.PIXEL_SEED_SELECTION and not (self.mode.is_ruleset or self.mode is RunMode.REHEARSAL):
            raise ValueError("seed selection exists only for ruleset or rehearsal runs")
        if self.body_kind not in BODY_FACTORIES:
            raise ValueError(f"unknown body kind {self.body_kind!r}")
        if self.body_kind not in ALLOWED_BODIES[self.mode]:
            raise ValueError(f"body {self.body_kind!r} is not allowed in mode {self.mode.value}")
        n_min = bm.load().pass_bar(self.tier).consecutive_fresh_unfiltered_seeds_min
        if not self.smoke and self.n_seeds < n_min:
            raise ValueError(f"a campaign needs at least {n_min} consecutive fresh seeds (got {self.n_seeds}); use smoke=True for a dry run")
        return self

    @property
    def cap_minutes(self) -> float:
        return self.igt_cap_minutes if self.igt_cap_minutes is not None else bm.load().pass_bar(self.tier).igt_cap_minutes

    def spec_hash(self) -> str:
        return canonical_hash(self.model_dump(mode="json"))


class Campaign:
    """Append-only ledger of a campaign's attempts (optionally persisted as JSONL)."""

    LEDGER = "attempts.jsonl"
    SPEC = "campaign.json"

    def __init__(self, spec: CampaignSpec, root: Path | str | None = None) -> None:
        self.spec = spec
        self.root = Path(root) if root is not None else None
        self._attempts: list[AttemptRecord] = []
        if self.root is not None:
            self.root.mkdir(parents=True, exist_ok=True)
            spec_path = self.root / self.SPEC
            if spec_path.exists():
                stored = CampaignSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
                if stored.spec_hash() != spec.spec_hash():
                    raise CampaignIntegrityError(f"{spec_path} holds a different campaign spec")
            else:
                spec_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
            ledger = self.root / self.LEDGER
            if ledger.exists():
                for i, line in enumerate(ledger.read_text(encoding="utf-8").splitlines(), start=1):
                    if line.strip():
                        try:
                            rec = AttemptRecord.model_validate_json(line)
                        except Exception as exc:
                            raise CampaignIntegrityError(f"{ledger}:{i}: unreadable attempt record ({exc})") from exc
                        self._admit(rec)

    @classmethod
    def open(cls, root: Path | str) -> "Campaign":
        spec_path = Path(root) / cls.SPEC
        if not spec_path.is_file():
            raise CampaignIntegrityError(f"no campaign spec at {spec_path}")
        return cls(CampaignSpec.model_validate_json(spec_path.read_text(encoding="utf-8")), root)

    @property
    def attempts(self) -> tuple[AttemptRecord, ...]:
        return tuple(self._attempts)

    def __len__(self) -> int:
        return len(self._attempts)

    def _admit(self, rec: AttemptRecord) -> None:
        s = self.spec
        if rec.campaign_id != s.campaign_id:
            raise CampaignIntegrityError(f"attempt {rec.run_id} belongs to campaign {rec.campaign_id!r}, not {s.campaign_id!r}")
        if rec.regime != s.regime.value:
            raise RegimeMixError(f"attempt {rec.run_id} is {rec.regime!r}; campaign {s.campaign_id} is {s.regime.value!r}")
        if rec.timing_tier != s.tier.value:
            raise RegimeMixError(f"attempt {rec.run_id} is tier {rec.timing_tier!r}; campaign is {s.tier.value!r}")
        if rec.source_hash != s.source_tree_hash:
            raise CampaignIntegrityError(f"attempt {rec.run_id} ran a different build (source hash mismatch): campaigns run one frozen build")
        expected = len(self._attempts)
        if rec.attempt_index != expected:
            raise CampaignIntegrityError(f"attempt {rec.run_id} has index {rec.attempt_index}; the next index is {expected} (every attempt is published, in order)")
        if any(a.run_id == rec.run_id for a in self._attempts):
            raise CampaignIntegrityError(f"run id {rec.run_id} already recorded")
        if s.regime is ResetRegime.NO_RESET and (rec.resets or rec.discarded_worlds):
            raise CampaignIntegrityError(f"attempt {rec.run_id} reset a world in the no-reset regime")
        self._attempts.append(rec)

    def record(self, rec: AttemptRecord) -> AttemptRecord:
        """Admit and (if persisted) append one attempt. Raises on any integrity violation."""
        self._admit(rec)
        if self.root is not None:
            with (self.root / self.LEDGER).open("a", encoding="utf-8") as fh:
                fh.write(rec.model_dump_json() + "\n")
        return rec

    def next_index(self) -> int:
        return len(self._attempts)

    def seeds_seen(self) -> frozenset[str]:
        return frozenset(a.seed for a in self._attempts if a.seed is not None)

    def evaluate(self, pass_bar: bm.PassBar | None = None, *, manifests: Mapping[str, RunManifest] | None = None) -> "PassBarResult":
        return evaluate_pass_bar(self.spec, self._attempts, pass_bar, manifests=manifests)

    def accounting(self) -> "SeedSelectionAccounting":
        return seed_selection_accounting(self._attempts, regime=self.spec.regime)


# --- declaration (B6) --------------------------------------------------------------------------------------


def campaign_ruleset(spec: CampaignSpec) -> Ruleset:
    """The declared AGENT ruleset of a campaign (run id = ``campaign:<id>``; attempts differ only in run id)."""
    if spec.mode.is_ruleset:
        return Ruleset.ruleset_run(spec.tier, run_id=f"campaign:{spec.campaign_id}", reset_regime=spec.regime, igt_cap_minutes=spec.cap_minutes)
    return Ruleset(
        mode=spec.mode,
        role=ProcessRole.AGENT,
        timing_tier=spec.tier,
        reset_regime=spec.regime if spec.mode is RunMode.REHEARSAL else ResetRegime.NO_RESET,
        igt_cap_minutes=spec.cap_minutes,
        run_id=f"campaign:{spec.campaign_id}",
    )


def manifest_declaration_problems(spec: CampaignSpec, manifest: RunManifest, *, run_id: str | None = None) -> tuple[bool, bool, list[str]]:
    """(hash_ok, matches_campaign, problems) for one attempt's manifest against the campaign declaration."""
    declared = campaign_ruleset(spec).model_dump(mode="json")
    declared.pop("run_id", None)
    problems: list[str] = []
    try:
        rs = Ruleset.model_validate(manifest.ruleset)
        hash_ok = rs.ruleset_hash() == manifest.ruleset_hash
        body = rs.model_dump(mode="json")
        body.pop("run_id", None)
        same = body == declared
        if not same:
            diff = sorted(k for k in declared if declared.get(k) != body.get(k))
            problems.append(f"differs from the campaign declaration in {diff}")
        if run_id is not None and (rs.run_id != run_id or manifest.run_id != run_id):
            problems.append(f"manifest names run {manifest.run_id!r} (ruleset {rs.run_id!r}), not {run_id!r}")
    except Exception as exc:
        hash_ok = same = False
        problems.append(f"ruleset does not validate: {exc}")
    if not hash_ok:
        problems.append("ruleset_hash mismatch")
    if manifest.source_hash != spec.source_tree_hash:
        problems.append("source hash differs from the campaign's frozen build")
    if manifest.body_kind != spec.body_kind:
        problems.append(f"body {manifest.body_kind!r}, campaign declares {spec.body_kind!r}")
    return hash_ok, same, problems


# --- pass bar ---------------------------------------------------------------------------------------------


class BarKind(StrEnum):
    RULESET_CONSISTENCY = "ruleset_consistency"  # pass_bars[tier] (the headline bar)
    REHEARSAL_STAGE1 = "rehearsal_stage1_b5"  # rehearsal_stage1_completion_min (B5), never the headline bar
    NONE = "none"


class PassBarStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    INCOMPLETE = "incomplete"
    INVALID = "invalid"
    NOT_APPLICABLE = "not_applicable"


class PassBarResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    campaign_id: str
    tier: TimingTier
    regime: ResetRegime
    status: PassBarStatus
    bar_kind: BarKind = BarKind.RULESET_CONSISTENCY
    reasons: tuple[str, ...] = ()
    completion_rate_min: float
    n_required: int
    igt_cap_minutes: float
    attempts_recorded: int
    window_attempts: int
    excluded_not_configured: int
    not_configured_counted: int = 0  # NOT_CONFIGURED attempts in the window, counted as failures
    not_configured_pending: int = 0  # unverified NOT_CONFIGURED attempts that block a PASS
    completions: int
    completed_over_cap: int
    pending_verification: int
    failed_verification: int
    completion_rate: float | None
    completion_ci95: tuple[float, float] | None
    completions_needed: int
    median_igt_completed_s: float | None
    median_target_minutes: tuple[float, float] | None = None
    median_target_met: bool | None = None
    outcomes: dict[str, int] = Field(default_factory=dict)


def _over_cap(a: AttemptRecord, cap_minutes: float) -> bool:
    return a.timing.over_cap or a.timing.igt_seconds > cap_minutes * 60.0


def _is_completion(a: AttemptRecord, cap_minutes: float, *, count_unverified: bool = False) -> bool:
    ok = a.verified is True or (count_unverified and a.verified is None)
    return a.outcome is AttemptOutcome.COMPLETED and not _over_cap(a, cap_minutes) and ok


def _played_evidence(a: AttemptRecord) -> bool:
    return bool(a.splits or a.deaths or a.seed is not None or a.terminal_phase)


def not_configured_status(a: AttemptRecord) -> str | None:
    """For a NOT_CONFIGURED attempt: ``excluded`` (provably never played), ``pending`` or ``counted``."""
    if a.outcome is not AttemptOutcome.NOT_CONFIGURED:
        return None
    if a.verified is False or _played_evidence(a):
        return "counted"
    return "excluded" if a.verified is True else "pending"


def rehearsal_pass_bar(tier: TimingTier) -> bm.PassBar:
    """The B5 stage-one rehearsal bar: the tier's N and cap with ``rehearsal_stage1_completion_min``."""
    data = bm.load()
    return data.pass_bar(tier).model_copy(update={"completion_rate_min": data.rehearsal_stage1_completion_min, "median_target_minutes": None, "authority": "benchmarks.yaml rehearsal_stage1_completion_min (B5)"})


def evaluate_pass_bar(
    spec: CampaignSpec,
    attempts: Sequence[AttemptRecord],
    pass_bar: bm.PassBar | None = None,
    *,
    manifests: Mapping[str, RunManifest] | None = None,
) -> PassBarResult:
    """Apply the declared pass bar to a campaign's attempts (see module docstring)."""
    rehearsal = spec.mode is RunMode.REHEARSAL
    bar_kind = BarKind.REHEARSAL_STAGE1 if rehearsal else (BarKind.RULESET_CONSISTENCY if spec.mode.is_ruleset else BarKind.NONE)
    bar = pass_bar or (rehearsal_pass_bar(spec.tier) if rehearsal else bm.load().pass_bar(spec.tier))
    regimes = {a.regime for a in attempts} | {spec.regime.value}
    if len(regimes) > 1:
        raise RegimeMixError(f"pass-bar evaluation over mixed regimes {sorted(regimes)}")
    tiers = {a.timing_tier for a in attempts} | {spec.tier.value}
    if len(tiers) > 1:
        raise RegimeMixError(f"pass-bar evaluation over mixed tiers {sorted(tiers)}")
    n_req = max(spec.n_seeds, bar.consecutive_fresh_unfiltered_seeds_min)
    cap = spec.cap_minutes
    reasons: list[str] = []
    excluded = 0
    nc_pending: list[AttemptRecord] = []
    window: list[AttemptRecord] = []
    for a in attempts:
        if len(window) >= n_req:
            break
        nc = not_configured_status(a)
        if nc == "excluded":
            excluded += 1
        elif nc == "pending":
            nc_pending.append(a)  # may still turn out to have played: the bar cannot pass yet
        else:
            window.append(a)
    nc_counted = sum(1 for a in window if a.outcome is AttemptOutcome.NOT_CONFIGURED)
    outcomes: dict[str, int] = {}
    for a in window:
        outcomes[a.outcome.value] = outcomes.get(a.outcome.value, 0) + 1
    completions = sum(1 for a in window if _is_completion(a, cap, count_unverified=rehearsal))
    over_cap = sum(1 for a in window if a.outcome is AttemptOutcome.COMPLETED and _over_cap(a, cap))
    unverified_done = sum(1 for a in window if a.outcome is AttemptOutcome.COMPLETED and not _over_cap(a, cap) and a.verified is None)
    pending = 0 if rehearsal else unverified_done
    failed_ver = sum(1 for a in window if a.verified is False)
    needed = min_successes_for_rate(bar.completion_rate_min, n_req)
    med = median(a.timing.igt_seconds for a in window if _is_completion(a, cap, count_unverified=rehearsal))
    target = bar.median_target_minutes
    target_met = None if (target is None or med is None) else (target[0] * 60 <= med <= target[1] * 60)
    ci = wilson_interval(completions, len(window)) if window else None
    base = dict(
        campaign_id=spec.campaign_id,
        tier=spec.tier,
        regime=spec.regime,
        bar_kind=bar_kind,
        completion_rate_min=bar.completion_rate_min,
        n_required=n_req,
        igt_cap_minutes=cap,
        attempts_recorded=len(attempts),
        window_attempts=len(window),
        excluded_not_configured=excluded,
        not_configured_counted=nc_counted,
        not_configured_pending=len(nc_pending),
        completions=completions,
        completed_over_cap=over_cap,
        pending_verification=pending,
        failed_verification=failed_ver,
        completion_rate=rate(completions, len(window)),
        completion_ci95=ci,
        completions_needed=needed,
        median_igt_completed_s=med,
        median_target_minutes=target,
        median_target_met=target_met,
        outcomes=outcomes,
    )
    if rehearsal:
        reasons.append("REHEARSAL campaign: judged against the stage-one rehearsal bar (B5), not the ruleset consistency bar")
        if unverified_done:
            reasons.append(f"{unverified_done} completion(s) counted without verify-run (rehearsal runs have none)")
    if excluded:
        reasons.append(f"{excluded} NOT_CONFIGURED attempt(s) excluded (verified as never played)")
    if nc_counted:
        reasons.append(f"{nc_counted} NOT_CONFIGURED attempt(s) played or failed verification: counted as failures")
    if not bar.resets_allowed and spec.regime is not ResetRegime.NO_RESET:
        return PassBarResult(status=PassBarStatus.NOT_APPLICABLE, reasons=(*reasons, "the consistency bar is defined for the no-reset regime only"), **base)
    if not spec.mode.is_ruleset and not rehearsal:
        return PassBarResult(status=PassBarStatus.NOT_APPLICABLE, reasons=(*reasons, f"mode {spec.mode.value} has no pass bar"), **base)
    if spec.smoke:
        return PassBarResult(status=PassBarStatus.INVALID, reasons=(*reasons, "smoke campaign: cannot pass the bar"), **base)
    if bar.igt_cap_minutes < cap:
        return PassBarResult(status=PassBarStatus.INVALID, reasons=(*reasons, f"declared cap {cap} min exceeds the bar's {bar.igt_cap_minutes} min"), **base)
    invalid: list[str] = []
    seeds = [a.seed for a in window if a.seed is not None]
    if len(seeds) != len(set(seeds)):
        invalid.append("repeated seed inside the window (seeds must rotate)")
    if any(a.resets or a.discarded_worlds for a in window):
        invalid.append("a world was reset inside the window")
    missing_log = [a.run_id for a in window if a.option_set_log is None and a.outcome is not AttemptOutcome.NOT_CONFIGURED]
    if missing_log:
        invalid.append(f"{len(missing_log)} attempt(s) without a logged option set")
    if manifests is not None:
        no_manifest = [a.run_id for a in window if a.run_id not in manifests]
        if no_manifest:
            invalid.append(f"B6: {len(no_manifest)} attempt(s) without a run manifest: {no_manifest[:3]}")
        bad_decl = [a.run_id for a in window if a.run_id in manifests and manifest_declaration_problems(spec, manifests[a.run_id], run_id=a.run_id)[2]]
        if bad_decl:
            invalid.append(f"B6: {len(bad_decl)} manifest(s) do not carry the campaign declaration: {bad_decl[:3]}")
    if invalid:
        return PassBarResult(status=PassBarStatus.INVALID, reasons=(*reasons, *invalid), **base)
    if failed_ver:
        reasons.append(f"{failed_ver} attempt(s) failed verify-run and count as failures")
    if over_cap:
        reasons.append(f"{over_cap} completion(s) over the {cap:g}-minute cap count as failures")
    remaining = n_req - len(window)
    if completions + pending + remaining < needed:
        reasons.append(f"at most {completions + pending + remaining} of {n_req} completions reachable; {needed} needed")
        return PassBarResult(status=PassBarStatus.FAIL, reasons=tuple(reasons), **base)
    if remaining > 0:
        reasons.append(f"{remaining} of {n_req} attempts still to play")
        return PassBarResult(status=PassBarStatus.INCOMPLETE, reasons=tuple(reasons), **base)
    if pending:
        reasons.append(f"{pending} completion(s) awaiting verify-run")
        return PassBarResult(status=PassBarStatus.INCOMPLETE, reasons=tuple(reasons), **base)
    if nc_pending:
        reasons.append(f"{len(nc_pending)} NOT_CONFIGURED attempt(s) inside the window await verify-run (never-played not shown)")
        return PassBarResult(status=PassBarStatus.INCOMPLETE, reasons=tuple(reasons), **base)
    if seeds and len(seeds) < len(window):
        reasons.append(f"{len(window) - len(seeds)} attempt(s) without an evaluator-filled seed")
        return PassBarResult(status=PassBarStatus.INCOMPLETE, reasons=tuple(reasons), **base)
    if not seeds:
        return PassBarResult(status=PassBarStatus.INCOMPLETE, reasons=(*reasons, "no evaluator-filled seeds: rotation unverifiable"), **base)
    status = PassBarStatus.PASS if completions >= needed else PassBarStatus.FAIL
    if target_met is False:
        reasons.append(f"median IGT {med / 60.0:.1f} min outside the {target[0]:g}-{target[1]:g} min target band (a target, not part of the bar)")  # type: ignore[index,operator]
    return PassBarResult(status=status, reasons=tuple(reasons), **base)


# --- seed-selection accounting -------------------------------------------------------------------------------


class SeedSelectionAccounting(BaseModel):
    """Every discarded world and all wall time, reported the way human attempt statistics are."""

    model_config = ConfigDict(frozen=True)

    regime: ResetRegime
    attempts: int
    completions: int  # COMPLETED, under the cap and verified True
    pending_verification: int  # completions verify-run has not certified yet (not counted above)
    discarded_worlds: int
    worlds_generated: int
    wall_clock_total_s: float | None
    wall_clock_missing: int
    wall_hours_per_completion: float | None
    worlds_per_completion: float | None
    completions_under_minutes: dict[str, int]


def seed_selection_accounting(attempts: Iterable[AttemptRecord], *, regime: ResetRegime) -> SeedSelectionAccounting:
    atts = list(attempts)
    if any(a.regime != regime.value for a in atts):
        raise RegimeMixError("seed-selection accounting over mixed regimes")
    played = [a for a in atts if not_configured_status(a) != "excluded"]
    done = [a for a in played if a.outcome is AttemptOutcome.COMPLETED and not a.timing.over_cap]
    completions = [a for a in done if a.verified is True]
    pending = sum(1 for a in done if a.verified is None)
    discarded = sum(max(a.resets, len(a.discarded_worlds)) for a in played)
    walls = [a.wall_clock_total_s for a in played if a.wall_clock_total_s is not None]
    missing = len(played) - len(walls)
    total_wall = sum(walls) if not missing else None
    targets = bm.load().fast_mode.targets_minutes
    under = {f"{t:g}": sum(1 for a in completions if a.timing.igt_seconds < t * 60.0) for t in targets}
    return SeedSelectionAccounting(
        regime=regime,
        attempts=len(played),
        completions=len(completions),
        pending_verification=pending,
        discarded_worlds=discarded,
        worlds_generated=discarded + len(played),
        wall_clock_total_s=total_wall,
        wall_clock_missing=missing,
        wall_hours_per_completion=(total_wall / 3600.0 / len(completions)) if (total_wall is not None and completions) else None,
        worlds_per_completion=((discarded + len(played)) / len(completions)) if completions else None,
        completions_under_minutes=under,
    )


def load_attempts_jsonl(path: Path | str) -> list[AttemptRecord]:
    """Read attempt records (one JSON object per line)."""
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(AttemptRecord.model_validate(json.loads(line)))
    return out
