"""Stronghold triangulation from eye-of-ender throws: the two-ray fix, its error model and a
clean-room Bayesian solver.

Conventions are those of :mod:`rsg.core.units` (F3 yaw: 0 = +Z south, 90 = -X west); a
throw from (x, z) with yaw t defines the ray (x - s sin t, z + s cos t), s >= 0.

* :func:`two_ray` is the safe-completion report's formula
  ``s = ((x2 - x1) cos t2 + (z2 - z1) sin t2) / sin(t2 - t1)``, target
  ``(x1 - s sin t1, z1 + s cos t1)``, snapped to the nearest ``(16i + 8, 16j + 8)``
  (the 1.16.1 eye target, fact ``eye.target_chunk_offset``).
* :func:`range_error` is the researchers' error model: the range error of a two-throw fix
  with perpendicular baseline b at distance D is about ``D^2 * sqrt(2) * sigma / b``
  (sigma in radians), so a 17.5-block sidestep at 0.3 degrees is ~420 blocks off at 1 km
  while a 300-block baseline is ~25.
* :class:`BayesianSolver` is written from the CONCEPTS in Ninjabrain's public write-up
  (triangulation.pdf): candidates are chunk eye-targets; the prior is the first stronghold
  ring (``stronghold.first_ring_count`` strongholds evenly spaced in angle, radius uniform in
  the ``stronghold.first_ring_radius`` band) times the probability that the candidate is
  the NEAREST stronghold to every throw position (the eye points at the nearest), counting
  the other first-ring strongholds and the second ring (``stronghold.second_ring_*``); the
  likelihood is a normal or von Mises angle error with an honest sigma, mixed with a small
  outlier probability (desync throws). No code from Ninjabrain Bot (GPL) was read or
  copied. The output is the posterior over chunk targets with top-k probabilities and
  per-throw angle residuals, plus :meth:`BayesianSolver.suggest_next_throw` for a
  ~300-block baseline across the bearing.

The band and biome snapping: the generator draws a PRE-snap radius and the biome search
then moves the start by up to ``stronghold.biome_snap_chunks`` per axis. The fact
``stronghold.first_ring_radius`` is CONFLICTING; its conservative value 1,280-2,816 is the
wiki's envelope, which already contains the snapping, so it is used as is. Only a band
that is the pre-snap generator band (a validated value, or ``band_includes_snap=False``)
is blurred by the snap; the snap is never counted twice.

Honest sigma: a throw's own ``sigma_deg`` (for example perception's alignment residual) can
only WIDEN the solver's error model, never narrow it below ``min_sigma_deg`` (default: the
solver's ``sigma_deg``), so an optimistic residual cannot make the posterior overconfident.

Sinking and rising eyes (``eye.sink_distance_blocks``) enter as likelihood factors: a
sinking eye means the target is within that distance of the throw position.
"""

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Literal, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import CalcResult, FactBase
from rsg.core.observation import EyeBehaviour, EyeThrow
from rsg.core.units import Vec3, wrap_degrees

from .base import FactReader, calculator

DEFAULT_SIGMA_DEG = 0.3
"""Default honest 1-sigma aim error of an aligned yaw (a modelling choice, not a game number)."""
MAX_THROW_SIGMA_DEG = 45.0
"""A throw whose angle error exceeds this carries no bearing information and is dropped."""
RING2_PHASES = 16
RING2_RADII = 8

LikelihoodKind = Literal["normal", "von_mises"]
PointLike = Vec3 | tuple[float, float]

SINK_MISMATCH = 1e-3
"""Likelihood factor for a candidate that contradicts an observed sinking/rising eye (allows a misread)."""


# --- geometry -------------------------------------------------------------------------------------------------------


def _xz(p: PointLike) -> tuple[float, float]:
    if isinstance(p, Vec3):
        return p.x, p.z
    x, z = p
    return float(x), float(z)


def eye_target_offset(reader: FactReader) -> tuple[int, int]:
    """Chunk-relative eye target from the fact base (``eye.target_chunk_offset``)."""
    off = reader.value("eye.target_chunk_offset")
    if not isinstance(off, (list, tuple)) or len(off) != 2:
        raise TypeError(f"eye.target_chunk_offset must be [x, z], got {off!r}")
    return int(off[0]), int(off[1])


def snap_to_chunk_target(x: float, z: float, offset: tuple[int, int]) -> tuple[tuple[int, int], tuple[float, float]]:
    """Nearest point of the form (16i + ox, 16j + oz); returns ((i, j), (x, z)).

    ``offset`` is the chunk-relative eye target; take it from the fact base with
    :func:`eye_target_offset` (it changed in 1.19, so it is never defaulted here).
    """
    ox, oz = offset
    i = round((x - ox) / 16.0)
    j = round((z - oz) / 16.0)
    return (int(i), int(j)), (16.0 * i + ox, 16.0 * j + oz)


