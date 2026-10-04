"""The bastion-finder field test (build B2).

On 100 unfiltered seeds the agent enters the Nether, runs the entity-counter and
pie-chart procedures, and reports a bearing (or "nothing found"). The bearing is then
scored against ground truth from an :class:`~rsg.eval.sources.OracleSource`: world files
post-hoc (EVAL_POSTRUN) or the rsg-practice oracle live (VALIDATION). That number decides
whether legal overlays can replace loaded-chunk scans.

Per trial, with ``R`` = the detection radius and ``tol`` = the bearing tolerance:

=====================  =============================================================
label                  meaning
=====================  =============================================================
TP                     a bearing was claimed and some bastion within R lies within tol
FP_NO_BASTION          a bearing was claimed but no bastion lies within R
FP_WRONG_BEARING       bastion(s) within R, but the claimed bearing misses all of them
FN                     nothing claimed although a bastion lies within R
TN                     nothing claimed and no bastion within R
=====================  =============================================================

Negatives (TN, FP_NO_BASTION) rest on the *absence* of a bastion, so a trial is scored only
when the oracle shows its structure list is complete around the origin
(:meth:`~rsg.eval.sources.OracleSource.structure_coverage` over R plus
``structure_margin_blocks``, since a bastion whose start chunk lies outside R can still
reach into it). World files must hold every such chunk at ``structure_starts`` or later;
otherwise the trial is listed as unscored, never guessed.

The headline metrics count one trial per seed (the first claim of each world; the B2
protocol is "100 unfiltered seeds"); every claim is also counted in ``claim_counts``.
``published`` needs ``n_required`` distinct seeds and no unscored trial.

Precision = TP / all claims. Recall = TP / trials with a bastion within R. Bearing errors
are reported for every claim with a bastion in range (to the closest-in-angle bastion);
a claim that points at a fortress is counted as a kind confusion. Bastion bearings are
measured to the bounds centre (the start chunk centre when bounds are unknown) with the
F3 yaw convention (rsg.core.units.yaw_to). Truth is filtered to the Nether.
"""

from enum import StrEnum
from typing import Awaitable, Callable, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension, Vec3, yaw_delta, yaw_to

from .logs import LoggedEvent
from .sources import CHUNK_BLOCKS, BastionType, OracleSource, StructureKind, StructureQuery, StructureTruth
from .stats import describe, rate, wilson_interval

B2_SEEDS = 100
"""B2 protocol size ("100 unfiltered seeds", benchmarks.yaml six_builds)."""

DEFAULT_BEARING_TOLERANCE_DEG = 22.5
"""Declared scoring tolerance: one compass octant either side. An evaluation parameter, not a game number."""

DEFAULT_STRUCTURE_MARGIN_BLOCKS = 128.0
"""Extra coverage radius beyond R required before a trial is scored: a conservative
upper bound on how far a bastion's pieces reach from its start chunk. An evaluation
parameter (larger only demands more coverage), not a game fact; a FactBase fact for the
bastion extent is requested in docs/modules/eval.md. 128 blocks is also the 8-chunk ring
of structure_starts chunks the 1.16.1 server keeps around every fully generated chunk."""


class TrialLabel(StrEnum):
    TP = "tp"
    FP_NO_BASTION = "fp_no_bastion"
    FP_WRONG_BEARING = "fp_wrong_bearing"
    FN = "fn"
    TN = "tn"


class BearingClaim(BaseModel):
    """What the agent reported (from its own pixels) at the measuring point."""

    model_config = ConfigDict(frozen=True)

    detected: bool
    yaw_deg: float | None = None
    method: str = "entity_counter"  # entity_counter | pie_chart | combined
    confidence: float | None = None
    estimated_distance: float | None = None


