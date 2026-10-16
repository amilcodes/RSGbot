"""Pie-ray scan: block-entity sections from the render pie chart's on/off edges (OFF by default).

Not wired into any skill yet (``docs/BOT_ADVANTAGES.md`` item 2): a fortress / bastion / buried
treasure search calls :func:`pie_ray_scan` at two stations and
:func:`rsg.calculators.pie_ray.locate_section` on the edges, once the live validation has
calibrated the on/off threshold and confirmed that cave culling does not hide the target.

One scan at the current position:
    1. Shift+F3 and descend ``gameRenderer > level`` (digit keys from the chart itself);
    2. a clockwise coarse sweep (:func:`rsg.motor.primitives.aim.sweep`, so the enderman guard
       and move-pause-check stepping are the motor's) reading the ``blockentities`` share;
    3. the on/off threshold: the 1-D two-cluster split of the sweep's values (Otsu); a sweep
       without two separated clusters reports "no signal" instead of guessing;
    4. every on/off transition is bisected to ``tol_deg`` with ``look_to`` + a median of reads;
    5. the chart is closed in every case.

Returns one :class:`~rsg.calculators.pie_ray.EdgeObservation` per visible interval (enter and
exit edges, the station, the horizontal FOV).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from rsg.calculators.pie_ray import EdgeObservation, bisect_edge, hfov_deg, transitions
from rsg.core.input_policy import PIE_DIGITS, Chord
from rsg.core.observation import ObsChannel
from rsg.core.units import Facing
from rsg.motor.primitives.aim import pie_slice, screen_size, sweep
from rsg.motor.fov import fov_in_force
from rsg.motor.context import F3, run_primitive

RENDER_PATH = ("gameRenderer", "level", "entities")  # 1.16.1: blockentities sits under level > entities (live 2026-10-15)
SLICE = "blockentities"


@dataclass
class PieRayResult:
    station: tuple[float, float] | None = None
    threshold: float | None = None
    samples: list[tuple[float, float | None]] = field(default_factory=list)
    observations: list[EdgeObservation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def otsu_threshold(values: list[float], *, min_separation: float = 3.0, min_rel_jump: float = 1.0) -> float | None:
    """Split 1-D values into two clusters (maximum between-class variance); None unless the
    clusters are separated by ``min_separation`` times the pooled within-cluster spread AND the
    high cluster is at least ``1 + min_rel_jump`` times the low one (a real block entity in view
    at least doubles the share; jitter of a flat signal does not)."""
    v = np.sort(np.asarray([x for x in values if x is not None and math.isfinite(x)], dtype=float))
    if v.size < 4 or v[-1] - v[0] <= 1e-9:
        return None
    best, best_k = -1.0, None
    for k in range(1, v.size):
        a, b = v[:k], v[k:]
        w = a.size * b.size * (a.mean() - b.mean()) ** 2
        if w > best:
            best, best_k = w, k
    assert best_k is not None
    a, b = v[:best_k], v[best_k:]
    spread = math.sqrt((a.var() * a.size + b.var() * b.size) / v.size) + 1e-6
    if (b.mean() - a.mean()) < min_separation * spread or b.mean() < (1.0 + min_rel_jump) * max(a.mean(), 0.0):
        return None
    return 0.5 * (a[-1] + b[0])


async def _read_share(run: Any, reads: int = 3) -> float | None:
    vals = []
    for _ in range(reads):
        await run.mc.wait(2)
        s = await run.snap(ObsChannel.PIE_CHART)
        v = pie_slice(SLICE)(s)
        if v is not None:
            vals.append(v)
    return float(np.median(vals)) if vals else None


async def pie_ray_scan(run: Any, *, coarse_step_deg: float = 10.0, tol_deg: float = 0.1, pitch: float = 0.0, edge_sigma_deg: float | None = None) -> PieRayResult:
    """One station's scan (module docstring)."""
    res = PieRayResult()
    body = run.ctx.body
    if Chord.SHIFT_F3 not in body.capabilities.chords:
        res.notes.append("no pie-chart chord on this body")
        return res
    s = await run.snap(F3)
    if s.position is not None:
        res.station = (s.position.x, s.position.z)
    await run.mc.ensure_running()
    await body.press_chord(Chord.SHIFT_F3)
    try:
        for name in RENDER_PATH:
            await run.mc.wait(2)
            s = await run.snap(ObsChannel.PIE_CHART)
            pie = s.value(ObsChannel.PIE_CHART)
            idx = None
            if pie is not None:
                for e in pie.entries:
                    if e.index is not None and (e.name == name or name in e.name):
                        idx = e.index
                        break
            if idx is None or not 1 <= idx <= 9:
                res.notes.append(f"pie chart: no '{name}' slice to descend into")
                return res
            await body.press_chord(PIE_DIGITS[idx])
        r = await run_primitive(sweep(run.mc, pie_slice(SLICE), step_deg=coarse_step_deg, span_deg=360.0, pitch=pitch))
        if not r.ok:
            res.notes.append(f"sweep failed: {r.reason}")
            return res
        res.samples = list(r.data["samples"])
        thr = otsu_threshold([v for _, v in res.samples if v is not None])
        res.threshold = thr
        if thr is None:
            res.notes.append("no two-level blockentities signal in the sweep (nothing in range, or culled)")
            return res
        states = [(y, None if v is None else v > thr) for y, v in res.samples]
        sw, sh = screen_size(run.mc)
        hf = hfov_deg(fov_in_force(run.mc), sw, sh)

        async def probe(yaw: float) -> bool | None:
            lr = await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=max(0.05, tol_deg / 2.0))
            if not lr.ok:
                return None
            v = await _read_share(run)
            return None if v is None else v > thr

        edges: list[tuple[str, float]] = []
        for y0, y1, kind in transitions(states):
            e, _n = await bisect_edge(probe, y0, y1, tol_deg=tol_deg)
            edges.append((kind, e))
        sig = edge_sigma_deg if edge_sigma_deg is not None else math.hypot(tol_deg / 2.0, 0.05)
        # pair each enter with the next exit clockwise
        enters = [e for k, e in edges if k == "enter"]
        exits = [e for k, e in edges if k == "exit"]
        for en in enters:
            nxt = min(exits, key=lambda x: (x - en) % 360.0, default=None)
            res.observations.append(EdgeObservation(res.station or (math.nan, math.nan), en, nxt, hf, sig))
        if not enters and exits:
            res.observations.append(EdgeObservation(res.station or (math.nan, math.nan), None, exits[0], hf, sig))
        return res
    finally:
        await body.press_chord(Chord.SHIFT_F3)


__all__ = ["PieRayResult", "otsu_threshold", "pie_ray_scan"]
