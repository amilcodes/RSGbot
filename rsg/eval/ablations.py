"""Ablation matrices: arbiter, knowledge, pause and the perception ladder.

The axes and their levels come from ``benchmarks.yaml`` (``ablations``). A matrix is a
cartesian product of chosen axes on one fixed agent (one frozen build). Each cell maps to
run overrides (:class:`CellOverrides`) the runner applies: Settings keys where a setting
exists (``models.arbiter``, ``run.timing_tier``), plus run-level fields the runner
interprets (knowledge mode, body kind, pixel channels of the hybrid ladder).

:func:`evaluate_matrix` scores each cell on milestones reached, deaths and time (B4's
pass criterion: publish these per cell), compares every cell with a baseline cell (Fisher
exact test on completions), and for the perception ladder checks that completion holds
within ``hybrid_ladder_max_drop_points`` of the all-state rung. Regimes are never mixed:
one matrix holds one reset regime and one build.

Completions follow the campaign's fail-closed rule in ruleset-mode matrices: only
attempts verify-run certified (``verified is True``) count, and unverified ones are
reported per cell as ``pending_verification``. REHEARSAL / OFFLINE_SIM matrices have no
verify-run, so their unverified completions count (``count_unverified``, printed in the
report); an attempt verify-run rejected never counts.
"""

import itertools
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.observation import ObsChannel
from rsg.core.records import AttemptOutcome, AttemptRecord
from rsg.core.ruleset import ResetRegime, RunMode, TimingTier

from . import benchmarks as bm
from .errors import CampaignIntegrityError, RegimeMixError
from .stats import fisher_exact_two_sided, mean, median, rate, wilson_interval

AXIS_ARBITER = "arbiter"
AXIS_KNOWLEDGE = "knowledge"
AXIS_PAUSE = "pause"
AXIS_PERCEPTION = "perception_ladder"

ARBITER_SETTING: dict[str, str | None] = {
    "coded": "coded",
    "jev_hosted_or_openjev": None,  # resolved per run: "jev" (TypeSafe) or "openjev" (self-hosted)
    "random": "random",
}

PAUSE_TIER: dict[str, TimingTier] = {"pause": TimingTier.PAUSE, "no_pause": TimingTier.REALTIME}

_OVERLAY = (ObsChannel.F3, ObsChannel.PIE_CHART)
_HUD_GUI = (ObsChannel.HUD, ObsChannel.SCREEN, ObsChannel.SUBTITLES, ObsChannel.CHAT, ObsChannel.BOSSBAR, ObsChannel.DEATH)
_DETECTOR = (ObsChannel.DETECTIONS, ObsChannel.HAZARDS, ObsChannel.EYE_TRACK)

LADDER_CHANNELS: dict[str, tuple[tuple[ObsChannel, ...], str | None]] = {
    "state_all": ((), None),
    "overlay_f3": (_OVERLAY, None),
    "overlay_plus_hud_gui": (_OVERLAY + _HUD_GUI, None),
    "detector_entities": (_OVERLAY + _HUD_GUI + _DETECTOR, "entities"),
    "detector_blocks": (_OVERLAY + _HUD_GUI + _DETECTOR, "entities_and_blocks"),
    "pixel_all": (tuple(c for c in ObsChannel if c is not ObsChannel.AUDIO), "entities_and_blocks"),
}
"""Perception-ladder rung -> (channels taken from pixel perception of the mirror client,
detector scope). Every other channel stays STATE_LOS (stage two of the build plan)."""


class AblationCell(BaseModel):
    model_config = ConfigDict(frozen=True)

    levels: tuple[tuple[str, str], ...]  # sorted (axis, level)

    @property
    def cell_id(self) -> str:
        return "|".join(f"{a}={lv}" for a, lv in self.levels)

    def level(self, axis: str) -> str | None:
        return dict(self.levels).get(axis)

    @classmethod
    def of(cls, **levels: str) -> "AblationCell":
        return cls(levels=tuple(sorted(levels.items())))


