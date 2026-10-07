"""Count-exact camera bookkeeping: the exact float yaw (and pitch) from mouse counts plus F3 text.

Flag: OFF by default. Nothing imports this module unless ``EndgameConfig.precise_eye`` (or a
caller) opts in; see ``docs/BOT_ADVANTAGES.md`` item 1 and ``docs/DECISIONS.md``.

Why it works (1.16.1 client, read from the game's own behaviour)
    * One mouse count turns the camera by ``step = 0.15 * 8 * (s * 0.6f + 0.2f) ** 3`` degrees,
      where ``s`` is the ``mouseSensitivity`` option parsed as a 32-bit float and ``0.6f`` /
      ``0.2f`` are 32-bit constants widened to double (:func:`turn_step_deg`). The new yaw is
      ``(float)(yaw + counts * step)`` and the client never wraps it.
    * With ``s = 0.058765005`` (:data:`LATTICE_SENSITIVITY`) the step is ``1/64`` degree plus
      ``7e-11``. Every float32 sum of a 1/64-grid value and a whole number of steps rounds back
      onto the grid while ``|yaw| < 2**17`` (the float spacing there is at most 1/128), so the
      yaw is EXACTLY ``n / 64`` for an integer ``n``. A random walk of 200 000 batched turns
      stays on the grid to 1.2e-7 degree (the excess survives only for a moment near zero).
    * The F3 line prints ``String.format("%.1f", wrapDegrees(yaw))``: Java rounds the exact
      decimal value HALF_UP. Grid values have short exact decimal expansions, so the printed
      tenth is a known function of ``n`` (:func:`f3_tenths`), except at exact ties (``n/64``
      ending in ``...x5``, e.g. 0.25), which this module treats as either neighbour (an
      off-grid excess of 1e-7 could tip them).
    * F3+C prints the UNWRAPPED yaw with ``%.2f``; consecutive grid values are 0.0156 apart,
      so one F3+C reading identifies ``n`` exactly (:meth:`AxisLedger.observe_f3c`).

The ledger keeps the SET of grid indices (mod one full turn) consistent with everything seen:
turning by ``c`` counts shifts the set, an F3 reading intersects it with the indices that print
that tenth, a cursor re-lock (any screen, pause, inventory) widens it by ``relock_slack``
counts. :meth:`AxisLedger.plan_probe` picks the turn whose next F3 reading splits the set
best, so a cold start is exact after about four F3 reads (no F3+C, no boat). The pitch is
clamped by the client to [-90, 90], so turning past a limit makes it exact for free
(:meth:`AxisLedger.slam`).

What is NOT assumed: that one injected OS count is one game unit. ``units_per_count`` (default
1) must be validated per machine; the calibrated aim gain on the dev machine (6.6666666651
counts/degree at sensitivity 0.5, residual 4.5e-6 degree over 30 samples) is consistent with
1. A non-lattice sensitivity makes :func:`lattice_quantum` return None and the ledger refuses
to start (the caller falls back to the F3-aligned path).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Literal

import numpy as np

LATTICE_SENSITIVITY = 0.058765005
"""``mouseSensitivity`` whose per-count turn is 1/64 degree (plus 7e-11)."""
F32_0_6 = float(np.float32(0.6))
F32_0_2 = float(np.float32(0.2))
FLOAT_EXACT_LIMIT_DEG = 2.0**17
"""Below this |yaw| a float32 sum of grid values and 1/64-degree steps lands back on the grid."""
DEFAULT_RELOCK_SLACK = 1
"""Counts a cursor re-lock may add or swallow (the pixel body primes the re-lock with one count)."""

Axis = Literal["yaw", "pitch"]


def turn_step_deg(sensitivity: float) -> float:
    """Degrees turned per mouse count by the 1.16.1 client at this options value."""
    s = float(np.float32(sensitivity))
    f = s * F32_0_6 + F32_0_2
    return f * f * f * 8.0 * 0.15


def lattice_quantum(sensitivity: float | None, *, rel_tol: float = 1e-7, max_k: int = 12) -> float | None:
    """The dyadic grid ``2**-k`` the yaw stays on at this sensitivity, or None (no exact ledger)."""
    if sensitivity is None:
        return None
    step = turn_step_deg(sensitivity)
    for k in range(0, max_k + 1):
        q = 2.0**-k
        if abs(step - q) <= rel_tol * q:
            return q
    return None


@dataclass(frozen=True)
class LatticeReport:
    sensitivity: float
    step_deg: float
    quantum_deg: float | None
    counts_per_turn: int | None
    float_exact_limit_deg: float | None
    simulated_max_offgrid_deg: float | None


def lattice_report(sensitivity: float, *, walk_steps: int = 20000, seed: int = 0) -> LatticeReport:
    """Step, grid and a float32 random-walk check of grid exactness (batched turns of up to 300 counts)."""
    step = turn_step_deg(sensitivity)
    q = lattice_quantum(sensitivity)
    if q is None:
        return LatticeReport(sensitivity, step, None, None, None, None)
    rng = np.random.default_rng(seed)
    y = np.float32(0.0)
    n = 0
    worst = 0.0
    for c in rng.integers(-300, 301, size=walk_steps):
        y = np.float32(float(y) + int(c) * step)
        n += int(c)
        worst = max(worst, abs(float(y) - n * q))
    return LatticeReport(sensitivity, step, q, int(round(360.0 / q)), FLOAT_EXACT_LIMIT_DEG * (q * 64.0), worst)


# --- the game's text formatting ------------------------------------------------------------------------------


def java_fixed(value: float, digits: int) -> str:
    """``String.format(Locale.ROOT, "%.<digits>f", value)`` for a value whose shortest decimal
    repr is exact (all grid values are): HALF_UP on the decimal value, sign kept on -0.0."""
    q = Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return format(q, "f")


def mc_wrap_degrees_f32(yaw: float) -> float:
    """``MathHelper.wrapDegrees(float)``: result in [-180, 180), float32 arithmetic."""
    f = np.float32(yaw)
    g = np.float32(np.fmod(f, np.float32(360.0)))
    if g >= np.float32(180.0):
        g = np.float32(g - np.float32(360.0))
    if g < np.float32(-180.0):
        g = np.float32(g + np.float32(360.0))
    return float(g)


def parse_tenths(text: str | float) -> int:
    """F3 text ("-12.3", or the float perception parsed) -> integer tenths of a degree."""
    d = Decimal(str(text)) if not isinstance(text, Decimal) else text
    return int((d * 10).to_integral_value(rounding=ROUND_HALF_UP))


def parse_hundredths(text: str | float) -> int:
    d = Decimal(str(text))
    return int((d * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _round_half_up_set(num: np.ndarray, den: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For values ``num / den`` (integer arrays): (rounded HALF_UP, tie mask, the other tie neighbour)."""
    sign = np.where(num < 0, -1, 1)
    a = np.abs(num)
    base = a // den
    rem = a % den
    up = (2 * rem) > den
    tie = (2 * rem) == den
    main = sign * (base + np.where(up | tie, 1, 0))
    alt = sign * base
    return main, tie, alt


