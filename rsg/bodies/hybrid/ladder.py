"""The stage-two perception ladder: swap one channel at a time until completion holds.

Stage two of the build plan keeps the Mineflayer actuator and replaces line-of-sight state
channels with pixel perception of a mirror client, one channel per rung. A rung passes when its
completion rate stays within ``tolerance_points`` percentage points of the all-state baseline
(the design report's "within a few points"); a failing rung names the channel to fix before
climbing further.

The comparison is statistical, never on point estimates: the drop ``baseline - rung`` gets a
Newcombe hybrid-score interval (from the two Wilson intervals) at ``confidence``. A rung

* holds when the whole interval is within the tolerance (the drop is shown to be small);
* fails when the whole interval is beyond it (the drop is shown to be too large);
* is inconclusive otherwise, or below ``min_attempts`` per arm: the verdict asks for more runs.

With the defaults (3 points, 95 %) a 100-run campaign per rung is inconclusive unless the
difference is large; the campaign size, tolerance and confidence are the ladder runner's choice.
This module is pure bookkeeping over campaign results; running the rungs is the runner's and
evaluator's job.
"""

import math
from collections.abc import Sequence
from statistics import NormalDist

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.observation import ObsChannel

LADDER_ORDER: tuple[ObsChannel, ...] = (
    ObsChannel.CHAT,
    ObsChannel.DEATH,
    ObsChannel.BOSSBAR,
    ObsChannel.SUBTITLES,
    ObsChannel.F3,
    ObsChannel.PIE_CHART,
    ObsChannel.HUD,
    ObsChannel.SCREEN,
    ObsChannel.HAZARDS,
    ObsChannel.EYE_TRACK,
    ObsChannel.DETECTIONS,
)
"""Default order: text overlays first (most mature parsers), learned-detector channels last.
HUD, SCREEN and DEATH need a mirror that renders the bot's own HUD and screens (protocol mirror)."""

MIRROR_GUI_CHANNELS: frozenset[ObsChannel] = frozenset({ObsChannel.HUD, ObsChannel.SCREEN, ObsChannel.DEATH})
"""Channels a ``/spectate`` mirror client cannot show (spectator HUD, no inventory, no death screen)."""

SPECTATE_LADDER_ORDER: tuple[ObsChannel, ...] = tuple(c for c in LADDER_ORDER if c not in MIRROR_GUI_CHANNELS)
"""The ladder a ``/spectate`` mirror can climb."""


def ladder_plan(order: Sequence[ObsChannel] = LADDER_ORDER) -> list[frozenset[ObsChannel]]:
    """Cumulative pixel-channel sets, rung 0 (all state) first."""
    if len(set(order)) != len(order):
        raise ValueError("ladder order repeats a channel")
    rungs: list[frozenset[ObsChannel]] = [frozenset()]
    for ch in order:
        rungs.append(rungs[-1] | {ch})
    return rungs


class RungResult(BaseModel):
    """Completion counts of one campaign at one rung."""

    model_config = ConfigDict(frozen=True)

    pixel_channels: frozenset[ObsChannel]
    attempts: int = Field(ge=0)
    completions: int = Field(ge=0)

    @model_validator(mode="after")
    def _check(self) -> "RungResult":
        if self.completions > self.attempts:
            raise ValueError("completions cannot exceed attempts")
        return self

    @property
    def rate(self) -> float | None:
        return None if self.attempts == 0 else self.completions / self.attempts


DEFAULT_MIN_ATTEMPTS = 30
DEFAULT_CONFIDENCE = 0.95


def wilson_interval(successes: int, n: int, confidence: float = DEFAULT_CONFIDENCE) -> tuple[float, float] | None:
    """Wilson score interval of ``successes / n`` (None when ``n == 0``)."""
    if n == 0:
        return None
    z = NormalDist().inv_cdf(0.5 + confidence / 2.0)
    p = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def drop_interval(baseline: RungResult, rung: RungResult, confidence: float = DEFAULT_CONFIDENCE) -> tuple[float, float] | None:
    """Newcombe hybrid-score interval of ``baseline.rate - rung.rate`` (None without data)."""
    a = wilson_interval(baseline.completions, baseline.attempts, confidence)
    b = wilson_interval(rung.completions, rung.attempts, confidence)
    if a is None or b is None or baseline.rate is None or rung.rate is None:
        return None
    p1, p2 = baseline.rate, rung.rate
    d = p1 - p2
    lower = d - math.sqrt((p1 - a[0]) ** 2 + (b[1] - p2) ** 2)
    upper = d + math.sqrt((a[1] - p1) ** 2 + (p2 - b[0]) ** 2)
    return lower, upper


def rung_holds(
    baseline: RungResult,
    rung: RungResult,
    tolerance_points: float = 3.0,
    *,
    min_attempts: int = DEFAULT_MIN_ATTEMPTS,
    confidence: float = DEFAULT_CONFIDENCE,
) -> bool | None:
    """True: the completion drop is within ``tolerance_points`` at ``confidence``; False: it is
    beyond; None: inconclusive (too few attempts, or the interval straddles the tolerance)."""
    if baseline.attempts < min_attempts or rung.attempts < min_attempts:
        return None
    iv = drop_interval(baseline, rung, confidence)
    if iv is None:
        return None
    lower, upper = (v * 100.0 for v in iv)
    if upper <= tolerance_points:
        return True
    if lower > tolerance_points:
        return False
    return None


class LadderVerdict(BaseModel):
    model_config = ConfigDict(frozen=True)

    highest_passing: frozenset[ObsChannel]
    next_rung: frozenset[ObsChannel] | None  # None when the ladder is complete or blocked
    blocked_by: ObsChannel | None  # the channel whose swap broke completion
    needs_data: bool


def evaluate_ladder(
    results: Sequence[RungResult],
    order: Sequence[ObsChannel] = LADDER_ORDER,
    tolerance_points: float = 3.0,
    *,
    min_attempts: int = DEFAULT_MIN_ATTEMPTS,
    confidence: float = DEFAULT_CONFIDENCE,
) -> LadderVerdict:
    """Walk the plan with the results so far and say where the ladder stands.

    An inconclusive rung (or a baseline below ``min_attempts``) returns ``needs_data`` with that
    rung as ``next_rung``: run more attempts there before climbing or blaming a channel.
    """
    plan = ladder_plan(order)
    by_set = {r.pixel_channels: r for r in results}
    baseline = by_set.get(plan[0])
    if baseline is None or baseline.rate is None or baseline.attempts < min_attempts:
        return LadderVerdict(highest_passing=frozenset(), next_rung=plan[0], blocked_by=None, needs_data=True)
    highest = plan[0]
    for i, rung in enumerate(plan[1:], start=1):
        r = by_set.get(rung)
        if r is None or r.rate is None:
            return LadderVerdict(highest_passing=highest, next_rung=rung, blocked_by=None, needs_data=True)
        verdict = rung_holds(baseline, r, tolerance_points, min_attempts=min_attempts, confidence=confidence)
        if verdict is None:
            return LadderVerdict(highest_passing=highest, next_rung=rung, blocked_by=None, needs_data=True)
        if not verdict:
            return LadderVerdict(highest_passing=highest, next_rung=None, blocked_by=order[i - 1], needs_data=False)
        highest = rung
    return LadderVerdict(highest_passing=highest, next_rung=None, blocked_by=None, needs_data=False)