class CellOverrides(BaseModel):
    """What the runner changes for one cell."""

    model_config = ConfigDict(frozen=True)

    settings: dict[str, Any] = Field(default_factory=dict)  # dotted Settings keys
    timing_tier: TimingTier | None = None
    knowledge_mode: str | None = None  # none | phase_cards | large_static_kb (runner/strategist interpret)
    body_kind: str | None = None
    pixel_channels: tuple[str, ...] | None = None
    detector_scope: str | None = None
    notes: tuple[str, ...] = ()


def cell_overrides(cell: AblationCell, *, jev_variant: str = "jev") -> CellOverrides:
    if jev_variant not in ("jev", "openjev"):
        raise ValueError("jev_variant is 'jev' (TypeSafe hosted) or 'openjev' (self-hosted)")
    settings: dict[str, Any] = {}
    notes: list[str] = []
    tier = kmode = body = scope = None
    channels: tuple[str, ...] | None = None
    arb = cell.level(AXIS_ARBITER)
    if arb is not None:
        value = ARBITER_SETTING[arb] or jev_variant
        settings["models.arbiter"] = value
        if ARBITER_SETTING[arb] is None:
            notes.append(f"decision-model arbiter resolved to {value!r}")
    pause = cell.level(AXIS_PAUSE)
    if pause is not None:
        tier = PAUSE_TIER[pause]
        settings["run.timing_tier"] = tier.value
    kn = cell.level(AXIS_KNOWLEDGE)
    if kn is not None:
        kmode = kn
        notes.append("knowledge mode has no Settings field yet; the runner passes it to the strategist (see docs/modules/eval.md)")
    rung = cell.level(AXIS_PERCEPTION)
    if rung is not None:
        chans, scope = LADDER_CHANNELS[rung]
        channels = tuple(c.value for c in chans)
        body = "state" if not chans else "hybrid"
    return CellOverrides(
        settings=settings,
        timing_tier=tier,
        knowledge_mode=kmode,
        body_kind=body,
        pixel_channels=channels,
        detector_scope=scope,
        notes=tuple(notes),
    )


