"""1.16.1 Nether structure placement: Monte Carlo of distances, the inner-four odds and the
quadrant search order.

Model (facts ``nether.*``): the Nether is tiled into ``nether.region_size`` (432) block
regions; each holds at most one structure whose start chunk is uniform in the north-west
``nether.structure_placement_range_chunks`` (23) chunks per axis; it is a fortress with
probability ``nether.fortress_probability`` (2/5), otherwise a bastion, and in 1.16.1 a
bastion that lands in basalt deltas silently fails (``nether.bastion_fails_in_basalt_deltas``;
no fortress replaces it, ``structure.fortress_replaces_failed_bastion``). The failure share
is an ASSUMPTION (16%, the biome's volume share), exposed as a parameter. Distances are
straight lines from the Nether entry to the structure's start-chunk centre.

Reproduced figures: P(no fortress in the inner four regions) = 0.6^4 = 0.13 (exact);
nearest bastion median ~275 and P(< 400) ~0.84; nearest fortress median ~305 and
P(< 400) ~0.75; best origin -> bastion -> fortress path median ~635 and p90 ~830; the
positive-positive quadrant is searched first (its structures sit 0-368 blocks out, the
negative quadrants' 64-432).
"""

import math
from typing import Annotated

import numpy as np
from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from .base import DEFAULT_SEED, FactReader, calculator


def _layout(r: FactReader) -> tuple[float, int]:
    region = r.num("nether.region_size")
    span = int(r.pending_num("nether.structure_placement_range_chunks"))
    if span * 16 > region:
        raise ValueError("placement range exceeds the region size")
    return region, span


def _probabilities(r: FactReader, basalt_fail: float | None) -> tuple[float, float, float]:
    """(P(fortress), P(bastion that generates), basalt failure share used)."""
    p_fort = r.num("nether.fortress_probability")
    fails = bool(r.value("nether.bastion_fails_in_basalt_deltas"))
    replaced = bool(r.value("structure.fortress_replaces_failed_bastion"))
    if replaced:
        raise ValueError("fact base says a fortress replaces a failed bastion; this model assumes 1.16.1 (it does not)")
    fail = 0.0
    if fails:
        fail = float(basalt_fail) if basalt_fail is not None else r.pending_num("nether.bastion_basalt_fail_fraction")
    if not 0.0 <= fail <= 1.0:
        raise ValueError("basalt_fail must be in [0, 1]")
    return p_fort, (1.0 - p_fort) * (1.0 - fail), fail


def _quantiles(v: np.ndarray, qs: tuple[float, ...] = (0.1, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99)) -> dict[str, float | None]:
    """Quantiles over ALL trials (inf = no such structure in the simulated area), None when infinite."""
    out: dict[str, float | None] = {}
    for q in qs:
        val = float(np.quantile(v, q, method="inverted_cdf"))
        out[f"p{int(round(q * 100))}"] = val if math.isfinite(val) else None
    out["mean_finite"] = float(v[np.isfinite(v)].mean()) if np.isfinite(v).any() else None
    return out