@dataclass(frozen=True)
class TwoRayFix:
    """Intersection of two eye rays."""

    x: float
    z: float
    s1: float  # distance along ray 1 (positive = in front of the first throw)
    s2: float
    angle_between_deg: float
    valid: bool
    reason: str = ""
    chunk: tuple[int, int] | None = None
    target: tuple[float, float] | None = None


def two_ray(
    p1: PointLike,
    yaw1: float,
    p2: PointLike,
    yaw2: float,
    *,
    chunk_offset: tuple[int, int],
    min_angle_deg: float = 0.05,
) -> TwoRayFix:
    """Two-throw fix with the report formula, snapped to the nearest chunk eye-target.

    ``chunk_offset`` is required: pass :func:`eye_target_offset` of a :class:`FactReader`.

    ``valid`` is False when the rays are (nearly) parallel or the intersection lies behind
    either throw; the raw intersection is still returned when it exists.
    """
    x1, z1 = _xz(p1)
    x2, z2 = _xz(p2)
    t1, t2 = math.radians(yaw1), math.radians(yaw2)
    sin_d = math.sin(t2 - t1)
    angle = abs(wrap_degrees(yaw2 - yaw1))
    if abs(sin_d) < math.sin(math.radians(min_angle_deg)):
        return TwoRayFix(math.nan, math.nan, math.nan, math.nan, angle, False, "rays are parallel within the angle floor")
    s1 = ((x2 - x1) * math.cos(t2) + (z2 - z1) * math.sin(t2)) / sin_d
    s2 = ((x2 - x1) * math.cos(t1) + (z2 - z1) * math.sin(t1)) / sin_d
    x = x1 - s1 * math.sin(t1)
    z = z1 + s1 * math.cos(t1)
    chunk, target = snap_to_chunk_target(x, z, chunk_offset)
    if s1 <= 0 or s2 <= 0:
        return TwoRayFix(x, z, s1, s2, angle, False, "intersection lies behind a throw", chunk, target)
    return TwoRayFix(x, z, s1, s2, angle, True, "", chunk, target)


def range_error(aim_error_deg: float, baseline: float, distance: float) -> float:
    """Approximate range error (blocks) of a two-throw fix: D^2 * sqrt(2) * sigma / b."""
    if baseline <= 0:
        raise ValueError("baseline must be positive")
    return distance**2 * math.sqrt(2.0) * math.radians(aim_error_deg) / baseline


def cross_track_error(aim_error_deg: float, distance: float) -> float:
    """Sideways error (blocks) of one bearing at ``distance``: D * sigma."""
    return distance * math.radians(aim_error_deg)


def yaw_from(x: float | np.ndarray, z: float | np.ndarray, tx: float | np.ndarray, tz: float | np.ndarray) -> np.ndarray:
    """F3 yaw (degrees) from (x, z) toward (tx, tz); vectorised."""
    return np.degrees(np.arctan2(-(np.asarray(tx) - x), np.asarray(tz) - z))


def _wrap_deg_array(a: np.ndarray) -> np.ndarray:
    return (a + 180.0) % 360.0 - 180.0


# --- observations ---------------------------------------------------------------------------------------------------