class AblationMatrix(BaseModel):
    model_config = ConfigDict(frozen=True)

    matrix_id: str
    axes: tuple[tuple[str, tuple[str, ...]], ...]
    regime: ResetRegime = ResetRegime.NO_RESET
    mode: RunMode = RunMode.REHEARSAL
    baseline: AblationCell | None = None
    count_unverified: bool | None = None  # None: True for REHEARSAL / OFFLINE_SIM, False for ruleset modes

    @property
    def counts_unverified(self) -> bool:
        return (not self.mode.is_ruleset) if self.count_unverified is None else self.count_unverified

    @model_validator(mode="after")
    def _check(self) -> "AblationMatrix":
        catalog = bm.load().ablations
        names = [a for a, _ in self.axes]
        if len(names) != len(set(names)):
            raise ValueError("duplicate ablation axis")
        for axis, levels in self.axes:
            if axis not in catalog:
                raise ValueError(f"unknown ablation axis {axis!r} (benchmarks.yaml: {sorted(catalog)})")
            bad = set(levels) - set(catalog[axis])
            if bad or not levels:
                raise ValueError(f"axis {axis!r} levels {sorted(bad) or '[]'} not in {catalog[axis]}")
        if AXIS_PERCEPTION in names and self.mode is not RunMode.REHEARSAL:
            raise ValueError("the perception ladder runs in REHEARSAL (state and hybrid bodies)")
        if self.baseline is not None and self.baseline.cell_id not in {c.cell_id for c in self.cells()}:
            raise ValueError("baseline is not a cell of this matrix")
        return self

    def cells(self) -> list[AblationCell]:
        names = [a for a, _ in self.axes]
        return [AblationCell.of(**dict(zip(names, combo))) for combo in itertools.product(*(lv for _, lv in self.axes))]

    def baseline_cell(self) -> AblationCell:
        return self.baseline or self.cells()[0]

    def run_mode(self, cell: AblationCell) -> RunMode:
        """The mode a cell runs in. A ruleset matrix's no-pause cells are RULESET_REALTIME runs."""
        pause = cell.level(AXIS_PAUSE)
        if self.mode.is_ruleset and pause is not None:
            return RunMode.RULESET_PAUSE if PAUSE_TIER[pause] is TimingTier.PAUSE else RunMode.RULESET_REALTIME
        return self.mode

    # -- the catalogued matrices -----------------------------------------------------------------------
    @classmethod
    def _from_catalog(cls, matrix_id: str, axes: Sequence[str], baseline: Mapping[str, str], **kw: Any) -> "AblationMatrix":
        catalog = bm.load().ablations
        return cls(matrix_id=matrix_id, axes=tuple((a, tuple(catalog[a])) for a in axes), baseline=AblationCell.of(**baseline), **kw)

    @classmethod
    def arbiter(cls, **kw: Any) -> "AblationMatrix":
        """Decision model vs coded scheduler vs random choice (cheapest in stage-one rehearsal)."""
        return cls._from_catalog("arbiter", [AXIS_ARBITER], {AXIS_ARBITER: "coded"}, **kw)

    @classmethod
    def knowledge_x_pause(cls, **kw: Any) -> "AblationMatrix":
        """B4: {no guide, phase cards, large static KB} x {pause, no pause} on one fixed agent."""
        kw.setdefault("mode", RunMode.RULESET_PAUSE)
        return cls._from_catalog("B4_knowledge_x_pause", [AXIS_KNOWLEDGE, AXIS_PAUSE], {AXIS_KNOWLEDGE: "phase_cards", AXIS_PAUSE: "pause"}, **kw)

    @classmethod
    def pause(cls, **kw: Any) -> "AblationMatrix":
        return cls._from_catalog("pause", [AXIS_PAUSE], {AXIS_PAUSE: "pause"}, **kw)

    @classmethod
    def perception_ladder(cls, **kw: Any) -> "AblationMatrix":
        return cls._from_catalog("perception_ladder", [AXIS_PERCEPTION], {AXIS_PERCEPTION: "state_all"}, **kw)


class CellResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    cell_id: str
    tier: str | None
    n: int
    completions: int
    pending_verification: int = 0  # COMPLETED under the cap but not (yet) certified; not counted when unverified ones do not count
    completion_rate: float | None
    completion_ci95: tuple[float, float] | None
    milestones_mean: float | None
    milestone_reach: dict[str, float]
    deaths_per_attempt: float | None
    median_igt_s: float | None
    median_igt_completed_s: float | None
    terminal_phases: dict[str, int]
    p_vs_baseline: float | None = None
    delta_points_vs_baseline: float | None = None


class AblationResults(BaseModel):
    model_config = ConfigDict(frozen=True)

    matrix_id: str
    regime: ResetRegime
    mode: RunMode = RunMode.REHEARSAL
    count_unverified: bool = True
    source_hash: str | None
    baseline: str
    cells: tuple[CellResult, ...]
    ladder_max_drop_points: float | None = None
    ladder_holds: dict[str, bool] = Field(default_factory=dict)
    ladder_first_failing_rung: str | None = None


def _completed(a: AttemptRecord, count_unverified: bool = False) -> bool:
    ok = a.verified is True or (count_unverified and a.verified is None)
    return a.outcome is AttemptOutcome.COMPLETED and not a.timing.over_cap and ok


