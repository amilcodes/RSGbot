"""Per-phase splits against the MCSR Elo-band table, and death attribution against the MCSR prior.

Splits. Agent phases (``PhaseId``) are mapped onto the table's segments by
``phase_to_segment`` (benchmarks.yaml). Phase durations come from the event log's
``phase_changed`` events (stamp ticks = the agent's IGT estimate), or, without a log, from
milestone splits (each phase ends at its last split; an approximation that is flagged).
A segment is compared only when every phase mapped to it has ended. For each segment the
*equivalent band* is the fastest band whose winners' median is at or above the agent's
time.

Deaths. Each death is mapped onto the prior's categories by its phase
(:data:`PHASE_TO_DEATH_CATEGORY`) and its dimension (:func:`death_category`): a death in
the Overworld during a Nether phase (for example the pearls phase's Overworld enderman
fallback) is an ``overworld`` death, and a death in the Nether during an Overworld phase
is ``nether_before_structure``. Observed shares are compared with the prior shares with
an exact binomial test, and the per-run rates (died in the bastion given reached, died in
the End given reached, runs with a death) with Wilson intervals. The prior counts human
deaths with no spawn point set, optimising speed; the comparison is about *where* caution
is spent, not an absolute target. The agent sets its spawn deliberately; records do not
yet say whether a spawn point was set (core change request ``DeathRecord.spawn_set`` in
docs/modules/eval.md), so every death is compared for now and the note says so.
"""

from typing import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import PhaseId
from rsg.core.records import AttemptOutcome, AttemptRecord, DeathRecord, MilestoneSplit
from rsg.core.units import Dimension
from rsg.core.version import TICKS_PER_SECOND

from . import benchmarks as bm
from .benchmarks import ELO_FINISH_SEGMENT, EloBandTable
from .logs import LoggedEvent
from .stats import binomial_two_sided_p, median, rate, wilson_interval

PHASE_ORDER: tuple[str, ...] = tuple(p.value for p in PhaseId)

PHASE_TO_DEATH_CATEGORY: dict[str, str] = {
    PhaseId.OVERWORLD_KIT.value: "overworld",
    PhaseId.PORTAL.value: "overworld",
    PhaseId.NETHER_SEARCH.value: "nether_before_structure",
    PhaseId.PEARLS.value: "bastion",
    PhaseId.FORTRESS.value: "fortress",
    PhaseId.EXIT_LOCATE.value: "blind_travel",
    PhaseId.STRONGHOLD.value: "stronghold",
    PhaseId.END_ARRIVAL.value: "end",
    PhaseId.DRAGON.value: "end",
}
"""Agent phase -> MCSR death-prior category for a death in the phase's usual dimension.
The pearls phase is the bastion phase of the playbook (barter at a bastion); its
Overworld enderman fallbacks are re-attributed by :func:`death_category`."""

NETHER_CATEGORIES = frozenset({"nether_before_structure", "bastion", "fortress"})
OVERWORLD_CATEGORIES = frozenset({"overworld", "stronghold"})

UNATTRIBUTED = "unattributed"


def death_category(phase: str | None, dimension: str | None, mapping: Mapping[str, str] | None = None) -> str:
    """Prior category of one death from (phase, dimension).

    The phase decides the category; the dimension corrects it when they disagree: a death
    in the Overworld during a Nether-category phase is ``overworld``, a death in the Nether
    during an Overworld-category phase is ``nether_before_structure``, and any death in the
    End is ``end``.
    """
    cat = (mapping or PHASE_TO_DEATH_CATEGORY).get(phase or "", UNATTRIBUTED)
    dim = None
    if dimension:
        try:
            dim = Dimension(dimension if ":" in dimension else f"minecraft:{dimension}")
        except ValueError:
            dim = None
    if dim is Dimension.OVERWORLD and cat in NETHER_CATEGORIES:
        return "overworld"
    if dim is Dimension.NETHER and cat in OVERWORLD_CATEGORIES:
        return "nether_before_structure"
    if dim is Dimension.END and cat != UNATTRIBUTED:
        return "end"
    return cat


def _category(d: DeathRecord, mapping: Mapping[str, str]) -> str:
    return death_category(d.phase, d.dimension, mapping)


class PhaseInterval(BaseModel):
    model_config = ConfigDict(frozen=True)

    phase: str
    start_s: float
    end_s: float | None  # None: phase still running at the end of the record
    approximate: bool = False

    @property
    def duration_s(self) -> float | None:
        return None if self.end_s is None else max(0.0, self.end_s - self.start_s)


def phase_intervals_from_events(events: Sequence[LoggedEvent], *, end_s: float | None = None, completed: bool = False) -> list[PhaseInterval]:
    """Phase intervals from ``phase_changed`` events (IGT from stamp ticks).

    The last phase ends at ``end_s`` only when the run ``completed`` (otherwise it is open).
    """
    changes = [(e.tick / TICKS_PER_SECOND, str(e.get("new"))) for e in events if e.kind == "phase_changed" and e.tick is not None and e.get("new")]
    out: list[PhaseInterval] = []
    for i, (t, phase) in enumerate(changes):
        if i + 1 < len(changes):
            nxt = changes[i + 1][0]
        else:
            nxt = end_s if completed else None
        out.append(PhaseInterval(phase=phase, start_s=t, end_s=nxt))
    return out


