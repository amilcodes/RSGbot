"""Bow ballistics for End crystals: vanilla arrow flight, hit probability and the best aim.

Flag: OFF by default (``EndgameConfig.ballistics_v2``; ``docs/BOT_ADVANTAGES.md`` item 3).

1.16.1 arrow, as the client/server code behaves:
    * spawned at the shooter's x / z and eye height - 0.1;
    * direction ``(-sin yaw cos pitch, -sin pitch, cos yaw cos pitch)`` with the game's
      table sine (65536 entries, float32 argument; :func:`mc_sin`), normalised, then EACH
      component gets ``N(0, 1) * 0.0075`` (divergence 1), then times the speed
      ``3 * pull`` (full draw: 3 blocks per tick); the shooter's horizontal motion is added
      (vertical only when airborne);
    * every tick: swept collision test from the position to position + velocity, then move,
      then velocity * 0.99 (0.6 in water), then velocity.y -= 0.05;
    * an entity is hit when that segment crosses its box GROWN BY 0.3 on every side; an End
      crystal's box is 2 x 2 x 2 standing on its bedrock block, so the target is 2.6 wide.

The spread (0.0075 per unit-vector component, about 0.43 degree) dominates at range: it is
0.45 blocks at 60 blocks and 0.8 at 100. :func:`hit_probability` is a vectorised Monte Carlo
over that spread plus the caller's aim and range uncertainty; :func:`best_aim` searches the
pitch that maximises it (the noise-free "through the centre" pitch is not optimal: drag and
gravity make the vertical miss distribution asymmetric at long range); :func:`snap_crystal_y`
uses the spike heights (76 + 3i) to turn an elevation estimate into an exact crystal height.
Blocks in the way (the pillar's own top edge, cages) are not modelled: the caller keeps its
line-of-sight checks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

ARROW_GRAVITY = 0.05
ARROW_DRAG = 0.99
FULL_SPEED = 3.0
DIVERGENCE_SIGMA = 0.0075
ENTITY_HIT_MARGIN = 0.3
CRYSTAL_SIZE = 2.0
EYE_HEIGHT = 1.62
LAUNCH_DROP = 0.1
_SIN_SCALE = np.float32(10430.378)
_DEG2RAD_F = np.float32(math.pi / 180.0)


def mc_sin(x: float) -> float:
    """``MathHelper.sin(float)`` of 1.16.1 (table lookup, float32 argument)."""
    i = int(np.float32(np.float32(x) * _SIN_SCALE)) & 0xFFFF
    return float(np.float32(math.sin(i * math.pi * 2.0 / 65536.0)))


def mc_cos(x: float) -> float:
    i = int(np.float32(np.float32(x) * _SIN_SCALE + np.float32(16384.0))) & 0xFFFF
    return float(np.float32(math.sin(i * math.pi * 2.0 / 65536.0)))


def launch_direction(yaw: float, pitch: float) -> np.ndarray:
    """Unit launch direction for an F3 (yaw, pitch), with the game's float trigonometry."""
    y = float(np.float32(yaw) * _DEG2RAD_F)
    p = float(np.float32(pitch) * _DEG2RAD_F)
    f = -mc_sin(y) * mc_cos(p)
    g = -mc_sin(p)
    h = mc_cos(y) * mc_cos(p)
    v = np.array([f, g, h], dtype=float)
    return v / np.linalg.norm(v)


def pull_progress(use_ticks: int) -> float:
    f = use_ticks / 20.0
    return min(1.0, (f * f + 2.0 * f) / 3.0)


@dataclass(frozen=True)
class Box:
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    def grown(self, m: float) -> "Box":
        return Box(tuple(v - m for v in self.lo), tuple(v + m for v in self.hi))  # type: ignore[arg-type]

    @property
    def center(self) -> tuple[float, float, float]:
        return tuple(0.5 * (a + b) for a, b in zip(self.lo, self.hi))  # type: ignore[return-value]


def crystal_box(x: float, feet_y: float, z: float) -> Box:
    h = CRYSTAL_SIZE / 2.0
    return Box((x - h, feet_y, z - h), (x + h, feet_y + CRYSTAL_SIZE, z + h))


def snap_crystal_y(center_y_estimate: float, *, top_min: int = 76, top_max: int = 103, step: int = 3, bedrock_above_top: int = 1) -> tuple[float, float]:
    """(crystal feet y, distance of the estimate from it) for the spike height nearest to an
    estimated crystal CENTRE height. Spike tops are ``top_min + step * i``; the bedrock sits
    ``bedrock_above_top`` above the top and the crystal stands on it."""
    best = None
    for top in range(top_min, top_max + 1, step):
        feet = top + bedrock_above_top + 1.0
        d = abs(feet + CRYSTAL_SIZE / 2.0 - center_y_estimate)
        if best is None or d < best[1]:
            best = (feet, d)
    assert best is not None
    return best