def summarize_cell(cell: AblationCell, attempts: Sequence[AttemptRecord], *, count_unverified: bool = False) -> CellResult:
    played = [a for a in attempts if a.outcome is not AttemptOutcome.NOT_CONFIGURED]
    n = len(played)
    comps = sum(1 for a in played if _completed(a, count_unverified))
    pending = 0 if count_unverified else sum(1 for a in played if a.outcome is AttemptOutcome.COMPLETED and not a.timing.over_cap and a.verified is None)
    reach: dict[str, int] = {}
    for a in played:
        for m in {s.milestone_id for s in a.splits}:
            reach[m] = reach.get(m, 0) + 1
    term: dict[str, int] = {}
    for a in played:
        k = a.terminal_phase or "none"
        term[k] = term.get(k, 0) + 1
    tiers = {a.timing_tier for a in played}
    return CellResult(
        cell_id=cell.cell_id,
        tier=tiers.pop() if len(tiers) == 1 else None,
        n=n,
        completions=comps,
        pending_verification=pending,
        completion_rate=rate(comps, n),
        completion_ci95=wilson_interval(comps, n) if n else None,
        milestones_mean=mean(len({s.milestone_id for s in a.splits}) for a in played),
        milestone_reach={m: c / n for m, c in sorted(reach.items())} if n else {},
        deaths_per_attempt=mean(len(a.deaths) for a in played),
        median_igt_s=median(a.timing.igt_seconds for a in played),
        median_igt_completed_s=median(a.timing.igt_seconds for a in played if _completed(a, count_unverified)),
        terminal_phases=term,
    )


def evaluate_matrix(matrix: AblationMatrix, attempts_by_cell: Mapping[str, Sequence[AttemptRecord]]) -> AblationResults:
    cells = {c.cell_id: c for c in matrix.cells()}
    unknown = set(attempts_by_cell) - set(cells)
    if unknown:
        raise CampaignIntegrityError(f"attempts for cells not in the matrix: {sorted(unknown)}")
    every = [a for v in attempts_by_cell.values() for a in v]
    regimes = {a.regime for a in every}
    if regimes - {matrix.regime.value}:
        raise RegimeMixError(f"matrix {matrix.matrix_id} is {matrix.regime.value}; attempts carry {sorted(regimes)}")
    hashes = {a.source_hash for a in every}
    if len(hashes) > 1:
        raise CampaignIntegrityError("an ablation compares one fixed agent: attempts come from several builds")
    for cid, atts in attempts_by_cell.items():
        want = cells[cid].level(AXIS_PAUSE)
        if want is not None:
            bad = [a.run_id for a in atts if a.timing_tier != PAUSE_TIER[want].value]
            if bad:
                raise RegimeMixError(f"cell {cid} expects tier {PAUSE_TIER[want].value}; {bad[:3]} differ")
    base = matrix.baseline_cell()
    cu = matrix.counts_unverified
    results = {cid: summarize_cell(c, attempts_by_cell.get(cid, ()), count_unverified=cu) for cid, c in cells.items()}
    b = results[base.cell_id]
    out: list[CellResult] = []
    for cid, r in results.items():
        if cid != base.cell_id and r.n and b.n:
            p = fisher_exact_two_sided(r.completions, r.n - r.completions, b.completions, b.n - b.completions)
            delta = None if (r.completion_rate is None or b.completion_rate is None) else 100.0 * (r.completion_rate - b.completion_rate)
            r = r.model_copy(update={"p_vs_baseline": p, "delta_points_vs_baseline": delta})
        out.append(r)
    ladder_holds: dict[str, bool] = {}
    first_fail = None
    max_drop = None
    if any(a == AXIS_PERCEPTION for a, _ in matrix.axes) and len(matrix.axes) == 1:
        max_drop = bm.load().hybrid_ladder_max_drop_points
        for rung in dict(matrix.axes)[AXIS_PERCEPTION]:
            r = results[AblationCell.of(**{AXIS_PERCEPTION: rung}).cell_id]
            if r.completion_rate is None or b.completion_rate is None:
                continue
            holds = 100.0 * (b.completion_rate - r.completion_rate) <= max_drop + 1e-9  # float-safe at the boundary
            ladder_holds[rung] = holds
            if not holds and first_fail is None:
                first_fail = rung
    return AblationResults(
        matrix_id=matrix.matrix_id,
        regime=matrix.regime,
        mode=matrix.mode,
        count_unverified=cu,
        source_hash=hashes.pop() if hashes else None,
        baseline=base.cell_id,
        cells=tuple(out),
        ladder_max_drop_points=max_drop,
        ladder_holds=ladder_holds,
        ladder_first_failing_rung=first_fail,
    )