@calculator(
    "nether_structures_monte_carlo",
    "Monte Carlo of 1.16.1 Nether structure placement around a Nether entry point: distance quantiles to the nearest "
    "bastion and fortress, P(within given radii), and the best entry->bastion->fortress path length.",
)
def nether_structures_monte_carlo(
    facts: FactBase,
    *,
    trials: Annotated[int, Field(ge=500, le=500_000, description="Simulated worlds.")] = 40000,
    seed: Annotated[int, Field(description="RNG seed (recorded).")] = DEFAULT_SEED,
    entry_x: Annotated[float, Field(description="Nether entry X (Nether coordinates).")] = 0.0,
    entry_z: Annotated[float, Field(description="Nether entry Z (Nether coordinates).")] = 0.0,
    entry_jitter: Annotated[float, Field(ge=0.0, le=2000.0, description="Entry is uniform in a disc of this radius.")] = 60.0,
    basalt_fail: Annotated[float | None, Field(ge=0.0, le=1.0, description="Assumed bastion failure share (default {{nether.bastion_basalt_fail_fraction}}, an assumption).")] = None,
    radii: Annotated[list[float], Field(description="Radii for P(nearest within radius).")] = [256.0, 400.0],  # noqa: B006
    region_reach: Annotated[int, Field(ge=1, le=6, description="Regions simulated on each side of the entry region.")] = 3,
) -> CalcResult:
    r = FactReader(facts)
    region, span = _layout(r)
    p_fort, p_bast, fail = _probabilities(r, basalt_fail)
    rng = np.random.default_rng(seed)
    erx, erz = math.floor(entry_x / region), math.floor(entry_z / region)
    offs = np.arange(-region_reach, region_reach + 1)
    gx, gz = np.meshgrid(offs + erx, offs + erz, indexing="ij")
    gx, gz = gx.ravel(), gz.ravel()
    m = gx.size
    near_b = np.empty(trials)
    near_f = np.empty(trials)
    path = np.empty(trials)
    batch = max(1, min(trials, 4_000_000 // (m * m)))
    for start in range(0, trials, batch):
        n = min(batch, trials - start)
        cx = rng.integers(0, span, (n, m))
        cz = rng.integers(0, span, (n, m))
        x = gx * region + cx * 16 + 8.0
        z = gz * region + cz * 16 + 8.0
        u = rng.random((n, m))
        fort = u < p_fort
        bast = (u >= p_fort) & (rng.random((n, m)) >= fail)
        a = rng.random(n) * 2.0 * math.pi
        rad = entry_jitter * np.sqrt(rng.random(n))
        ex = entry_x + rad * np.cos(a)
        ez = entry_z + rad * np.sin(a)
        d = np.hypot(x - ex[:, None], z - ez[:, None])
        near_b[start : start + n] = np.where(bast, d, np.inf).min(axis=1)
        near_f[start : start + n] = np.where(fort, d, np.inf).min(axis=1)
        bf = np.hypot(x[:, :, None] - x[:, None, :], z[:, :, None] - z[:, None, :])
        tot = np.where(bast[:, :, None] & fort[:, None, :], d[:, :, None] + bf, np.inf)
        path[start : start + n] = tot.reshape(n, -1).min(axis=1)
    value = {
        "entry": [entry_x, entry_z],
        "nearest_bastion": {**_quantiles(near_b), **{f"p_within_{int(rr)}": float((near_b < rr).mean()) for rr in radii}},
        "nearest_fortress": {**_quantiles(near_f), **{f"p_within_{int(rr)}": float((near_f < rr).mean()) for rr in radii}},
        "best_bastion_then_fortress_path": _quantiles(path),
        "p_fortress_region": p_fort,
        "p_bastion_region": p_bast,
        "basalt_fail_assumed": fail,
    }
    return r.result(value, "monte_carlo", samples=trials, seed=seed, notes="distances to structure start-chunk centres")


@calculator(
    "nether_no_fortress_inner_four",
    "Exact probability that none of the four regions around the Nether origin holds a fortress "
    "((1 - {{nether.fortress_probability}})^4); also P(no generated bastion in the inner four).",
)
def nether_no_fortress_inner_four(
    facts: FactBase,
    *,
    basalt_fail: Annotated[float | None, Field(ge=0.0, le=1.0, description="Assumed bastion failure share.")] = None,
) -> CalcResult:
    r = FactReader(facts)
    p_fort, p_bast, fail = _probabilities(r, basalt_fail)
    value = {
        "p_no_fortress": (1.0 - p_fort) ** 4,
        "p_no_bastion": (1.0 - p_bast) ** 4,
        "fact_value": r.num("nether.no_fortress_inner_four"),
        "basalt_fail_assumed": fail,
    }
    return r.result(value, "closed_form")


@calculator(
    "nether_quadrant_search_order",
    "Order in which to search the four Nether regions around an entry point (the 2x2 block of regions meeting at the "
    "region corner nearest the entry), by expected distance to each region's structure; '++' comes first at the origin.",
)
def nether_quadrant_search_order(
    facts: FactBase,
    *,
    entry_x: Annotated[float, Field(description="Nether X.")] = 0.0,
    entry_z: Annotated[float, Field(description="Nether Z.")] = 0.0,
) -> CalcResult:
    r = FactReader(facts)
    region, span = _layout(r)
    p_fort, p_bast, _ = _probabilities(r, None)
    corner_x = round(entry_x / region) * region
    corner_z = round(entry_z / region) * region
    offsets = np.arange(span) * 16 + 8.0
    rows = []
    for sx in (1, -1):
        for sz in (1, -1):
            rx0 = corner_x if sx > 0 else corner_x - region
            rz0 = corner_z if sz > 0 else corner_z - region
            xs = rx0 + offsets
            zs = rz0 + offsets
            d = np.hypot(xs[:, None] - entry_x, zs[None, :] - entry_z)
            rows.append(
                {
                    "quadrant": f"{'+' if sx > 0 else '-'}x{'+' if sz > 0 else '-'}z",
                    "region": [int(rx0 // region), int(rz0 // region)],
                    "structure_box": [[float(xs.min() - 8), float(zs.min() - 8)], [float(xs.max() + 8), float(zs.max() + 8)]],
                    "mean_distance": float(d.mean()),
                    "centre": [float(xs.mean()), float(zs.mean())],
                    "p_fortress": p_fort,
                    "p_bastion": p_bast,
                }
            )
    rows.sort(key=lambda q: q["mean_distance"])
    return r.result({"entry": [entry_x, entry_z], "order": rows}, "closed_form")


@calculator(
    "nether_region_info",
    "The 1.16.1 Nether placement region containing a position: region indices, the box where its structure START "
    "chunk can be, and whether the position is in the strip where no structure start lies. Structure PIECES "
    "(fortress corridors, bastion walls) can still extend into and past that strip.",
)
def nether_region_info(
    facts: FactBase,
    *,
    x: Annotated[float, Field(description="Nether X.")],
    z: Annotated[float, Field(description="Nether Z.")],
) -> CalcResult:
    r = FactReader(facts)
    region, span = _layout(r)
    rx, rz = math.floor(x / region), math.floor(z / region)
    x0, z0 = rx * region, rz * region
    lx, lz = x - x0, z - z0
    value = {
        "region": [rx, rz],
        "region_origin": [x0, z0],
        "structure_start_box": [[x0, z0], [x0 + span * 16, z0 + span * 16]],
        "in_start_free_strip": bool(lx >= span * 16 or lz >= span * 16),
    }
    return r.result(value, "closed_form", notes="the strip holds no structure START chunk; structure pieces can still reach into it")