def _segment_hits(p0: np.ndarray, p1: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Slab test of segments p0 -> p1 (N x 3) against one box; True where they intersect."""
    d = p1 - p0
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = np.where(np.abs(d) > 1e-12, 1.0 / d, np.inf)
        t1 = (lo - p0) * inv
        t2 = (hi - p0) * inv
    tmin = np.where(np.abs(d) > 1e-12, np.minimum(t1, t2), np.where((p0 >= lo) & (p0 <= hi), -np.inf, np.inf))
    tmax = np.where(np.abs(d) > 1e-12, np.maximum(t1, t2), np.where((p0 >= lo) & (p0 <= hi), np.inf, -np.inf))
    enter = np.max(tmin, axis=1)
    leave = np.min(tmax, axis=1)
    return (enter <= leave) & (leave >= 0.0) & (enter <= 1.0)


def fly(start: np.ndarray, vel: np.ndarray, target: Box, *, max_ticks: int = 120, floor_y: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Fly N arrows (start N x 3 or 3, vel N x 3); returns (hit mask, tick of the hit or -1).
    Arrows below ``floor_y`` or past the target's far side stop."""
    v = np.array(vel, dtype=float, copy=True)
    n = v.shape[0]
    p = np.broadcast_to(np.asarray(start, dtype=float), (n, 3)).copy()
    g = target.grown(ENTITY_HIT_MARGIN)
    lo, hi = np.array(g.lo), np.array(g.hi)
    hit = np.zeros(n, dtype=bool)
    when = np.full(n, -1, dtype=int)
    alive = np.ones(n, dtype=bool)
    for t in range(max_ticks):
        nxt = p + v
        h = alive & _segment_hits(p, nxt, lo, hi)
        when[h & ~hit] = t
        hit |= h
        alive &= ~h
        p = nxt
        v *= ARROW_DRAG
        v[:, 1] -= ARROW_GRAVITY
        alive &= p[:, 1] > floor_y
        if not alive.any():
            break
    return hit, when


@dataclass(frozen=True)
class AimUncertainty:
    """What the shooter does not control exactly (1-sigma unless stated)."""

    yaw_halfwidth_deg: float = 0.0  # uniform: look_to tolerance (0.2 for the F3 loop, 0 with the count ledger)
    pitch_halfwidth_deg: float = 0.0
    range_sigma_blocks: float = 0.0  # horizontal distance to the crystal
    height_sigma_blocks: float = 0.0  # crystal height (0 after snap_crystal_y)
    divergence_sigma: float = DIVERGENCE_SIGMA


def hit_probability(
    shooter_feet: tuple[float, float, float],
    target: Box,
    yaw: float,
    pitch: float,
    *,
    unc: AimUncertainty = AimUncertainty(),
    pull: float = 1.0,
    n: int = 4000,
    seed: int = 0,
) -> float:
    """Monte Carlo P(hit) of one full-draw shot from a still shooter."""
    rng = np.random.default_rng(seed)
    yaws = yaw + rng.uniform(-unc.yaw_halfwidth_deg, unc.yaw_halfwidth_deg, n) if unc.yaw_halfwidth_deg > 0 else np.full(n, yaw)
    pits = pitch + rng.uniform(-unc.pitch_halfwidth_deg, unc.pitch_halfwidth_deg, n) if unc.pitch_halfwidth_deg > 0 else np.full(n, pitch)
    yr, pr = np.radians(yaws), np.radians(pits)
    d = np.stack([-np.sin(yr) * np.cos(pr), -np.sin(pr), np.cos(yr) * np.cos(pr)], axis=1)
    d /= np.linalg.norm(d, axis=1, keepdims=True)
    d += rng.normal(0.0, unc.divergence_sigma, d.shape)
    vel = d * (FULL_SPEED * pull)
    sx, sy, sz = shooter_feet
    start = np.array([sx, sy + EYE_HEIGHT - LAUNCH_DROP, sz])
    if unc.range_sigma_blocks > 0 or unc.height_sigma_blocks > 0:
        # target displaced along the line of sight (range) and vertically (height): move the start instead
        cx, _, cz = target.center
        hd = math.hypot(cx - sx, cz - sz) or 1.0
        ux, uz = (cx - sx) / hd, (cz - sz) / hd
        dr = rng.normal(0.0, unc.range_sigma_blocks, n) if unc.range_sigma_blocks > 0 else np.zeros(n)
        dh = rng.normal(0.0, unc.height_sigma_blocks, n) if unc.height_sigma_blocks > 0 else np.zeros(n)
        start = np.stack([sx - dr * ux, np.full(n, start[1]) - dh, sz - dr * uz], axis=1)
    hit, _ = fly(start, vel, target, floor_y=min(target.lo[1], sy) - 40.0)
    return float(hit.mean())


def centre_pitch(shooter_feet: tuple[float, float, float], aim_point: tuple[float, float, float], *, pull: float = 1.0) -> float | None:
    """Noise-free flatter pitch whose trajectory passes through ``aim_point`` (None: out of range)."""
    sx, sy, sz = shooter_feet
    x0 = np.array([sx, sy + EYE_HEIGHT - LAUNCH_DROP, sz])
    tx, ty, tz = aim_point
    hd = math.hypot(tx - sx, tz - sz)
    rise = ty - x0[1]
    speed = FULL_SPEED * pull

    def height_at(p_deg: float) -> float | None:
        pr = math.radians(-p_deg)
        vx, vy = speed * math.cos(pr), speed * math.sin(pr)
        x = y = 0.0
        for _ in range(400):
            nx, ny = x + vx, y + vy
            if nx >= hd:
                t = (hd - x) / (nx - x) if nx > x else 0.0
                return y + (ny - y) * t
            x, y = nx, ny
            vx *= ARROW_DRAG
            vy = vy * ARROW_DRAG - ARROW_GRAVITY
            if vx < 1e-4:
                return None
        return None

    best_p, best_h = None, -math.inf
    for p in np.arange(80.0, -80.0, -1.0):
        h = height_at(float(p))
        if h is not None and h > best_h:
            best_p, best_h = float(p), h
    if best_p is None or best_h < rise:
        return None
    hi, lo = best_p, best_p
    while True:
        lo = min(89.0, lo + 1.0)
        h = height_at(lo)
        if h is None or h < rise or lo >= 89.0:
            break
        hi = lo
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        h = height_at(mid)
        if h is not None and h >= rise:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def bearing(from_xz: tuple[float, float], to_xz: tuple[float, float]) -> float:
    return math.degrees(math.atan2(-(to_xz[0] - from_xz[0]), to_xz[1] - from_xz[1]))


@dataclass(frozen=True)
class AimSolution:
    yaw: float
    pitch: float
    p_hit: float
    centre_pitch: float
    p_hit_centre: float
    horizontal: float
    flight_ticks: int


def best_aim(
    shooter_feet: tuple[float, float, float],
    target: Box,
    *,
    unc: AimUncertainty = AimUncertainty(),
    search_deg: float = 0.6,
    step_deg: float = 0.05,
    n: int = 3000,
    seed: int = 0,
) -> AimSolution | None:
    """The pitch (and the centre bearing) that maximises :func:`hit_probability` (common random
    numbers across candidates, so the comparison is not noise). None when out of range."""
    cx, cy, cz = target.center
    yaw = bearing((shooter_feet[0], shooter_feet[2]), (cx, cz))
    p0 = centre_pitch(shooter_feet, (cx, cy, cz))
    if p0 is None:
        return None
    cands = np.arange(p0 - search_deg, p0 + search_deg + 1e-9, step_deg)
    ps = [hit_probability(shooter_feet, target, yaw, float(p), unc=unc, n=n, seed=seed) for p in cands]
    k = int(np.argmax(ps))
    # prefer the middle of a plateau of equal probabilities (robust to an unmodelled bias)
    top = [i for i, v in enumerate(ps) if v >= ps[k] - 1.0 / n]
    k = top[len(top) // 2]
    p_centre = hit_probability(shooter_feet, target, yaw, p0, unc=unc, n=n, seed=seed)
    _, when = fly(np.array([shooter_feet[0], shooter_feet[1] + EYE_HEIGHT - LAUNCH_DROP, shooter_feet[2]]), (launch_direction(yaw, float(cands[k])) * FULL_SPEED)[None, :], target, floor_y=-64.0)
    hd = math.hypot(cx - shooter_feet[0], cz - shooter_feet[2])
    return AimSolution(yaw, float(cands[k]), float(ps[k]), p0, p_centre, hd, int(when[0]) if when[0] >= 0 else -1)


def range_table(distances: tuple[float, ...] = (30, 45, 60, 75, 90, 105, 120), rises: tuple[float, ...] = (12.0, 24.0, 36.0), *, unc: AimUncertainty = AimUncertainty(), n: int = 3000) -> list[tuple[float, float, float, float]]:
    """(horizontal, crystal-centre rise above the shooter's feet, P(hit) best aim, P(hit) centre aim)."""
    out = []
    for d in distances:
        for r in rises:
            tgt = crystal_box(0.5, 64.0 + r - CRYSTAL_SIZE / 2.0, d + 0.5)
            sol = best_aim((0.5, 64.0, 0.5), tgt, unc=unc, n=n)
            if sol is None:
                out.append((d, r, 0.0, 0.0))
            else:
                out.append((d, r, sol.p_hit, sol.p_hit_centre))
    return out


__all__ = [
    "AimSolution",
    "AimUncertainty",
    "Box",
    "best_aim",
    "bearing",
    "centre_pitch",
    "crystal_box",
    "fly",
    "hit_probability",
    "launch_direction",
    "mc_cos",
    "mc_sin",
    "pull_progress",
    "range_table",
    "snap_crystal_y",
]
