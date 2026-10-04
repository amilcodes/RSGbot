"""Small, dependency-free statistics used by every eval report.

Everything here is exact or closed-form so reports are reproducible without scipy:

* :func:`wilson_interval`: score interval for a binomial proportion (completion rates,
  TP rates, pass rates). Preferred over the normal approximation at n = 100 and rates
  near 0.9, where the Wald interval overshoots 1.
* :func:`binomial_two_sided_p`: exact two-sided binomial test (minimum-likelihood
  method), used to compare an observed death share with the MCSR prior share.
* :func:`fisher_exact_two_sided`: exact test on a 2x2 table, used to compare two
  ablation cells' completion counts.
* :func:`quantile` / :func:`median`: linear-interpolation quantiles (type 7, as numpy).
"""

import math
from typing import Iterable, Sequence

Z_95 = 1.959963984540054
"""Two-sided 95% standard-normal quantile."""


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


def rate(successes: int, n: int) -> float | None:
    """``successes / n`` or ``None`` when there is no denominator (never a fabricated 0)."""
    return None if n == 0 else successes / n


def quantile(values: Iterable[float], q: float) -> float | None:
    """Linear-interpolation quantile (numpy's default); ``None`` for no data."""
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be in [0, 1]")
    xs = sorted(float(v) for v in values)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def median(values: Iterable[float]) -> float | None:
    return quantile(values, 0.5)


def mean(values: Iterable[float]) -> float | None:
    xs = [float(v) for v in values]
    return None if not xs else sum(xs) / len(xs)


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
    """Exact two-sided binomial p-value: sum of outcomes no more likely than ``k``."""
    if n == 0:
        return None
    observed = binomial_pmf(k, n, p)
    eps = 1e-7 * observed
    total = sum(pr for pr in (binomial_pmf(i, n, p) for i in range(n + 1)) if pr <= observed + eps)
    return min(1.0, total)


def _hypergeom_pmf(a: int, row1: int, col1: int, n: int) -> float:
    return math.comb(col1, a) * math.comb(n - col1, row1 - a) / math.comb(n, row1)


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float | None:
    """Two-sided Fisher exact p-value for the table ``[[a, b], [c, d]]``.

    Rows are the two groups, columns success / failure. ``None`` for an empty table.
    """
    if min(a, b, c, d) < 0:
        raise ValueError("table counts must be non-negative")
    n = a + b + c + d
    if n == 0:
        return None
    row1, col1 = a + b, a + c
    lo, hi = max(0, row1 + col1 - n), min(row1, col1)
    observed = _hypergeom_pmf(a, row1, col1, n)
    eps = 1e-7 * observed
    total = sum(pr for pr in (_hypergeom_pmf(x, row1, col1, n) for x in range(lo, hi + 1)) if pr <= observed + eps)
    return min(1.0, total)


def min_successes_for_rate(rate_min: float, n: int) -> int:
    """Smallest integer ``k`` with ``k / n >= rate_min`` (robust to float noise)."""
    k = math.ceil(rate_min * n - 1e-9)
    return max(0, min(n, k))


def describe(values: Sequence[float]) -> dict[str, float | None]:
    """Median, mean, p10, p90, min and max of ``values`` (all ``None`` when empty)."""
    return {
        "n": float(len(values)),
        "median": median(values),
        "mean": mean(values),
        "p10": quantile(values, 0.1),
        "p90": quantile(values, 0.9),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
    }