def phase_intervals_from_splits(splits: Sequence[MilestoneSplit], *, end_s: float | None = None, completed: bool = False) -> list[PhaseInterval]:
    """Approximate intervals from milestone splits: a phase spans from the previous phase's
    last split to its own last split. Flagged ``approximate``."""
    last_by_phase: dict[str, float] = {}
    for s in splits:
        last_by_phase[s.phase] = max(last_by_phase.get(s.phase, 0.0), s.igt_seconds)
    phases = [p for p in PHASE_ORDER if p in last_by_phase]
    out: list[PhaseInterval] = []
    start = 0.0
    for i, p in enumerate(phases):
        is_last = i == len(phases) - 1
        end = last_by_phase[p]
        if is_last and completed and end_s is not None:
            end = end_s
        elif is_last and not completed:
            out.append(PhaseInterval(phase=p, start_s=start, end_s=None, approximate=True))
            break
        out.append(PhaseInterval(phase=p, start_s=start, end_s=end, approximate=True))
        start = end
    return out


def segment_durations(intervals: Iterable[PhaseInterval], phase_to_segment: Mapping[str, str] | None = None) -> dict[str, float]:
    """Sum closed phase durations per Elo segment; a segment with any open phase is omitted."""
    mapping = dict(phase_to_segment or bm.load().phase_to_segment)
    totals: dict[str, float] = {}
    open_segments: set[str] = set()
    for iv in intervals:
        seg = mapping.get(iv.phase)
        if seg is None:
            continue
        d = iv.duration_s
        if d is None:
            open_segments.add(seg)
            continue
        totals[seg] = totals.get(seg, 0.0) + d
    return {k: v for k, v in totals.items() if k not in open_segments}


class SegmentComparison(BaseModel):
    model_config = ConfigDict(frozen=True)

    segment: str
    agent_seconds: float | None
    n: int = 1
    band_medians: dict[str, float]
    equivalent_band: str | None  # fastest band whose median >= agent time; None if slower than all
    slower_than_all_bands: bool
    ratio_to_slowest_band: float | None


def equivalent_band(seconds: float, segment: str, table: EloBandTable) -> str | None:
    for band in table.band_order:
        if table.median(band, segment) >= seconds:
            return band
    return None


def compare_segments(segment_seconds: Mapping[str, float], *, total_igt_s: float | None = None, n: int = 1, table: EloBandTable | None = None) -> list[SegmentComparison]:
    """One comparison per table segment (agent time ``None`` where the agent has none)."""
    t = table or bm.load().elo
    out: list[SegmentComparison] = []
    slowest = t.band_order[-1]
    for seg in t.segments:
        val = total_igt_s if seg == ELO_FINISH_SEGMENT else segment_seconds.get(seg)
        medians = {b: t.median(b, seg) for b in t.band_order}
        if val is None:
            out.append(SegmentComparison(segment=seg, agent_seconds=None, n=0, band_medians=medians, equivalent_band=None, slower_than_all_bands=False, ratio_to_slowest_band=None))
            continue
        band = equivalent_band(val, seg, t)
        out.append(
            SegmentComparison(
                segment=seg,
                agent_seconds=val,
                n=n,
                band_medians=medians,
                equivalent_band=band,
                slower_than_all_bands=band is None,
                ratio_to_slowest_band=val / medians[slowest] if medians[slowest] > 0 else None,
            )
        )
    return out


def attempt_segments(attempt: AttemptRecord, events: Sequence[LoggedEvent] | None = None) -> dict[str, float]:
    completed = attempt.outcome is AttemptOutcome.COMPLETED
    if events:
        ivs = phase_intervals_from_events(events, end_s=attempt.timing.igt_seconds, completed=completed)
    else:
        ivs = phase_intervals_from_splits(attempt.splits, end_s=attempt.timing.igt_seconds, completed=completed)
    return segment_durations(ivs)


def campaign_split_comparison(
    attempts: Sequence[AttemptRecord],
    events_by_run: Mapping[str, Sequence[LoggedEvent]] | None = None,
    *,
    completed_only: bool = True,
) -> list[SegmentComparison]:
    """Median agent segment times across attempts (completed ones by default, as the table is winners')."""
    events_by_run = events_by_run or {}
    chosen = [a for a in attempts if (a.outcome is AttemptOutcome.COMPLETED or not completed_only) and a.outcome is not AttemptOutcome.NOT_CONFIGURED]
    per_seg: dict[str, list[float]] = {}
    for a in chosen:
        for seg, v in attempt_segments(a, events_by_run.get(a.run_id)).items():
            per_seg.setdefault(seg, []).append(v)
    finishes = [a.timing.igt_seconds for a in chosen if a.outcome is AttemptOutcome.COMPLETED]
    med = {seg: median(vals) for seg, vals in per_seg.items()}
    comps = compare_segments({k: v for k, v in med.items() if v is not None}, total_igt_s=median(finishes))
    return [c.model_copy(update={"n": len(finishes) if c.segment == ELO_FINISH_SEGMENT else len(per_seg.get(c.segment, []))}) if c.agent_seconds is not None else c for c in comps]