@dataclass(frozen=True)
class ProbePlan:
    counts: int
    worst_remaining: int
    groups: int


class AxisLedger:
    """Candidate set of exact grid indices for one camera axis.

    ``axis="yaw"``: indices modulo one full turn (``modulus`` = 360 / quantum), wrapped for F3
    like the game. ``axis="pitch"``: indices in [-90 / q, 90 / q], clamped on every turn.
    """

    def __init__(
        self,
        quantum_deg: float,
        *,
        axis: Axis = "yaw",
        units_per_count: int = 1,
        relock_slack: int = DEFAULT_RELOCK_SLACK,
        candidates: Iterable[int] | None = None,
    ) -> None:
        k = -math.log2(quantum_deg)
        if abs(k - round(k)) > 1e-12 or quantum_deg <= 0 or quantum_deg > 1:
            raise ValueError("quantum must be 2**-k degrees (use lattice_quantum)")
        if units_per_count < 1:
            raise ValueError("units_per_count must be a positive integer")
        self.q = float(quantum_deg)
        self.den = int(round(1.0 / self.q))
        self.axis: Axis = axis
        self.units_per_count = int(units_per_count)
        self.relock_slack = int(relock_slack)
        self.modulus = int(round(360.0 / self.q))
        self.limit = int(round(90.0 / self.q))
        if candidates is None:
            c = np.arange(self.modulus, dtype=np.int64) if axis == "yaw" else np.arange(-self.limit, self.limit + 1, dtype=np.int64)
        else:
            c = np.asarray(sorted(set(int(v) for v in candidates)), dtype=np.int64)
            c = self._norm(c)
        self._c = np.unique(c)
        self.unwrapped_hint: int | None = None  # exact unwrapped index after an F3+C read (for the float limit)
        self.history: list[tuple[str, object, int]] = []

    # -- state ----------------------------------------------------------------------------------------
    @classmethod
    def for_sensitivity(cls, sensitivity: float | None, **kw: object) -> "AxisLedger | None":
        q = lattice_quantum(sensitivity)
        return None if q is None else cls(q, **kw)  # type: ignore[arg-type]

    def _norm(self, c: np.ndarray) -> np.ndarray:
        if self.axis == "yaw":
            return np.mod(c, self.modulus)
        return np.clip(c, -self.limit, self.limit)

    @property
    def candidates(self) -> np.ndarray:
        return self._c.copy()

    @property
    def size(self) -> int:
        return int(self._c.size)

    @property
    def exact(self) -> bool:
        return self._c.size == 1

    @property
    def inconsistent(self) -> bool:
        """No index fits everything observed: a misread, a dropped count or a wrong sensitivity."""
        return self._c.size == 0

    def value_deg(self) -> float | None:
        """The exact angle (yaw in [-180, 180), pitch) when the set has one member."""
        if not self.exact:
            return None
        n = int(self._c[0])
        if self.axis == "yaw":
            v = n * self.q
            return v - 360.0 if v >= 180.0 else v
        return n * self.q

    def spread_deg(self) -> float:
        """Half-width of the candidate set (circular for yaw); 0 when exact; inf when empty."""
        if self._c.size == 0:
            return math.inf
        if self._c.size == 1:
            return 0.0
        if self.axis == "pitch":
            return 0.5 * float(self._c.max() - self._c.min()) * self.q
        s = np.sort(self._c)
        gaps = np.diff(np.append(s, s[0] + self.modulus))
        return 0.5 * float(self.modulus - gaps.max()) * self.q

    def center_deg(self) -> float | None:
        """Circular centre of the set (yaw) or midpoint (pitch); None when empty."""
        if self._c.size == 0:
            return None
        if self.axis == "pitch":
            return 0.5 * float(self._c.max() + self._c.min()) * self.q
        s = np.sort(self._c)
        gaps = np.diff(np.append(s, s[0] + self.modulus))
        i = int(np.argmax(gaps))
        start = int(s[(i + 1) % s.size])
        width = self.modulus - int(gaps[i])
        v = ((start + width / 2.0) % self.modulus) * self.q
        return v - 360.0 if v >= 180.0 else v

    # -- motion ---------------------------------------------------------------------------------------
    def turn(self, counts: int) -> None:
        """The body reported ``counts`` (positive = right / down) actually sent."""
        d = int(counts) * self.units_per_count
        self._c = np.unique(self._norm(self._c + d))
        if self.unwrapped_hint is not None and self.axis == "yaw":
            self.unwrapped_hint += d
        self.history.append(("turn", int(counts), self.size))

    def relock(self, slack: int | None = None) -> None:
        """A screen released and re-locked the cursor: the turn may be off by ``slack`` counts."""
        s = self.relock_slack if slack is None else int(slack)
        if s <= 0:
            return
        parts = [self._c + k * self.units_per_count for k in range(-s, s + 1)]
        self._c = np.unique(self._norm(np.concatenate(parts)))
        self.unwrapped_hint = None
        self.history.append(("relock", s, self.size))

    def slam(self, direction: int) -> int:
        """Pitch only: counts that push past the clamp from anywhere (``+1`` = down to +90).
        Call :meth:`turn` with the counts the body reports; the set then holds one value."""
        if self.axis != "pitch":
            raise ValueError("only the pitch axis is clamped")
        need = 2 * self.limit + 2 * self.relock_slack + 1
        return int(math.copysign(-(-need // self.units_per_count), direction))

    # -- observations ---------------------------------------------------------------------------------
    def _wrapped(self, c: np.ndarray) -> np.ndarray:
        if self.axis == "pitch":
            return c
        return np.where(c >= self.modulus // 2, c - self.modulus, c)

    def _tenths(self, c: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return _round_half_up_set(self._wrapped(c) * 10, self.den)

    def predicted_f3(self, index: int) -> tuple[str, ...]:
        """The F3 text(s) the game can print at grid index ``index`` (two at a tie)."""
        main, tie, alt = self._tenths(np.array([index], dtype=np.int64))
        out = [f"{Decimal(int(main[0])) / 10:.1f}"]
        if bool(tie[0]):
            out.append(f"{Decimal(int(alt[0])) / 10:.1f}")
        return tuple(out)

    def observe_f3(self, value: str | float) -> int:
        """Keep the indices that print ``value`` on the F3 facing line; returns the new size."""
        t = parse_tenths(value)
        main, tie, alt = self._tenths(self._c)
        keep = (main == t) | (tie & (alt == t))
        if self.axis == "yaw" and abs(t) == 1800:  # +-180.0 print the same direction
            keep |= (main == -t) | (tie & (alt == -t))
        self._c = self._c[keep]
        self.history.append(("f3", str(value), self.size))
        return self.size

    def observe_f3c(self, value: str | float) -> int:
        """Keep the indices whose UNWRAPPED value prints ``value`` with ``%.2f`` (F3+C)."""
        h = parse_hundredths(value)
        n0 = int(round(h / 100.0 / self.q))
        ns = np.arange(n0 - 3, n0 + 4, dtype=np.int64)
        main, tie, alt = _round_half_up_set(ns * 100, self.den)
        ok = ns[(main == h) | (tie & (alt == h))]
        allowed = self._norm(ok)
        self._c = np.intersect1d(self._c, allowed)
        if self.axis == "yaw" and ok.size == 1 and self._c.size == 1:
            self.unwrapped_hint = int(ok[0])
        self.history.append(("f3c", str(value), self.size))
        return self.size

    def observe_exact(self, value_deg: float) -> int:
        """An exactly known angle (validated spawn yaw, a boat's byte angle, a clamp)."""
        n = round(value_deg / self.q)
        if abs(n * self.q - value_deg) > 1e-9:
            raise ValueError(f"{value_deg} is not on the {self.q} grid")
        self._c = np.intersect1d(self._c, self._norm(np.array([n], dtype=np.int64)))
        self.history.append(("exact", float(value_deg), self.size))
        return self.size

    # -- probing --------------------------------------------------------------------------------------
    def plan_probe(self, max_counts: int = 16) -> ProbePlan:
        """The non-zero turn (counts, smallest first on ties) whose next F3 reading leaves the
        fewest candidates in the worst case (the +-180.0 texts count as one, as in
        :meth:`observe_f3`). ``counts == 0`` when the set is already exact or no turn within
        ``max_counts`` splits it."""
        if self._c.size <= 1:
            return ProbePlan(0, int(self._c.size), 1)
        best: ProbePlan | None = None
        merge = (lambda k: abs(k) if abs(k) == 1800 else k) if self.axis == "yaw" else (lambda k: k)  # noqa: E731 - as observe_f3
        for mag in range(1, max_counts + 1):
            for d in (mag, -mag):
                shifted = self._norm(self._c + d * self.units_per_count)
                main, tie, alt = self._tenths(shifted)
                groups: dict[int, int] = {}
                for m, t, a in zip(main.tolist(), tie.tolist(), alt.tolist()):
                    keys = {merge(m), merge(a)} if t else {merge(m)}
                    for k in keys:
                        groups[k] = groups.get(k, 0) + 1
                worst = max(groups.values())
                plan = ProbePlan(d, worst, len(groups))
                if best is None or worst < best.worst_remaining:
                    best = plan
        assert best is not None
        if best.worst_remaining >= self._c.size:
            return ProbePlan(0, int(self._c.size), 1)
        return best

    def float_safe(self) -> bool | None:
        """Whether the unwrapped yaw is known to be inside the float-exact range (None: unknown)."""
        if self.axis == "pitch":
            return True
        if self.unwrapped_hint is None:
            return None
        return abs(self.unwrapped_hint) * self.q < FLOAT_EXACT_LIMIT_DEG


__all__ = [
    "AxisLedger",
    "DEFAULT_RELOCK_SLACK",
    "FLOAT_EXACT_LIMIT_DEG",
    "LATTICE_SENSITIVITY",
    "LatticeReport",
    "ProbePlan",
    "java_fixed",
    "lattice_quantum",
    "lattice_report",
    "mc_wrap_degrees_f32",
    "parse_hundredths",
    "parse_tenths",
    "turn_step_deg",
]