class ThrowObservation(BaseModel):
    """One eye throw: F3 position and the yaw after aligning the crosshair on the hovering eye."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    x: float = Field(description="F3 X at the throw.")
    z: float = Field(description="F3 Z at the throw.")
    yaw: float = Field(ge=-360.0, le=360.0, description="F3 yaw (degrees) aligned on the eye.")
    sigma_deg: float | None = Field(
        default=None,
        gt=0.0,
        le=MAX_THROW_SIGMA_DEG,
        description="Per-throw angle error (degrees, 1 sigma). It can only widen the solver's sigma, never narrow it.",
    )
    behaviour: Literal["rising", "sinking", "unknown"] = Field(default="unknown", description="Whether the eye rose or sank.")

    @classmethod
    def from_eye_throw(
        cls,
        throw: EyeThrow,
        *,
        base_sigma_deg: float = DEFAULT_SIGMA_DEG,
        min_sigma_deg: float | None = None,
    ) -> "ThrowObservation | None":
        """Convert a perception :class:`EyeThrow`; None when the throw is unusable.

        ``EyeThrow.alignment_error_deg`` is an estimated alignment RESIDUAL, not a calibrated
        total error, so it is added in quadrature to ``base_sigma_deg`` (the honest aim and
        F3 error) instead of replacing it; ``min_sigma_deg`` floors the result. Without a
        residual the throw carries no sigma and the solver uses its own. Unusable (None):
        unknown position or facing, a non-finite or negative residual, or a total error
        above ``MAX_THROW_SIGMA_DEG``. The solver additionally never uses less than its own
        ``min_sigma_deg``.
        """
        if throw.thrown_from is None or throw.aligned_facing is None:
            return None
        if base_sigma_deg < 0:
            raise ValueError("base_sigma_deg must be >= 0")
        sigma: float | None = None
        residual = throw.alignment_error_deg
        if residual is not None:
            if not math.isfinite(residual) or residual < 0:
                return None
            sigma = math.hypot(base_sigma_deg, residual)
            if min_sigma_deg is not None:
                sigma = max(sigma, min_sigma_deg)
            if sigma > MAX_THROW_SIGMA_DEG:
                return None
            if sigma <= 0:
                sigma = None
        behaviour = {EyeBehaviour.RISING: "rising", EyeBehaviour.SINKING: "sinking"}.get(throw.behaviour, "unknown")
        return cls(
            x=throw.thrown_from.x,
            z=throw.thrown_from.z,
            yaw=throw.aligned_facing.yaw,
            sigma_deg=sigma,
            behaviour=behaviour,  # type: ignore[arg-type]
        )


class StrongholdCandidate(BaseModel):
    model_config = ConfigDict(frozen=True)

    chunk: tuple[int, int]
    target: tuple[float, float]  # eye target (chunk-relative 8, 8 in 1.16.1)
    staircase: tuple[float, float]  # starter staircase centre block
    dig_at: tuple[float, float]  # dig spot beside the staircase
    probability: float
    distance: float  # from the last throw
    residuals_deg: tuple[float, ...]  # measured minus predicted yaw, per throw


class StrongholdPosterior(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidates: tuple[StrongholdCandidate, ...]
    map_probability: float
    expected_target: tuple[float, float]
    spread_blocks: float  # posterior RMS distance from the expected target
    expected_distance: float  # from the last throw
    throws_used: int
    sigma_deg: float
    likelihood: LikelihoodKind
    outlier_prob: float
    warnings: tuple[str, ...] = ()
    min_sigma_deg: float = 0.0  # floor applied to every throw's sigma
    band: tuple[float, float] = (0.0, 0.0)  # first-ring radius band used for the prior
    snap_blur: float = 0.0  # biome-snap blur applied to the band (0 when the band already contains it)
    ring2_safe_radius: float = 0.0  # beyond this distance from the origin a second-ring stronghold can be the nearest
    dropped_mass_bound: float = 0.0  # upper bound on prior mass skipped by max_prior_candidates (0 = exact)


class NextThrowSuggestion(BaseModel):
    model_config = ConfigDict(frozen=True)

    recommendation: Literal["throw_across_bearing", "go_confirm"]
    point: tuple[float, float]
    walk_yaw: float
    walk_distance: float
    bearing_to_estimate: float
    discriminability: float  # predicted-bearing spread over sigma at the suggested point
    alternatives: tuple[dict[str, float], ...] = ()


# --- solver ---------------------------------------------------------------------------------------------------------


def _log_i0(k: np.ndarray) -> np.ndarray:
    k = np.asarray(k, dtype=float)
    small = k < 50.0
    out = np.empty_like(k)
    out[small] = np.log(np.i0(k[small]))
    kb = k[~small]
    out[~small] = kb - 0.5 * np.log(2.0 * np.pi * kb) + np.log1p(1.0 / (8.0 * kb) + 9.0 / (128.0 * kb * kb))
    return out


@lru_cache(maxsize=8)
def _candidate_grid(r_lo: float, r_hi: float, ox: int, oz: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Chunk indices (i, j) and eye targets (x, z) whose target radius lies in [r_lo, r_hi]."""
    n = int(math.ceil((r_hi + 16.0) / 16.0))
    idx = np.arange(-n, n + 1)
    ii, jj = np.meshgrid(idx, idx, indexing="ij")
    x = 16.0 * ii + ox
    z = 16.0 * jj + oz
    r = np.hypot(x, z)
    m = (r >= r_lo) & (r <= r_hi)
    return ii[m].astype(np.int64), jj[m].astype(np.int64), x[m], z[m]


def ring2_safe_radius(ring1: tuple[float, float], count1: int, ring2_inner: float, count2: int) -> float:
    """Smallest distance from the origin at which a second-ring stronghold CAN be nearer than
    every first-ring one (worst case: the nearest first-ring stronghold is half a spacing off
    the throw's direction at its best radius, a second-ring one is in line at the inner radius)."""
    half1 = math.pi / max(count1, 1)  # worst angular offset to the nearest ring-1 stronghold

    def d1(rr: float) -> float:
        best = min(max(rr * math.cos(half1), ring1[0]), ring1[1])  # closest radius along that ray
        return math.sqrt(rr * rr + best * best - 2.0 * rr * best * math.cos(half1))

    del count2  # the in-line case is the worst for any ring-2 count
    lo, hi = 0.0, ring2_inner
    if ring2_inner - hi >= d1(hi):  # pragma: no cover - only for a degenerate band
        return ring2_inner
    for _ in range(60):
        mid = (lo + hi) / 2.0
        if ring2_inner - mid < d1(mid):
            hi = mid
        else:
            lo = mid
    return hi


