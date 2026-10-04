"""Monte Carlo of the first stronghold ring: Overworld distance still to walk.

Model: ``stronghold.first_ring_count`` (3) strongholds evenly spaced in angle with a uniform
random phase; each radius is independently uniform in the ``stronghold.first_ring_radius``
band. That band is a CONFLICTING fact: the fact base returns the conservative envelope
1,280-2,816 until validated; the researchers' exit-strategy simulation used 1,408-2,688
(the commonly quoted pre-snapping range), which is exposed as the ``band`` override.
Biome snapping (a few chunks) is ignored here; it moves medians by well under 1%.

Modes (Overworld blocks to the nearest stronghold, the one the eye points at):

* ``origin``: from a portal uniform in a disc of ``start_radius`` around (0, 0).
  Band 1,408-2,688: median ~1,670, p90 ~2,090 (the report's figures). Band 1,280-2,816 (the
  fact's conservative envelope): median ~1,595, p90 ~2,100 (the notes' figure from exactly
  the origin). The ~5% gap in the median is the band, not the start disc.
* ``blind``: from a second portal at Nether radius ``nether_radius`` (x8 in the Overworld) in a
  random direction: median ~1,080-1,100, p90 ~1,770-1,790.
* ``educated``: throw one eye at the home portal, travel along that bearing until the
  Overworld radius from (0, 0) is ``nether_radius`` x 8 and exit there (the home portal
  must lie inside that radius, i.e. ``start_radius`` < ``nether_radius`` x 8). With ``bearing_target='nearest'`` (what the eye really
  does) the remaining walk has a median of ~265 (band 1,280-2,816) or ~205 (1,408-2,688).
  The report's "about 320 / p90 800" is reproduced by ``bearing_target='uniform_single'``
  with the 1,408-2,688 band: it treats the target's radius as one uniform draw instead of
  the nearest of three, which overstates the remaining walk (documented in the module notes).
* ``from_point``: from a fixed Overworld point (``x``, ``z``).
"""

import math
from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase
from rsg.core.units import NETHER_SCALE

from .base import DEFAULT_SEED, FactReader, calculator

Mode = Literal["origin", "blind", "educated", "from_point"]


def _ring(r: FactReader, band: tuple[float, float] | None, notes: list[str]) -> tuple[float, float, int]:
    if band is not None:
        lo, hi = float(band[0]), float(band[1])
        if not 0.0 <= lo < hi:
            raise ValueError("band must be (inner, outer) with 0 <= inner < outer")
        fid = "stronghold.first_ring_radius"
        r.record(fid)  # listed as consulted, but its value (and any conservative substitution) is not used
        status = r.facts.effective_status(fid)
        notes.append(f"band override ({lo:g}, {hi:g}) replaces the fact {fid} (status {status}); unverified until V19")
    else:
        lo, hi = r.pair("stronghold.first_ring_radius")
    return lo, hi, int(r.num("stronghold.first_ring_count"))


def exit_along_bearing(hx: np.ndarray, hz: np.ndarray, bearing: np.ndarray, radius: float) -> tuple[np.ndarray, np.ndarray]:
    """Point on the ray from (hx, hz) along ``bearing`` (radians, atan2(z, x)) at distance ``radius`` from (0, 0).

    Requires every start strictly inside ``radius``; then exactly one forward solution exists.
    """
    ux, uz = np.cos(bearing), np.sin(bearing)
    hu = hx * ux + hz * uz
    disc = hu * hu - (hx * hx + hz * hz) + radius * radius
    if np.any(disc < 0):  # pragma: no cover - excluded by the start-inside check
        raise ValueError("exit radius not reachable along the bearing")
    s = -hu + np.sqrt(disc)
    return hx + s * ux, hz + s * uz


def _summary(d: np.ndarray, radii: list[float]) -> dict[str, float]:
    out = {f"p{q}": float(np.percentile(d, q)) for q in (10, 25, 50, 75, 90, 95)}
    out["mean"] = float(d.mean())
    for rr in radii:
        out[f"p_within_{int(rr)}"] = float((d <= rr).mean())
    return out


