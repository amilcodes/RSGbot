"""pie_scan's precise bearing and position (rsg/commander/direct2_skill.py). The user 2026-10-22: locate the fortress on
every arrival in the Nether, "algorithmically nail it down to max precision". A spawner or chest is drawn (the chart's
gameRenderer > level > entities > blockentities share) only while inside the view frustum: the yaw window where it
draws is centred on it, its edges are bisected, and two bearings from points apart cross at it."""
from __future__ import annotations

import math

import pytest

from rsg.commander.direct2_skill import cross_bearings, refine_window, visible_runs
from rsg.core.units import wrap_degrees


@pytest.mark.parametrize("target,half", [(37.0, 68.0), (-171.0, 68.0), (5.0, 50.0), (-95.0, 80.0)])
async def test_the_window_centre_is_the_bearing_within_three_degrees(target: float, half: float):
    def drawn(yaw: float) -> bool:
        return abs(wrap_degrees(yaw - target)) <= half

    async def probe(yaw: float) -> bool:
        return drawn(yaw)

    y0, step = 12.0, 45.0
    coarse = [drawn(wrap_degrees(y0 + k * step)) for k in range(8)]
    runs = visible_runs(coarse)
    assert runs, coarse
    i0, length = runs[0]
    left, right, bearing = await refine_window(probe, wrap_degrees(y0 + i0 * step), length, step)
    assert abs(wrap_degrees(bearing - target)) <= 3.0, (bearing, target, left, right)


def test_runs_wrap_round_and_need_an_edge():
    assert visible_runs([True, False, False, False, False, False, True, True]) == [(6, 3)]
    assert visible_runs([False] * 8) == [] and visible_runs([True] * 8) == []


def test_two_bearings_cross_at_the_structure():
    tx, tz = 140.0, -60.0

    def bearing(x: float, z: float) -> float:
        return math.degrees(math.atan2(-(tx - x), tz - z))

    at = cross_bearings((0.0, 0.0, bearing(0.0, 0.0)), (10.0, 35.0, bearing(10.0, 35.0)))
    assert at is not None and math.hypot(at[0] - tx, at[1] - tz) < 0.5, at
    assert cross_bearings((0.0, 0.0, 30.0), (5.0, 5.0, 31.0)) is None  # nearly parallel: no fix


def test_the_boost_guard_reads_the_frame_rate_through_the_skills_body_facade():
    """Live 2026-10-22: the skill's body is a LeasedBody; reading body.controller found nothing, the guard saw an unknown
    frame rate and boosted the software renderer (~6 fps) to render distance 16."""
    from types import SimpleNamespace

    from rsg.commander.direct2_skill import client_fps
    from rsg.core.bodylock import LeasedBody

    raw = SimpleNamespace(client_fps=lambda: 6.0)
    lease = SimpleNamespace(_lock=SimpleNamespace(raw_body=raw), active=True, check=lambda: None)
    assert client_fps(LeasedBody(lease)) == 6.0  # type: ignore[arg-type]
    assert client_fps(SimpleNamespace()) is None


def test_the_drawn_threshold_needs_a_clear_contrast():
    """Live probe 2026-10-16 toward a bastion: ~6% facing away, ~19-20% across the arc toward it (block entities' share of
    the entities section; never zero, so "listed or not" cannot be the test)."""
    from rsg.commander.direct2_skill import be_threshold

    toward = [6.15, 6.06, 4.91, 6.78, 19.51, 19.78, 19.47, 19.18]
    cut = be_threshold(toward)
    assert cut is not None and 6.8 < cut < 19.1
    assert be_threshold([29.99, 28.49, 27.05, 26.57, 25.75, 25.43, 25.35, 25.2]) is None  # a drifting average: no direction


def test_a_soft_edge_does_not_pull_the_bearing():
    """Live bench 2026-10-22 at box A (the bastion at -25): four scans, the right edge at 42-45 every time and the left at
    -42, -39, -126 and -79; the bearing from the sharp right edge is about -26 each time."""
    from rsg.commander.direct2_skill import edge_bearing

    for left, right, lj, rj in ((-42, 42, 2.0, 9.0), (-39, 45, 1.5, 8.0), (-126, 42, 3.0, 10.0), (-79, 42, 2.0, 9.5)):
        b, how = edge_bearing(left, right, lj, rj)
        assert abs(b - (-25.0)) <= 5.0, (left, right, b, how)
    b, how = edge_bearing(-93.0, 43.0, 8.0, 9.0)  # both edges where one structure would put them: averaged
    assert how == "both edges" and abs(b - (-25.0)) <= 1.0, (b, how)


async def test_edges_bisect_a_frustum_with_their_jumps():
    from rsg.commander.direct2_skill import refine_edges

    target, half = -25.0, 68.0

    async def share(yaw: float) -> float:
        return 19.0 if abs(wrap_degrees(yaw - target)) <= half else 6.0

    left, right, lj, rj = await refine_edges(share, -90.0, 3, 45.0, 12.5)
    assert abs(wrap_degrees(left) - (target - half)) <= 3.0 and abs(wrap_degrees(right) - (target + half)) <= 3.0, (left, right)
    assert lj > 10 and rj > 10