class BayesianSolver:
    """Posterior over the stronghold chunk the eyes point at, from any number of throws.

    Parameters
    ----------
    sigma_deg:
        Honest standard deviation of the aligned yaw (calibrate it; an imprecise aimer is
        likely 0.1-0.5 degrees, F3 text alone has a ~0.05 floor). Setting it too low makes
        the solver overconfident.
    likelihood:
        ``normal`` or ``von_mises`` angle error.
    outlier_prob:
        Probability that a throw is garbage (moved while throwing, misread F3); such a
        throw is explained by a uniform bearing instead of breaking the fix.
    min_sigma_deg:
        Floor on every throw's sigma (default: ``sigma_deg``). A per-throw ``sigma_deg``
        larger than this widens that throw's likelihood; a smaller one is raised to it.
        Lower it only with a calibrated per-throw error model.
    band_includes_snap:
        Whether the ``stronghold.first_ring_radius`` band already contains the biome-snap
        displacement. ``None`` decides from the fact: its conservative value (the wiki
        envelope) does; a validated value (the generator band, V19) does not and is blurred.
    other_radius_samples:
        Radius quantiles used to integrate the "candidate is the nearest stronghold" factor.
    max_prior_candidates:
        Optional cap on candidates visited by the nearest-stronghold factor (default: all,
        which keeps the result exact to 1e-9 of the mass). When a cap cuts the search
        short, the bound on the skipped mass is reported as a warning.
    """

    def __init__(
        self,
        facts: FactBase,
        *,
        sigma_deg: float = DEFAULT_SIGMA_DEG,
        likelihood: LikelihoodKind = "normal",
        outlier_prob: float = 0.01,
        min_sigma_deg: float | None = None,
        band_includes_snap: bool | None = None,
        other_radius_samples: int = 32,
        max_prior_candidates: int | None = None,
    ) -> None:
        if sigma_deg <= 0:
            raise ValueError("sigma_deg must be positive")
        if not 0.0 <= outlier_prob < 1.0:
            raise ValueError("outlier_prob must be in [0, 1)")
        if min_sigma_deg is not None and min_sigma_deg <= 0:
            raise ValueError("min_sigma_deg must be positive")
        self.reader = FactReader(facts)
        r = self.reader
        self.sigma_deg = float(sigma_deg)
        self.min_sigma_deg = float(min_sigma_deg) if min_sigma_deg is not None else self.sigma_deg
        self.likelihood: LikelihoodKind = likelihood
        self.outlier_prob = float(outlier_prob)
        band = r.lookup("stronghold.first_ring_radius")
        self.r0, self.r1 = r.pair("stronghold.first_ring_radius")
        self.band_includes_snap = band.used_conservative if band_includes_snap is None else bool(band_includes_snap)
        self.count = int(r.num("stronghold.first_ring_count"))
        self.offset = eye_target_offset(r)
        sc = r.mapping("stronghold.staircase_chunk_offset")
        self.staircase = (int(sc["staircase"][0]), int(sc["staircase"][1]))
        self.dig_at = (int(sc["dig_at"][0]), int(sc["dig_at"][1]))
        self.sink_distance = r.num("eye.sink_distance_blocks")
        self.snap = 0.0 if self.band_includes_snap else r.pending_num("stronghold.biome_snap_chunks") * 16.0
        self.r2_lo, self.r2_hi = (float(v) for v in r.pending("stronghold.second_ring_radius"))  # type: ignore[union-attr]
        self.count2 = int(r.pending_num("stronghold.second_ring_count"))
        self.ring2_safe = ring2_safe_radius((self.r0 - self.snap, self.r1 + self.snap), self.count, self.r2_lo, self.count2)
        self.max_prior_candidates = None if max_prior_candidates is None else int(max_prior_candidates)
        reach = self.snap * math.sqrt(2.0)
        self._ci, self._cj, self._cx, self._cz = _candidate_grid(max(0.0, self.r0 - reach), self.r1 + reach, *self.offset)
        self._radial_log = np.log(np.maximum(self._radial_density(np.hypot(self._cx, self._cz)), 1e-300))
        self._other_r = self._radial_quantiles(int(other_radius_samples))
        k2 = (np.arange(RING2_RADII) + 0.5) / RING2_RADII
        self._ring2_r = self.r2_lo + k2 * (self.r2_hi - self.r2_lo)
        self._ring2_phase = (np.arange(RING2_PHASES) + 0.5) / RING2_PHASES * 2.0 * math.pi / max(self.count2, 1)

    # -- prior ----------------------------------------------------------------------------------------
    def _radial_density(self, r: np.ndarray) -> np.ndarray:
        """Areal prior density (up to a constant): uniform band blurred by +-snap, divided by r."""
        m = max(self.snap, 1e-9)
        overlap = np.clip(np.minimum(r + m, self.r1) - np.maximum(r - m, self.r0), 0.0, None)
        return overlap / (2.0 * m * (self.r1 - self.r0)) / np.maximum(r, 1.0)

    def _radial_quantiles(self, k: int) -> np.ndarray:
        grid = np.linspace(max(0.0, self.r0 - self.snap), self.r1 + self.snap, 4001)
        m = max(self.snap, 1e-9)
        dens = np.clip(np.minimum(grid + m, self.r1) - np.maximum(grid - m, self.r0), 0.0, None)
        cdf = np.cumsum(dens)
        cdf /= cdf[-1]
        return np.interp((np.arange(k) + 0.5) / k, cdf, grid)

    def _nearest_factor(self, cx: np.ndarray, cz: np.ndarray, px: np.ndarray, pz: np.ndarray) -> np.ndarray:
        """P(every other stronghold, first and second ring, is farther than the candidate from every throw)."""
        theta = np.arctan2(cz, cx)
        d_cand = np.hypot(cx[:, None] - px[None, :], cz[:, None] - pz[None, :])  # (M, T)
        factor = np.ones(cx.shape[0])
        for k in range(1, self.count):
            ang = theta + 2.0 * math.pi * k / self.count
            ox = np.cos(ang)[:, None] * self._other_r[None, :]  # (M, K)
            oz = np.sin(ang)[:, None] * self._other_r[None, :]
            ok = np.ones(ox.shape, dtype=bool)
            for t in range(px.shape[0]):
                d_other = np.hypot(ox - px[t], oz - pz[t])
                ok &= d_other > d_cand[:, t : t + 1]
            factor *= ok.mean(axis=1)
        return factor * self._ring2_factor(d_cand, px, pz)

    def _ring2_factor(self, d_cand: np.ndarray, px: np.ndarray, pz: np.ndarray) -> np.ndarray:
        """P(no second-ring stronghold is nearer to any throw than the candidate).

        The ring's phase is uniform and independent of the first ring; each stronghold's
        radius is uniform in the band. Exactly 1 when no ring-2 point can be that near.
        """
        factor = np.ones(d_cand.shape[0])
        if self.count2 <= 0:
            return factor
        closest = np.maximum(self.r2_lo - np.hypot(px, pz), 0.0)  # (T,) nearest possible ring-2 distance
        need = np.nonzero((d_cand >= closest[None, :]).any(axis=1))[0]
        if need.size == 0:
            return factor
        ang = self._ring2_phase[:, None] + 2.0 * math.pi * np.arange(self.count2)[None, :] / self.count2  # (P, n2)
        sx = np.cos(ang)[:, :, None] * self._ring2_r[None, None, :]  # (P, n2, R)
        sz = np.sin(ang)[:, :, None] * self._ring2_r[None, None, :]
        d_ring = np.stack([np.hypot(sx - px[t], sz - pz[t]) for t in range(px.shape[0])], axis=-1)  # (P, n2, R, T)
        for start in range(0, need.size, 2048):
            sub = need[start : start + 2048]
            ok = (d_ring[None, ...] > d_cand[sub][:, None, None, None, :]).all(axis=-1)  # (S, P, n2, R)
            factor[sub] = ok.mean(axis=3).prod(axis=2).mean(axis=1)
        return factor

    # -- likelihood -----------------------------------------------------------------------------------
    def _log_angle_lik(self, err_deg: np.ndarray, sigma_deg: float) -> np.ndarray:
        e = np.radians(err_deg)
        s = math.radians(sigma_deg)
        if self.likelihood == "normal":
            base = -0.5 * (e / s) ** 2 - math.log(s * math.sqrt(2.0 * math.pi))
        else:
            kappa = 1.0 / (s * s)
            base = kappa * np.cos(e) - math.log(2.0 * math.pi) - _log_i0(np.array([kappa]))[0]
        if self.outlier_prob <= 0.0:
            return base
        return np.logaddexp(math.log1p(-self.outlier_prob) + base, math.log(self.outlier_prob / (2.0 * math.pi)))

    def effective_sigma(self, throw: ThrowObservation) -> float:
        """The sigma used for ``throw``: its own if larger, never below ``min_sigma_deg``."""
        return max(throw.sigma_deg or self.sigma_deg, self.min_sigma_deg)

    # -- posterior ------------------------------------------------------------------------------------
    def _apply_nearest_factor(self, logpost: np.ndarray, px: np.ndarray, pz: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
        """Multiply in the (expensive) nearest-stronghold factor, best candidates first.

        The factor is at most 1, so ``exp(logpost)`` bounds what any unvisited candidate can
        add. Blocks of candidates are processed in decreasing ``logpost`` until the bound on
        the remaining mass is below 1e-9 of the mass collected (branch and bound); this keeps
        the result exact to that tolerance even when the most likely chunks are ruled out by
        the nearest-stronghold condition. Returns the kept candidates, their log posterior
        and the bound on the skipped mass relative to the kept mass (0 unless a
        ``max_prior_candidates`` cap stopped the search first).
        """
        order = np.argsort(-logpost)
        lp = logpost[order]
        w = np.exp(lp - lp[0])
        tail = np.append(np.cumsum(w[::-1])[::-1], 0.0)
        n = order.size if self.max_prior_candidates is None else min(order.size, self.max_prior_candidates)
        idx_parts: list[np.ndarray] = []
        lp_parts: list[np.ndarray] = []
        acc = 0.0
        i, block = 0, 1024
        while i < n:
            j = min(i + block, n)
            idx = order[i:j]
            near = self._nearest_factor(self._cx[idx], self._cz[idx], px, pz)
            acc += float((w[i:j] * near).sum())
            keep = near > 0.0
            idx_parts.append(idx[keep])
            lp_parts.append(lp[i:j][keep] + np.log(near[keep]))
            i = j
            if acc > 0.0 and tail[i] < 1e-9 * acc:
                break
            block *= 2
        if acc <= 0.0:
            raise ValueError(
                "no first-ring candidate can be the stronghold these throws point at; throws beyond about "
                f"{self.ring2_safe:.0f} blocks from the origin may point at a second-ring stronghold, which this solver does not model"
            )
        dropped = float(tail[i] / acc) if i < order.size and tail[i] >= 1e-9 * acc else 0.0
        return np.concatenate(idx_parts), np.concatenate(lp_parts), dropped

    def posterior(self, throws: Sequence[ThrowObservation], *, top_k: int = 5) -> StrongholdPosterior:
        if not throws:
            raise ValueError("at least one throw is required")
        px = np.array([t.x for t in throws], dtype=float)
        pz = np.array([t.z for t in throws], dtype=float)
        cx, cz = self._cx, self._cz
        loglik = np.zeros(cx.shape[0])
        residuals = np.zeros((cx.shape[0], len(throws)))
        for k, t in enumerate(throws):
            pred = yaw_from(t.x, t.z, cx, cz)
            err = _wrap_deg_array(wrap_degrees(t.yaw) - pred)
            residuals[:, k] = err
            loglik += self._log_angle_lik(err, self.effective_sigma(t))
            if t.behaviour != "unknown":
                inside = np.hypot(cx - t.x, cz - t.z) <= self.sink_distance
                agree = inside if t.behaviour == "sinking" else ~inside
                loglik += np.where(agree, 0.0, math.log(SINK_MISMATCH))
        logpost = loglik + self._radial_log
        sel, lpost, dropped = self._apply_nearest_factor(logpost, px, pz)
        p = np.exp(lpost - np.max(lpost))
        p /= p.sum()
        ranked = np.argsort(-p)
        last_x, last_z = throws[-1].x, throws[-1].z
        ex = float((p * cx[sel]).sum())
        ez = float((p * cz[sel]).sum())
        spread = float(math.sqrt(max(0.0, (p * ((cx[sel] - ex) ** 2 + (cz[sel] - ez) ** 2)).sum())))
        dist_all = np.hypot(cx[sel] - last_x, cz[sel] - last_z)
        cands = []
        for idx in ranked[:top_k]:
            g = sel[idx]
            i, j = int(self._ci[g]), int(self._cj[g])
            cands.append(
                StrongholdCandidate(
                    chunk=(i, j),
                    target=(float(cx[g]), float(cz[g])),
                    staircase=(16.0 * i + self.staircase[0], 16.0 * j + self.staircase[1]),
                    dig_at=(16.0 * i + self.dig_at[0], 16.0 * j + self.dig_at[1]),
                    probability=float(p[idx]),
                    distance=float(dist_all[idx]),
                    residuals_deg=tuple(round(float(x), 4) for x in residuals[g]),
                )
            )
        warnings = []
        best = cands[0]
        for k, (res, t) in enumerate(zip(best.residuals_deg, throws)):
            if abs(res) > 3.0 * self.effective_sigma(t):
                warnings.append(f"throw {k} is {res:+.2f} deg off the best candidate (> 3 sigma): re-measure it")
        for k, t in enumerate(throws):
            radius = math.hypot(t.x, t.z)
            if radius > self.ring2_safe:
                warnings.append(
                    f"throw {k} is {radius:.0f} blocks from the origin, beyond {self.ring2_safe:.0f}: a second-ring "
                    "stronghold may be the nearest, and this first-ring posterior does not cover that case; "
                    "throw again nearer the first ring"
                )
        if len(throws) == 1:
            warnings.append("one throw gives a bearing, not a range: walk ~300 blocks across the bearing and throw again")
        if dropped > 0.0:
            warnings.append(f"candidate cap reached: up to {dropped:.2e} of the prior mass was skipped (raise max_prior_candidates)")
        return StrongholdPosterior(
            candidates=tuple(cands),
            map_probability=best.probability,
            expected_target=(ex, ez),
            spread_blocks=spread,
            expected_distance=float((p * dist_all).sum()),
            throws_used=len(throws),
            sigma_deg=self.sigma_deg,
            likelihood=self.likelihood,
            outlier_prob=self.outlier_prob,
            warnings=tuple(warnings),
            min_sigma_deg=self.min_sigma_deg,
            band=(self.r0, self.r1),
            snap_blur=self.snap,
            ring2_safe_radius=self.ring2_safe,
            dropped_mass_bound=dropped,
        )

    def suggest_next_throw(
        self,
        throws: Sequence[ThrowObservation],
        *,
        baseline: float = 300.0,
        confident_at: float = 0.95,
        posterior: StrongholdPosterior | None = None,
    ) -> NextThrowSuggestion:
        """Where to throw next: about ``baseline`` blocks across the bearing, choosing the side
        and angle that best separates the remaining candidates; or go confirm when confident."""
        post = posterior or self.posterior(throws, top_k=200)
        last = throws[-1]
        ex, ez = post.expected_target
        bearing = float(wrap_degrees(float(yaw_from(last.x, last.z, ex, ez))))
        if post.map_probability >= confident_at:
            tx, tz = post.candidates[0].target
            d = math.hypot(tx - last.x, tz - last.z)
            return NextThrowSuggestion(
                recommendation="go_confirm",
                point=(tx, tz),
                walk_yaw=float(wrap_degrees(float(yaw_from(last.x, last.z, tx, tz)))) if d > 0 else bearing,
                walk_distance=d,
                bearing_to_estimate=bearing,
                discriminability=0.0,
            )
        cands = post.candidates
        w = np.array([c.probability for c in cands])
        w = w / w.sum()
        tx = np.array([c.target[0] for c in cands])
        tz = np.array([c.target[1] for c in cands])
        mid = (self.r0 + self.r1) / 2.0
        options = []
        for turn in (90.0, -90.0, 60.0, -60.0):
            yaw = wrap_degrees(bearing + turn)
            dx, dz = -math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
            qx, qz = last.x + baseline * dx, last.z + baseline * dz
            pred = yaw_from(qx, qz, tx, tz)
            centre = math.degrees(math.atan2((w * np.sin(np.radians(pred))).sum(), (w * np.cos(np.radians(pred))).sum()))
            spread = math.sqrt(float((w * _wrap_deg_array(pred - centre) ** 2).sum()))
            options.append(
                {
                    "x": qx,
                    "z": qz,
                    "walk_yaw": float(yaw),
                    "discriminability": spread / self.sigma_deg,
                    "ring_offset": abs(math.hypot(qx, qz) - mid),
                }
            )
        options.sort(key=lambda o: (-round(o["discriminability"], 1), o["ring_offset"]))
        best = options[0]
        return NextThrowSuggestion(
            recommendation="throw_across_bearing",
            point=(best["x"], best["z"]),
            walk_yaw=best["walk_yaw"],
            walk_distance=baseline,
            bearing_to_estimate=bearing,
            discriminability=best["discriminability"],
            alternatives=tuple(options[1:]),
        )


# --- calculators (strategist tools) ---------------------------------------------------------------------------------

ThrowsArg = Annotated[list[ThrowObservation], Field(min_length=1, max_length=32, description="Eye throws, oldest first.")]
SigmaArg = Annotated[float, Field(gt=0.0, le=10.0, description="Honest aim error (degrees, 1 sigma) of the aligned yaw.")]
LikArg = Annotated[LikelihoodKind, Field(description="Angle error model.")]
OutlierArg = Annotated[float, Field(ge=0.0, lt=0.5, description="Probability that any one throw is garbage.")]


@calculator(
    "triangulation_two_ray",
    "Intersect two eye-of-ender throws (F3 position + aligned yaw each) with the report's two-ray formula and snap to "
    "the 1.16.1 chunk eye-target; returns the staircase and dig coordinates. Prefer triangulate_stronghold.",
)
def triangulation_two_ray(
    facts: FactBase,
    *,
    x1: Annotated[float, Field(description="First throw F3 X.")],
    z1: Annotated[float, Field(description="First throw F3 Z.")],
    yaw1: Annotated[float, Field(description="First throw yaw (degrees).")],
    x2: Annotated[float, Field(description="Second throw F3 X.")],
    z2: Annotated[float, Field(description="Second throw F3 Z.")],
    yaw2: Annotated[float, Field(description="Second throw yaw (degrees).")],
) -> CalcResult:
    r = FactReader(facts)
    sc = r.mapping("stronghold.staircase_chunk_offset")
    fix = two_ray((x1, z1), yaw1, (x2, z2), yaw2, chunk_offset=eye_target_offset(r))
    value: dict[str, object] = {
        "valid": fix.valid,
        "reason": fix.reason,
        "intersection": None if math.isnan(fix.x) else [fix.x, fix.z],
        "distance_from_first": None if math.isnan(fix.s1) else fix.s1,
        "distance_from_second": None if math.isnan(fix.s2) else fix.s2,
        "angle_between_deg": fix.angle_between_deg,
    }
    if fix.chunk is not None and fix.target is not None:
        i, j = fix.chunk
        value.update(
            chunk=list(fix.chunk),
            target=list(fix.target),
            staircase=[16 * i + int(sc["staircase"][0]), 16 * j + int(sc["staircase"][1])],
            dig_at=[16 * i + int(sc["dig_at"][0]), 16 * j + int(sc["dig_at"][1])],
        )
    return r.result(value, "closed_form", notes="confirm with a sinking eye before digging")


@calculator(
    "triangulation_range_error",
    "Expected error of a two-throw fix: range error D^2*sqrt(2)*sigma/baseline and cross-track error D*sigma, for an "
    "aim error (degrees), a baseline and a distance (both blocks). Shows why long baselines beat precise aim.",
)
def triangulation_range_error(
    facts: FactBase,
    *,
    aim_error_deg: Annotated[float, Field(gt=0.0, le=10.0, description="Aim error, degrees (1 sigma).")],
    baseline: Annotated[float, Field(gt=0.0, le=5000.0, description="Perpendicular distance between throws.")],
    distance: Annotated[float, Field(gt=0.0, le=20000.0, description="Distance to the stronghold.")],
) -> CalcResult:
    r = FactReader(facts)
    value = {
        "range_error": range_error(aim_error_deg, baseline, distance),
        "cross_track_error": cross_track_error(aim_error_deg, distance),
        "aim_error_deg": aim_error_deg,
        "baseline": baseline,
        "distance": distance,
    }
    return r.result(value, "closed_form")


@calculator(
    "triangulate_stronghold",
    "Bayesian stronghold estimate from any number of eye throws (F3 x, z and aligned yaw; optional sinking/rising): "
    "posterior over 1.16.1 chunk eye-targets with top-k probabilities, staircase and dig coordinates, distance and "
    "per-throw residuals. Set sigma_deg honestly; a low value makes it overconfident. Per-throw sigmas can only widen it.",
)
def triangulate_stronghold(
    facts: FactBase,
    *,
    throws: ThrowsArg,
    sigma_deg: SigmaArg = DEFAULT_SIGMA_DEG,
    likelihood: LikArg = "normal",
    outlier_prob: OutlierArg = 0.01,
    top_k: Annotated[int, Field(ge=1, le=50, description="Candidates to return.")] = 5,
) -> CalcResult:
    solver = BayesianSolver(facts, sigma_deg=sigma_deg, likelihood=likelihood, outlier_prob=outlier_prob)
    post = solver.posterior(throws, top_k=top_k)
    return solver.reader.result(post, "bayesian", notes=_solver_notes(solver, post))


def _solver_notes(solver: BayesianSolver, post: StrongholdPosterior) -> list[str]:
    notes = ["clean-room ring prior x nearest-stronghold factor (first and second ring) x angle likelihood"]
    if solver.band_includes_snap:
        notes.append("first-ring band used as given (it already contains biome snapping; no extra blur)")
    else:
        notes.append(f"first-ring band blurred by the biome snap (+-{solver.snap:.0f} blocks)")
    notes.extend(f"WARNING: {w}" for w in post.warnings)
    return notes


@calculator(
    "suggest_next_throw",
    "Where to throw the next eye: a point about 'baseline' blocks across the current bearing that best separates the "
    "remaining stronghold candidates, or 'go_confirm' at the best chunk once the estimate is confident.",
)
def suggest_next_throw(
    facts: FactBase,
    *,
    throws: ThrowsArg,
    sigma_deg: SigmaArg = DEFAULT_SIGMA_DEG,
    baseline: Annotated[float, Field(gt=10.0, le=2000.0, description="Walk distance across the bearing.")] = 300.0,
    confident_at: Annotated[float, Field(gt=0.5, lt=1.0, description="MAP probability that switches to go_confirm.")] = 0.95,
    likelihood: LikArg = "normal",
    outlier_prob: OutlierArg = 0.01,
) -> CalcResult:
    solver = BayesianSolver(facts, sigma_deg=sigma_deg, likelihood=likelihood, outlier_prob=outlier_prob)
    post = solver.posterior(throws, top_k=200)
    suggestion = solver.suggest_next_throw(throws, baseline=baseline, confident_at=confident_at, posterior=post)
    return solver.reader.result(suggestion, "bayesian", notes=_solver_notes(solver, post))