class BastionFinderTrial(BaseModel):
    """One seed's measurement. ``origin`` is the agent's Nether position (F3 XYZ) when it measured."""

    model_config = ConfigDict(frozen=True)

    trial_id: str
    run_id: str | None = None
    world_ref: str | None = None  # world folder or practice-instance id used to resolve the oracle
    origin: tuple[float, float, float]
    claim: BearingClaim
    igt_seconds: float | None = None


class FieldTestConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    detection_radius_blocks: float = Field(gt=0)
    bearing_tolerance_deg: float = Field(default=DEFAULT_BEARING_TOLERANCE_DEG, gt=0, le=180)
    n_required: int = Field(default=B2_SEEDS, gt=0)
    structure_margin_blocks: float = Field(default=DEFAULT_STRUCTURE_MARGIN_BLOCKS, ge=0)

    @classmethod
    def from_render_distance(cls, render_distance_chunks: int, **kw: float) -> "FieldTestConfig":
        """Radius = the client's render distance (the entity counter only sees loaded entities)."""
        return cls(detection_radius_blocks=float(render_distance_chunks * CHUNK_BLOCKS), **kw)

    @property
    def coverage_radius_blocks(self) -> float:
        return self.detection_radius_blocks + self.structure_margin_blocks


class TrialScore(BaseModel):
    model_config = ConfigDict(frozen=True)

    trial_id: str
    seed_key: str | None = None  # world_ref, else run_id: one B2 seed
    label: TrialLabel
    bastions_in_range: int
    nearest_bastion_distance: float | None
    nearest_bastion_type: BastionType | None
    true_yaw_deg: float | None  # to the nearest bastion in range
    bearing_error_deg: float | None  # claimed vs the closest-in-angle bastion in range
    matched_bastion_type: BastionType | None
    pointed_at_fortress: bool = False


def seed_key(trial: BastionFinderTrial) -> str:
    """The world a trial measured (``world_ref``, else ``run_id``, else the trial itself)."""
    return trial.world_ref or trial.run_id or trial.trial_id


def _abs_err(a: float, b: float) -> float:
    return abs(yaw_delta(a, b))


def score_trial(trial: BastionFinderTrial, truths: Iterable[StructureTruth], config: FieldTestConfig) -> TrialScore:
    """Pure scoring of one trial against the structures known near its origin."""
    origin = Vec3(*trial.origin)
    nether = [t for t in truths if t.dimension is Dimension.NETHER]
    bastions = sorted(
        (t for t in nether if t.kind == StructureKind.BASTION.value and t.horizontal_distance(origin) <= config.detection_radius_blocks),
        key=lambda t: t.horizontal_distance(origin),
    )
    fortresses = [t for t in nether if t.kind == StructureKind.FORTRESS.value and t.horizontal_distance(origin) <= config.detection_radius_blocks]

    def yaw_of(t: StructureTruth) -> float | None:
        a = t.anchor()
        if a.x == origin.x and a.z == origin.z:
            return None
        return yaw_to(origin, a)

    nearest = bastions[0] if bastions else None
    true_yaw = yaw_of(nearest) if nearest is not None else None
    claim = trial.claim
    err = None
    matched = None
    at_fort = False
    if claim.detected and claim.yaw_deg is not None and bastions:
        best = None
        for b in bastions:
            y = yaw_of(b)
            e = 0.0 if y is None else _abs_err(claim.yaw_deg, y)
            if best is None or e < best[0]:
                best = (e, b)
        assert best is not None
        err, matched_t = best
        matched = matched_t.bastion_type
    if claim.detected and claim.yaw_deg is not None and fortresses:
        f_err = min((_abs_err(claim.yaw_deg, y) for y in (yaw_of(f) for f in fortresses) if y is not None), default=None)
        at_fort = f_err is not None and f_err <= config.bearing_tolerance_deg and (err is None or f_err < err)
    if claim.detected:
        if not bastions:
            label = TrialLabel.FP_NO_BASTION
        elif claim.yaw_deg is not None and err is not None and err <= config.bearing_tolerance_deg:
            label = TrialLabel.TP
        else:
            label = TrialLabel.FP_WRONG_BEARING
    else:
        label = TrialLabel.FN if bastions else TrialLabel.TN
    return TrialScore(
        trial_id=trial.trial_id,
        seed_key=seed_key(trial),
        label=label,
        bastions_in_range=len(bastions),
        nearest_bastion_distance=nearest.horizontal_distance(origin) if nearest is not None else None,
        nearest_bastion_type=nearest.bastion_type if nearest is not None else None,
        true_yaw_deg=true_yaw,
        bearing_error_deg=err,
        matched_bastion_type=matched if label is TrialLabel.TP else None,
        pointed_at_fortress=at_fort,
    )


class FieldTestSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: FieldTestConfig
    n: int  # scored seeds (headline: first claim per seed)
    seeds: int
    n_claims: int  # every scored trial
    claim_counts: dict[str, int]  # labels over every scored trial
    counts: dict[str, int]  # labels over the headline trials
    precision: float | None
    precision_ci95: tuple[float, float] | None
    recall: float | None
    recall_ci95: tuple[float, float] | None
    false_positive_rate: float | None  # FP_NO_BASTION / trials without a bastion in range
    bearing_error: dict[str, float | None]
    recall_by_type: dict[str, float | None]
    kind_confusions: int
    unscored: dict[str, str] = Field(default_factory=dict)  # trial id -> why truth was unavailable
    published: bool
    oracle_origins: tuple[str, ...] = ()


def _label_counts(scores: Iterable[TrialScore]) -> dict[str, int]:
    counts = {lbl.value: 0 for lbl in TrialLabel}
    for s in scores:
        counts[s.label.value] += 1
    return counts


def summarize(scores: Sequence[TrialScore], config: FieldTestConfig, *, unscored: Mapping[str, str] | None = None, origins: Iterable[str] = ()) -> FieldTestSummary:
    """Headline metrics over the first scored claim of each seed; every claim in ``claim_counts``."""
    all_scores = list(scores)
    firsts: dict[str, TrialScore] = {}
    for s in all_scores:
        firsts.setdefault(s.seed_key or s.trial_id, s)
    scores = list(firsts.values())
    counts = _label_counts(scores)
    tp = counts[TrialLabel.TP.value]
    claims = tp + counts[TrialLabel.FP_NO_BASTION.value] + counts[TrialLabel.FP_WRONG_BEARING.value]
    positives = tp + counts[TrialLabel.FN.value] + counts[TrialLabel.FP_WRONG_BEARING.value]
    negatives = counts[TrialLabel.FP_NO_BASTION.value] + counts[TrialLabel.TN.value]
    errs = [s.bearing_error_deg for s in scores if s.bearing_error_deg is not None]
    by_type: dict[str, float | None] = {}
    for bt in BastionType:
        pos = [s for s in scores if s.bastions_in_range and s.nearest_bastion_type is bt]
        if pos:
            by_type[bt.value] = rate(sum(1 for s in pos if s.label is TrialLabel.TP), len(pos))
    n_seeds = len(scores)
    return FieldTestSummary(
        config=config,
        n=n_seeds,
        seeds=n_seeds,
        n_claims=len(all_scores),
        claim_counts=_label_counts(all_scores),
        counts=counts,
        precision=rate(tp, claims),
        precision_ci95=wilson_interval(tp, claims) if claims else None,
        recall=rate(tp, positives),
        recall_ci95=wilson_interval(tp, positives) if positives else None,
        false_positive_rate=rate(counts[TrialLabel.FP_NO_BASTION.value], negatives),
        bearing_error=describe(errs),
        recall_by_type=by_type,
        kind_confusions=sum(1 for s in scores if s.pointed_at_fortress),
        unscored=dict(unscored or {}),
        published=n_seeds >= config.n_required and not unscored,
        oracle_origins=tuple(sorted(set(origins))),
    )


class FieldTestResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    summary: FieldTestSummary
    scores: tuple[TrialScore, ...]


OracleResolver = Callable[[BastionFinderTrial], OracleSource | Awaitable[OracleSource]]


async def run_bastion_finder_field_test(trials: Sequence[BastionFinderTrial], resolve_oracle: OracleResolver, config: FieldTestConfig) -> FieldTestResult:
    """Score every trial against its world's oracle.

    Trials whose truth is unavailable, or whose structure list the oracle cannot show to
    be complete around the origin, are listed as unscored, never guessed.
    """
    scores: list[TrialScore] = []
    unscored: dict[str, str] = {}
    origins: list[str] = []
    ids = [t.trial_id for t in trials]
    if len(ids) != len(set(ids)):
        raise ValueError("trial ids must be unique")
    for trial in trials:
        try:
            src = resolve_oracle(trial)
            if hasattr(src, "__await__"):
                src = await src  # type: ignore[misc]
            coverage = await src.structure_coverage(Dimension.NETHER, trial.origin, config.coverage_radius_blocks)  # type: ignore[union-attr]
            if not coverage.complete:
                unscored[trial.trial_id] = f"incomplete chunk coverage: {coverage.detail or 'structure list not complete'}"
                continue
            truths = await src.structures(  # type: ignore[union-attr]
                StructureQuery(
                    kinds=(StructureKind.BASTION.value, StructureKind.FORTRESS.value),
                    dimension=Dimension.NETHER,
                    center=trial.origin,
                    radius_blocks=config.detection_radius_blocks,
                )
            )
            origins.append(src.origin.value)  # type: ignore[union-attr]
        except Exception as exc:  # truth unavailable for this world: report, do not score
            unscored[trial.trial_id] = f"{type(exc).__name__}: {exc}"
            continue
        scores.append(score_trial(trial, truths, config))
    return FieldTestResult(summary=summarize(scores, config, unscored=unscored, origins=origins), scores=tuple(scores))


def bastion_types_match_facts(facts: FactBase) -> bool:
    """``BastionType`` (minus ``unknown``) equals the ``bastion.types`` fact."""
    declared = set(facts.value("bastion.types").value)
    return declared == {b.value for b in BastionType if b is not BastionType.UNKNOWN}


BEARING_EVENT_KINDS: tuple[str, ...] = ("nether.bastion_bearing", "perception.bastion_bearing")
"""Event kinds the agent side may publish for a bearing claim (see docs/modules/eval.md)."""


def trials_from_events(events: Sequence[LoggedEvent], *, run_id: str, world_ref: str | None = None, kinds: Sequence[str] = BEARING_EVENT_KINDS) -> list[BastionFinderTrial]:
    """Extract bearing claims from an agent event log (tolerant of field names).

    Expected payload: ``origin`` or ``position`` ([x, y, z], Nether F3), ``yaw`` or
    ``bearing_deg`` (F3 yaw, absent / null when nothing was found), optional ``detected``,
    ``method``, ``confidence``.
    """
    out: list[BastionFinderTrial] = []
    for i, e in enumerate(ev for ev in events if ev.kind in set(kinds)):
        pos = e.get("origin") or e.get("position")
        if not pos or len(pos) != 3:
            continue
        yaw = e.get("yaw", e.get("bearing_deg"))
        detected = bool(e.get("detected", yaw is not None))
        out.append(
            BastionFinderTrial(
                trial_id=f"{run_id}#{i}",
                run_id=run_id,
                world_ref=world_ref,
                origin=(float(pos[0]), float(pos[1]), float(pos[2])),
                claim=BearingClaim(detected=detected, yaw_deg=float(yaw) if yaw is not None else None, method=str(e.get("method", "entity_counter")), confidence=e.get("confidence")),
                igt_seconds=e.igt_seconds,
            )
        )
    return out
