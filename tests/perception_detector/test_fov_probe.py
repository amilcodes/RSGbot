"""The pixel FOV probe (rsg.perception.calibration.fov_probe) on synthetic views of a scene at
infinity: two frames a known pitch change apart must give back the FOV they were rendered with.
Live micro-bench T1 2026-10-06: the profile declared FOV 110 while the client rendered 70."""

from __future__ import annotations

import math

import numpy as np
import pytest

from rsg.perception.calibration.fov_probe import estimate_vfov, pitch_homography


def _render(w: int, h: int, vfov: float, pitch_deg: float, yaw_deg: float = 0.0) -> np.ndarray:
    """A textured sky-sphere seen by a pinhole camera (pitch + = down), uint8 gray."""
    f = (h / 2.0) / math.tan(math.radians(vfov) / 2.0)
    u, v = np.meshgrid(np.arange(w) + 0.5 - w / 2.0, np.arange(h) + 0.5 - h / 2.0)
    p = math.radians(pitch_deg)
    # camera frame: x right, y down, z forward; pitch down rotates about x
    x, y, z = u, v, np.full_like(u, f)
    y2 = y * math.cos(p) + z * math.sin(p)
    z2 = -y * math.sin(p) + z * math.cos(p)
    az = np.arctan2(x, z2) + math.radians(yaw_deg)
    el = np.arctan2(y2, np.hypot(x, z2))
    # blocky random texture in angle space (0.25 degree cells), like distant terrain
    rng = np.random.default_rng(7)
    tex = rng.uniform(0, 255, size=(1440, 1440))
    ia = ((np.degrees(az) + 180.0) * 4.0).astype(int) % 1440
    ie = ((np.degrees(el) + 90.0) * 4.0).astype(int) % 1440
    img = tex[ie, ia]
    return img.astype(np.uint8)


@pytest.mark.parametrize("vfov", [70.0, 90.0, 110.0])
def test_the_probe_recovers_the_rendered_fov(vfov: float) -> None:
    w, h = 960, 582
    a = _render(w, h, vfov, 15.0)
    b = _render(w, h, vfov, 21.0)
    est = estimate_vfov(a, b, 6.0)
    assert est.ok, est
    assert est.vfov_deg == pytest.approx(vfov, abs=3.0)
    assert est.score > 0.6 and est.margin > 0.05


def test_70_and_110_are_told_apart_and_weak_views_are_refused() -> None:
    w, h = 960, 582
    e70 = estimate_vfov(_render(w, h, 70.0, 10.0), _render(w, h, 70.0, 16.0), 6.0)
    e110 = estimate_vfov(_render(w, h, 110.0, 10.0), _render(w, h, 110.0, 16.0), 6.0)
    assert abs(e70.vfov_deg - e110.vfov_deg) > 30.0
    flat = np.full((h, w), 128, np.uint8)
    assert not estimate_vfov(flat, flat, 8.0).ok
    assert not estimate_vfov(flat, flat, 1.0).ok  # pitch change too small to measure


def test_the_homography_moves_the_centre_up_by_f_tan_d() -> None:
    w, h, d = 960, 582, 6.0
    for vfov in (70.0, 110.0):
        f = (h / 2.0) / math.tan(math.radians(vfov) / 2.0)
        p = pitch_homography(w, h, vfov, d) @ np.array([w / 2.0, h / 2.0, 1.0])
        assert p[0] / p[2] == pytest.approx(w / 2.0) and p[1] / p[2] == pytest.approx(h / 2.0 - f * math.tan(math.radians(d)))