@calculator(
    "stronghold_distance_monte_carlo",
    "Monte Carlo of the first stronghold ring: Overworld distance to the nearest stronghold from the origin portal, "
    "from a blind second portal at a Nether radius, after educated travel along a measured eye bearing, or from a "
    "point. Use it to decide between the home portal and a second portal.",
)
def stronghold_distance_monte_carlo(
    facts: FactBase,
    *,
    mode: Annotated[Mode, Field(description="origin | blind | educated | from_point.")] = "origin",
    trials: Annotated[int, Field(ge=500, le=1_000_000, description="Simulated worlds.")] = 100_000,
    seed: Annotated[int, Field(description="RNG seed (recorded).")] = DEFAULT_SEED,
    start_radius: Annotated[float, Field(ge=0.0, le=5000.0, description="Home portal uniform within this Overworld radius of (0, 0).")] = 0.0,
    nether_radius: Annotated[float, Field(ge=0.0, le=2000.0, description="Nether radius of a second portal (blind / educated).")] = 220.0,
    x: Annotated[float | None, Field(description="Overworld X for from_point.")] = None,
    z: Annotated[float | None, Field(description="Overworld Z for from_point.")] = None,
    band: Annotated[tuple[float, float] | None, Field(description="Override of the ring radius band (inner, outer).")] = None,
    bearing_target: Annotated[
        Literal["nearest", "uniform_single"], Field(description="educated only: the eye's real target, or the report's simplified model.")
    ] = "nearest",
    radii: Annotated[list[float], Field(description="Radii for P(distance <= radius).")] = [300.0, 600.0, 1000.0],  # noqa: B006
) -> CalcResult:
    r = FactReader(facts)
    notes: list[str] = []
    lo, hi, count = _ring(r, band, notes)
    rng = np.random.default_rng(seed)
    n = trials
    phase = rng.random(n) * 2.0 * math.pi
    ang = phase[:, None] + np.arange(count)[None, :] * 2.0 * math.pi / count
    rad = lo + rng.random((n, count)) * (hi - lo)
    sx, sz = rad * np.cos(ang), rad * np.sin(ang)

    def nearest_from(px: np.ndarray, pz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        d = np.hypot(sx - px[:, None], sz - pz[:, None])
        return d.min(axis=1), d.argmin(axis=1)

    def disc(radius: float) -> tuple[np.ndarray, np.ndarray]:
        a = rng.random(n) * 2.0 * math.pi
        rr = radius * np.sqrt(rng.random(n))
        return rr * np.cos(a), rr * np.sin(a)

    if mode == "origin":
        px, pz = disc(start_radius)
        dist, _ = nearest_from(px, pz)
    elif mode == "blind":
        a = rng.random(n) * 2.0 * math.pi
        ow = nether_radius * NETHER_SCALE
        dist, _ = nearest_from(ow * np.cos(a), ow * np.sin(a))
    elif mode == "educated":
        ow = nether_radius * NETHER_SCALE
        if not start_radius < ow:
            raise ValueError(f"educated travel needs the home portal inside the exit radius: start_radius < nether_radius x {NETHER_SCALE:g}")
        hx, hz = disc(start_radius)
        if bearing_target == "nearest":
            _, idx = nearest_from(hx, hz)
            tx, tz = sx[np.arange(n), idx], sz[np.arange(n), idx]
            b = np.arctan2(tz - hz, tx - hx)
            ex, ez = exit_along_bearing(hx, hz, b, ow)
            dist, _ = nearest_from(ex, ez)
        else:
            single = lo + rng.random(n) * (hi - lo)
            dist = np.abs(single - ow)
            notes.append("uniform_single: the report's simplified model (one uniform target radius, not the nearest of the ring)")
    else:
        if x is None or z is None:
            raise ValueError("from_point needs x and z")
        dist, _ = nearest_from(np.full(n, float(x)), np.full(n, float(z)))
    value = {
        "mode": mode,
        "band": [lo, hi],
        "band_overridden": band is not None,
        "count": count,
        "distance": _summary(dist, radii),
    }
    return r.result(value, "monte_carlo", samples=trials, seed=seed, notes=notes)
