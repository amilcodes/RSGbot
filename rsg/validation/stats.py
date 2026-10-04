"""Dependency-free statistics for pass criteria (no scipy in the environment).

Everything is exact or closed form so a verdict can be recomputed from the stored samples:

* :func:`wilson_interval` -- score interval of a binomial proportion (pass rates).
* :func:`binomial_two_sided_p` -- exact two-sided binomial test (drop rates, perch odds).
* :func:`chi2_sf` / :func:`chi2_uniform` -- chi-square goodness of fit against a uniform
  distribution (fortress bearings by sector), with the survival function from the
  regularized incomplete gamma function.
* :func:`select_threshold` -- the smallest detector threshold meeting a true-positive floor
  and a false-positive ceiling (entity counter, V09).
* :func:`quantile`, :func:`median`, :func:`mean`, :func:`stdev`, :func:`spread`.

Statistical constants here (z for 95%, iteration limits) are statistics, not game numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

Z_95 = 1.959963984540054
"""Two-sided 95% standard-normal quantile."""


def mean(values: Iterable[float]) -> float | None:
    xs = [float(v) for v in values]
    return None if not xs else sum(xs) / len(xs)


def stdev(values: Iterable[float]) -> float | None:
    """Sample standard deviation (n - 1); ``None`` below two values."""
    xs = [float(v) for v in values]
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def quantile(values: Iterable[float], q: float) -> float | None:
    """Linear-interpolation quantile (numpy's default); ``None`` for no data."""
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be in [0, 1]")
    xs = sorted(float(v) for v in values)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def median(values: Iterable[float]) -> float | None:
    return quantile(values, 0.5)


def spread(values: Iterable[float]) -> float | None:
    """``max - min``; ``None`` for no data."""
    xs = [float(v) for v in values]
    return None if not xs else max(xs) - min(xs)


def describe(values: Sequence[float]) -> dict[str, float | int | None]:
    """n, mean, median, min, max, p10, p90 and sample stdev of ``values``."""
    xs = [float(v) for v in values]
    return {
        "n": len(xs),
        "mean": mean(xs),
        "median": median(xs),
        "min": min(xs) if xs else None,
        "max": max(xs) if xs else None,
        "p10": quantile(xs, 0.1),
        "p90": quantile(xs, 0.9),
        "stdev": stdev(xs),
    }


def round_to(value: float, step: float) -> float:
    """Round half away from zero to a multiple of ``step`` (e.g. 0.5 HP)."""
    if step <= 0:
        raise ValueError("step must be positive")
    q = abs(value) / step
    r = math.floor(q + 0.5) * step
    return math.copysign(r, value) if r else 0.0


# --- binomial ---------------------------------------------------------------------------------------------------


def wilson_interval(successes: int, n: int, z: float = Z_95) -> tuple[float, float] | None:
    """Wilson score interval for ``successes / n``; ``None`` when ``n == 0``."""
    if n < 0 or successes < 0 or successes > n:
        raise ValueError(f"invalid binomial counts {successes}/{n}")
    if n == 0:
        return None
    p = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def binomial_pmf(k: int, n: int, p: float) -> float:
    if k < 0 or k > n:
        return 0.0
    if p <= 0.0:
        return 1.0 if k == 0 else 0.0
    if p >= 1.0:
        return 1.0 if k == n else 0.0
    log = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) + k * math.log(p) + (n - k) * math.log1p(-p)
    return math.exp(log)


def binomial_two_sided_p(k: int, n: int, p: float) -> float | None:
    """Exact two-sided binomial p-value (sum of outcomes no more likely than ``k``)."""
    if n == 0:
        return None
    if not 0 <= k <= n:
        raise ValueError(f"invalid binomial counts {k}/{n}")
    observed = binomial_pmf(k, n, p)
    eps = 1e-7 * observed
    total = sum(pr for pr in (binomial_pmf(i, n, p) for i in range(n + 1)) if pr <= observed + eps)
    return min(1.0, total)


# --- chi-square -----------------------------------------------------------------------------------------------


def _gamma_p_series(a: float, x: float) -> float:
    term = 1.0 / a
    total = term
    ap = a
    for _ in range(10_000):
        ap += 1.0
        term *= x / ap
        total += term
        if abs(term) < abs(total) * 1e-15:
            break
    return total * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gamma_q_continued_fraction(a: float, x: float) -> float:
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 10_000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def regularized_gamma_q(a: float, x: float) -> float:
    """Upper regularized incomplete gamma ``Q(a, x)``."""
    if a <= 0:
        raise ValueError("a must be positive")
    if x <= 0:
        return 1.0
    if x < a + 1.0:
        return max(0.0, min(1.0, 1.0 - _gamma_p_series(a, x)))
    return max(0.0, min(1.0, _gamma_q_continued_fraction(a, x)))


def chi2_sf(stat: float, df: int) -> float:
    """Survival function ``P(X >= stat)`` of a chi-square distribution with ``df`` degrees of freedom."""
    if df < 1:
        raise ValueError("df must be >= 1")
    return regularized_gamma_q(df / 2.0, max(0.0, stat) / 2.0)


@dataclass(frozen=True)
class Chi2Result:
    statistic: float
    df: int
    p_value: float
    n: int


def chi2_uniform(counts: Sequence[int]) -> Chi2Result | None:
    """Goodness of fit of ``counts`` against equal expected counts; ``None`` without data."""
    k = len(counts)
    n = sum(int(c) for c in counts)
    if k < 2 or n == 0:
        return None
    if any(c < 0 for c in counts):
        raise ValueError("counts must be non-negative")
    expected = n / k
    stat = sum((c - expected) ** 2 / expected for c in counts)
    return Chi2Result(statistic=stat, df=k - 1, p_value=chi2_sf(stat, k - 1), n=n)


# --- detector thresholds --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ThresholdChoice:
    threshold: float
    tpr: float
    fpr: float
    positives: int
    negatives: int


def threshold_rates(present: Sequence[float], absent: Sequence[float], threshold: float) -> tuple[float | None, float | None]:
    """True- and false-positive rates of the rule ``signal >= threshold``."""
    tpr = None if not present else sum(1 for s in present if s >= threshold) / len(present)
    fpr = None if not absent else sum(1 for s in absent if s >= threshold) / len(absent)
    return tpr, fpr


def select_threshold(
    present: Sequence[float], absent: Sequence[float], *, tpr_min: float, fpr_max: float
) -> ThresholdChoice | None:
    """Best threshold for ``signal >= t`` meeting ``TPR >= tpr_min`` and ``FPR <= fpr_max``.

    Candidates are the observed signal values. Among feasible thresholds the one with the
    largest ``TPR - FPR`` (Youden's J) wins; ties go to the lower FPR, then the lower threshold.
    ``None`` when either class is empty or nothing is feasible.
    """
    if not present or not absent:
        return None
    best: ThresholdChoice | None = None
    for t in sorted({float(s) for s in (*present, *absent)}):
        tpr, fpr = threshold_rates(present, absent, t)
        assert tpr is not None and fpr is not None
        if tpr < tpr_min or fpr > fpr_max:
            continue
        cand = ThresholdChoice(threshold=t, tpr=tpr, fpr=fpr, positives=len(present), negatives=len(absent))
        if best is None:
            best = cand
            continue
        key_new = (tpr - fpr, -fpr, -t)
        key_old = (best.tpr - best.fpr, -best.fpr, -best.threshold)
        if key_new > key_old:
            best = cand
    return best