# --- deaths ------------------------------------------------------------------------------------------------


class CategoryAttribution(BaseModel):
    model_config = ConfigDict(frozen=True)

    category: str
    deaths: int
    observed_share: float | None
    prior_share: float | None
    expected_deaths: float | None
    ratio_to_prior: float | None
    p_value: float | None


class PerRunRate(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    numerator: int
    denominator: int
    rate: float | None
    ci95: tuple[float, float] | None
    prior: float | None


class DeathAttribution(BaseModel):
    model_config = ConfigDict(frozen=True)

    attempts: int
    total_deaths: int
    attributed_deaths: int
    categories: tuple[CategoryAttribution, ...]
    by_cause: dict[str, int]
    by_dimension: dict[str, int]
    unrecoverable: int
    per_run: tuple[PerRunRate, ...]
    prior_source: str = ""
    note: str = Field(
        default=(
            "MCSR prior: human deaths with no spawn point set while optimising speed; compare where deaths happen, not absolute rates. "
            "Agent deaths are not yet split by whether a spawn point was set (no spawn_set field in DeathRecord), so all are compared."
        )
    )


def reached_phases(attempt: AttemptRecord) -> set[str]:
    """Phases the attempt entered (every phase up to the furthest one seen)."""
    seen = {s.phase for s in attempt.splits} | {d.phase for d in attempt.deaths if d.phase}
    if attempt.terminal_phase:
        seen.add(attempt.terminal_phase)
    idx = [PHASE_ORDER.index(p) for p in seen if p in PHASE_ORDER]
    if not idx:
        return set()
    return set(PHASE_ORDER[: max(idx) + 1])


def attribute_deaths(attempts: Sequence[AttemptRecord], *, phase_to_category: Mapping[str, str] | None = None) -> DeathAttribution:
    prior = bm.load().death_prior
    mapping = dict(phase_to_category or PHASE_TO_DEATH_CATEGORY)
    played = [a for a in attempts if a.outcome is not AttemptOutcome.NOT_CONFIGURED]
    counts: dict[str, int] = {c: 0 for c in prior.shares}
    by_cause: dict[str, int] = {}
    by_dim: dict[str, int] = {}
    unattributed = 0
    unrecoverable = 0
    total = 0
    for a in played:
        for d in a.deaths:
            total += 1
            cat = _category(d, mapping)
            if cat in counts:
                counts[cat] += 1
            else:
                unattributed += 1
            by_cause[d.cause] = by_cause.get(d.cause, 0) + 1
            by_dim[d.dimension or "unknown"] = by_dim.get(d.dimension or "unknown", 0) + 1
            if not d.recoverable:
                unrecoverable += 1
    attributed = total - unattributed
    cats: list[CategoryAttribution] = []
    for cat, share in prior.shares.items():
        k = counts[cat]
        cats.append(
            CategoryAttribution(
                category=cat,
                deaths=k,
                observed_share=rate(k, attributed),
                prior_share=share,
                expected_deaths=share * attributed if attributed else None,
                ratio_to_prior=(k / attributed) / share if attributed and share > 0 else None,
                p_value=binomial_two_sided_p(k, attributed, share) if attributed else None,
            )
        )
    if unattributed:
        cats.append(CategoryAttribution(category=UNATTRIBUTED, deaths=unattributed, observed_share=rate(unattributed, total), prior_share=None, expected_deaths=None, ratio_to_prior=None, p_value=None))

    def per_run(name: str, category: str | None, prior_key: str) -> PerRunRate:
        cat_phases = {p for p, c in mapping.items() if c == category} if category else set()
        if category is None:
            denom_runs = played
            num = sum(1 for a in played if a.deaths)
        else:
            denom_runs = [a for a in played if reached_phases(a) & cat_phases]
            num = sum(1 for a in denom_runs if any(_category(d, mapping) == category for d in a.deaths))
        n = len(denom_runs)
        return PerRunRate(name=name, numerator=num, denominator=n, rate=rate(num, n), ci95=wilson_interval(num, n) if n else None, prior=prior.per_run.get(prior_key))

    rates = (
        per_run("died_in_bastion_given_reached", "bastion", "died_in_bastion_given_reached"),
        per_run("died_in_end_given_reached", "end", "died_in_end_given_reached"),
        per_run("runs_with_at_least_one_death", None, "runs_with_at_least_one_death"),
    )
    return DeathAttribution(
        attempts=len(played),
        total_deaths=total,
        attributed_deaths=attributed,
        categories=tuple(cats),
        by_cause=dict(sorted(by_cause.items(), key=lambda kv: (-kv[1], kv[0]))),
        by_dimension=by_dim,
        unrecoverable=unrecoverable,
        per_run=rates,
        prior_source=prior.source,
    )
