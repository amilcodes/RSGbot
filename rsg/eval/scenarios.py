"""Scenario / set-piece scoring from ground-truth scenario records.

Practice scenarios (the rsg-practice mod's ``scenario.*`` ops, or any other
:class:`~rsg.eval.sources.OracleSource` that provides ``SCENARIO``) end in a record with
an outcome (success / failure / timeout / aborted), durations and deaths. Set pieces and
primitives are judged *after retries*: a trial passes if any of its first
``1 + max_retries`` attempts succeeded. The target is
``set_piece_pass_rate_after_retries_min`` from benchmarks.yaml (B3).

``meets_target`` is ``None`` until there are at least ``min_trials`` trials (default
``ceil(1 / (1 - target))``: 100 for a 99% bar, the fewest trials at which one failure
is distinguishable), so a handful of lucky trials never "meets" B3.
``ci_lower_meets_target`` additionally reports whether the Wilson 95% lower bound clears
the target.

Aborted attempts (operator stop) are excluded from scoring and reported. Retries of one
trial are grouped by ``params[trial_key]`` (default ``"trial"``), else every record is
its own trial; attempts within a trial are ordered by start tick.
"""

import asyncio
import math
from typing import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.version import TICKS_PER_SECOND

from . import benchmarks as bm
from .sources import OracleSource, ScenarioOutcome, ScenarioRecordTruth
from .stats import median, rate, wilson_interval


class ScenarioScore(BaseModel):
    model_config = ConfigDict(frozen=True)

    scenario: str
    trials: int
    attempts: int
    aborted: int
    first_try_passes: int
    passes_after_retries: int
    first_try_rate: float | None
    rate_after_retries: float | None
    rate_ci95: tuple[float, float] | None
    max_retries: int
    target: float
    min_trials: int
    meets_target: bool | None  # None until min_trials trials
    ci_lower_meets_target: bool | None = None
    median_success_igt_s: float | None
    deaths: int
    timeouts: int
    fact_ids: tuple[str, ...] = ()


def _order_key(r: ScenarioRecordTruth) -> tuple[int, str]:
    return (r.start_server_tick if r.start_server_tick is not None else 0, r.started_at or "")


def default_min_trials(target: float) -> int:
    """``ceil(1 / (1 - target))`` (100 for 0.99); 1 for a target of 0."""
    if not 0.0 <= target < 1.0:
        raise ValueError("a pass-rate target is in [0, 1)")
    return max(1, math.ceil(round(1.0 / (1.0 - target), 9)))


def score_scenarios(
    records: Iterable[ScenarioRecordTruth], *, max_retries: int = 2, trial_key: str = "trial", target: float | None = None, min_trials: int | None = None
) -> dict[str, ScenarioScore]:
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    tgt = target if target is not None else bm.load().set_piece_pass_rate_after_retries_min
    n_min = min_trials if min_trials is not None else default_min_trials(tgt)
    if n_min < 1:
        raise ValueError("min_trials must be >= 1")
    by_scenario: dict[str, list[ScenarioRecordTruth]] = {}
    for r in records:
        if r.outcome is None:
            continue  # still running: not a result yet
        by_scenario.setdefault(r.scenario, []).append(r)
    out: dict[str, ScenarioScore] = {}
    for scen, recs in sorted(by_scenario.items()):
        aborted = [r for r in recs if r.outcome is ScenarioOutcome.ABORTED]
        scored = [r for r in recs if r.outcome is not ScenarioOutcome.ABORTED]
        groups: dict[str, list[ScenarioRecordTruth]] = {}
        for r in scored:
            key = str(r.params.get(trial_key)) if r.params.get(trial_key) is not None else r.run_id
            groups.setdefault(key, []).append(r)
        first = after = 0
        for g in groups.values():
            g.sort(key=_order_key)
            window = g[: 1 + max_retries]
            if window[0].outcome is ScenarioOutcome.SUCCESS:
                first += 1
            if any(r.outcome is ScenarioOutcome.SUCCESS for r in window):
                after += 1
        n = len(groups)
        r_after = rate(after, n)
        ci = wilson_interval(after, n) if n else None
        enough = n >= n_min
        times = [r.duration_igt_ticks / TICKS_PER_SECOND for r in scored if r.outcome is ScenarioOutcome.SUCCESS and r.duration_igt_ticks is not None]
        out[scen] = ScenarioScore(
            scenario=scen,
            trials=n,
            attempts=len(scored),
            aborted=len(aborted),
            first_try_passes=first,
            passes_after_retries=after,
            first_try_rate=rate(first, n),
            rate_after_retries=r_after,
            rate_ci95=ci,
            max_retries=max_retries,
            target=tgt,
            min_trials=n_min,
            meets_target=None if (r_after is None or not enough) else r_after >= tgt,
            ci_lower_meets_target=None if (ci is None or not enough) else ci[0] >= tgt,
            median_success_igt_s=median(times),
            deaths=sum(r.deaths or 0 for r in scored),
            timeouts=sum(1 for r in scored if r.outcome is ScenarioOutcome.TIMEOUT),
            fact_ids=tuple(sorted({f for r in recs for f in r.fact_ids})),
        )
    return out


class ScenarioCollector:
    """Polls an OracleSource until a scenario record is finished (success / failure / timeout / aborted)."""

    def __init__(self, source: OracleSource, *, poll_s: float = 1.0) -> None:
        self.source = source
        self.poll_s = poll_s

    async def wait_finished(self, run_id: str, *, timeout_s: float) -> ScenarioRecordTruth | None:
        """The finished record, or ``None`` if it did not finish in time (never a fabricated outcome)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            rec = await self.source.scenario_record(run_id)
            if rec is not None and rec.outcome is not None:
                return rec
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(self.poll_s)


class ScenarioReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    scores: dict[str, ScenarioScore]
    all_meet_target: bool | None
    missing: tuple[str, ...] = Field(default=())


def scenario_report(scores: Mapping[str, ScenarioScore], required: Sequence[str] = ()) -> ScenarioReport:
    missing = tuple(s for s in required if s not in scores)
    flags = [s.meets_target for s in scores.values()]
    all_ok = None if (missing or any(f is None for f in flags) or not flags) else all(flags)
    return ScenarioReport(scores=dict(scores), all_meet_target=all_ok, missing=missing)
