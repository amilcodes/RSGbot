"""Pie-ray geometry: locate a block entity's chunk section from where it enters and leaves the view.

Flag: OFF by default (``docs/BOT_ADVANTAGES.md`` item 2). Legal in 1.16.1 RSG (the Shift+F3 pie
chart marks the run "F3"); the async scan is :mod:`rsg.skills.endgame.pie_ray`.

What the client does (1.16.1 ``WorldRenderer``): the ``root > gameRenderer > level >
blockentities`` profiler section renders the block entities (spawners, chests ...) of every
chunk section in the visible list, and a section is in that list only if its 16 x 16 x 16
bounding box intersects the view frustum (and the cave-culling graph reaches it). So while the
camera turns, the ``blockentities`` share jumps up exactly while the SECTION's box is inside
the horizontal field of view: from ``yaw_enter`` (the box's left angular edge meets the right
frustum plane) to ``yaw_exit``. With a level camera the side planes are vertical, so (exactly)

    visible yaws = [b_left - hfov/2, b_right + hfov/2]

where [b_left, b_right] is the box's horizontal angular extent from the eye. The width of the
interval minus the hfov is the section's angular size (a range cue); its edges, measured from
two stations, pin the section column. :func:`locate_section` scores every section column in
a search window by the worst edge mismatch over all stations, so it needs no small-angle
approximation and copes with an unknown section height.

Coarse sweep -> :func:`transitions` (on/off changes) -> :func:`bisect_edge` per edge (an async
helper over a caller-supplied probe) -> :func:`locate_section`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Awaitable, Callable, Sequence

SECTION = 16


def hfov_deg(vfov_deg: float, width: int, height: int) -> float:
    return math.degrees(2.0 * math.atan(math.tan(math.radians(vfov_deg) / 2.0) * width / height))


def _yaw_to(ex: float, ez: float, x: float, z: float) -> float:
    return math.degrees(math.atan2(-(x - ex), z - ez))


def _wrap(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


def angular_extent(eye_xz: tuple[float, float], box_lo_xz: tuple[float, float], box_hi_xz: tuple[float, float]) -> tuple[float, float]:
    """(left, right) F3 yaws bounding a horizontal rectangle seen from ``eye_xz`` (eye outside it).
    "Left" is the smaller yaw going clockwise (yaw increases to the right)."""
    ex, ez = eye_xz
    corners = [(x, z) for x in (box_lo_xz[0], box_hi_xz[0]) for z in (box_lo_xz[1], box_hi_xz[1])]
    ys = [_yaw_to(ex, ez, x, z) for x, z in corners]
    ref = ys[0]
    rel = [_wrap(y - ref) for y in ys]
    return _wrap(ref + min(rel)), _wrap(ref + max(rel))


def visible_interval(eye_xz: tuple[float, float], section_xz: tuple[int, int], hfov: float) -> tuple[float, float]:
    """Yaw interval over which section column (sx, sz) is inside the horizontal FOV (level camera)."""
    lo = (section_xz[0] * SECTION, section_xz[1] * SECTION)
    hi = (lo[0] + SECTION, lo[1] + SECTION)
    a, b = angular_extent(eye_xz, lo, hi)
    return _wrap(a - hfov / 2.0), _wrap(b + hfov / 2.0)


def transitions(samples: Sequence[tuple[float, bool | None]]) -> list[tuple[float, float, str]]:
    """Coarse clockwise sweep samples (yaw, on) -> [(yaw_before, yaw_after, "enter"|"exit")]
    between consecutive readable samples whose state changes (wrapping round a full turn)."""
    pts = [(y, v) for y, v in samples if v is not None]
    out: list[tuple[float, float, str]] = []
    if len(pts) < 2:
        return out
    swept = sum(_wrap(pts[i + 1][0] - pts[i][0]) % 360.0 for i in range(len(pts) - 1))
    full = swept + (_wrap(pts[0][0] - pts[-1][0]) % 360.0) >= 359.999 and swept >= 300.0  # the sweep closed the circle
    pairs = list(zip(pts, pts[1:])) + ([(pts[-1], pts[0])] if full else [])
    for (y0, v0), (y1, v1) in pairs:
        if v0 != v1:
            out.append((y0, y1, "enter" if v1 else "exit"))
    return out


async def bisect_edge(probe: Callable[[float], Awaitable[bool | None]], yaw_before: float, yaw_after: float, *, tol_deg: float = 0.1, max_probes: int = 16) -> tuple[float, int]:
    """Bisect the yaw where ``probe`` changes between ``yaw_before`` (state A) and ``yaw_after``
    (state B, clockwise of A). Unreadable probes are retried once, then treated as unchanged.
    Returns (edge yaw, probes used)."""
    a, b = 0.0, _wrap(yaw_after - yaw_before) % 360.0
    s_a = await probe(yaw_before)
    n = 1
    while b - a > tol_deg and n < max_probes:
        m = 0.5 * (a + b)
        v = await probe(_wrap(yaw_before + m))
        n += 1
        if v is None:
            v = await probe(_wrap(yaw_before + m))
            n += 1
        if v is None or v == s_a:
            a = m
        else:
            b = m
    return _wrap(yaw_before + 0.5 * (a + b)), n


@dataclass(frozen=True)
class EdgeObservation:
    eye_xz: tuple[float, float]
    enter_yaw: float | None  # where the section came into view turning clockwise
    exit_yaw: float | None
    hfov: float
    sigma_deg: float = 0.1  # edge uncertainty (bisection tolerance + F3 rounding)


@dataclass(frozen=True)
class SectionFix:
    section: tuple[int, int]
    center_xz: tuple[float, float]
    worst_sigma: float  # worst edge mismatch over the observations, in sigmas
    runner_up: tuple[int, int] | None
    runner_up_sigma: float | None

    @property
    def unique(self) -> bool:
        return self.runner_up_sigma is None or (self.worst_sigma <= 3.0 and self.runner_up_sigma > 3.0)


def locate_section(obs: Sequence[EdgeObservation], *, search_radius_blocks: float = 192.0, center_xz: tuple[float, float] | None = None) -> SectionFix | None:
    """The section column whose predicted visible intervals best match every observed edge."""
    if not obs:
        return None
    cx, cz = center_xz if center_xz is not None else obs[0].eye_xz
    r = int(math.ceil(search_radius_blocks / SECTION))
    i0, k0 = int(math.floor(cx / SECTION)), int(math.floor(cz / SECTION))
    scored: list[tuple[float, tuple[int, int]]] = []
    for i in range(i0 - r, i0 + r + 1):
        for k in range(k0 - r, k0 + r + 1):
            worst = 0.0
            ok = True
            for o in obs:
                lo = (i * SECTION, k * SECTION)
                if lo[0] <= o.eye_xz[0] <= lo[0] + SECTION and lo[1] <= o.eye_xz[1] <= lo[1] + SECTION:
                    ok = False  # the eye inside the section: always visible, no edges
                    break
                a, b = visible_interval(o.eye_xz, (i, k), o.hfov)
                for seen, pred in ((o.enter_yaw, a), (o.exit_yaw, b)):
                    if seen is not None:
                        worst = max(worst, abs(_wrap(seen - pred)) / o.sigma_deg)
            if ok:
                scored.append((worst, (i, k)))
    if not scored:
        return None
    scored.sort()
    best_s, best = scored[0]
    ru = scored[1] if len(scored) > 1 else None
    return SectionFix(best, (best[0] * SECTION + 8.0, best[1] * SECTION + 8.0), best_s, ru[1] if ru else None, ru[0] if ru else None)


__all__ = [
    "EdgeObservation",
    "SECTION",
    "SectionFix",
    "angular_extent",
    "bisect_edge",
    "hfov_deg",
    "locate_section",
    "transitions",
    "visible_interval",
]
