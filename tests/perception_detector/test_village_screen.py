"""Village screener labels and head (rsg/perception/village_screen.py)."""
from __future__ import annotations

import numpy as np

from rsg.perception.village_screen import Head, fit_head, horizontal_fov, sample_label, screen, view_labels

YAWS = [0.0, 45.0, 90.0, 135.0, -180.0, -135.0, -90.0, -45.0]


def _meta(villages: list[dict]) -> dict:
    return {"yaws": YAWS, "fov_v": 70.0, "aspect": 16 / 9, "villages": villages}


def test_horizontal_fov_from_the_vertical_setting():
    assert abs(horizontal_fov(70.0, 16 / 9) - 102.4) < 0.5
    assert abs(horizontal_fov(90.0, 1.0) - 90.0) < 1e-6


def test_a_village_due_west_and_close_marks_the_west_views_and_leaves_the_rest_ambiguous():
    m = _meta([{"dist": 40.0, "bearing": 90.0, "span": [80.0, 100.0], "inside": False}])
    lab = view_labels(m)
    assert lab[2] == 1 and lab[1] == 1 and lab[3] == 1  # 90, plus 45 and 135 (the view is ~82 degrees wide at 0.8)
    assert lab[6] is None and lab[0] is None  # east and south: a village is near, so not clean negatives
    assert sample_label(m) == 1


def test_no_village_within_160_is_negative_and_one_at_120_is_ambiguous():
    assert view_labels(_meta([])) == [0] * 8 and sample_label(_meta([])) == 0
    m = _meta([{"dist": 120.0, "bearing": 0.0, "span": [-10.0, 10.0], "inside": False}])
    assert view_labels(m) == [None] * 8 and sample_label(m) is None


def test_inside_a_village_every_view_counts():
    m = _meta([{"dist": 0.0, "bearing": 10.0, "span": [-170.0, 170.0], "inside": True}])
    assert view_labels(m) == [1] * 8


def test_a_span_across_the_back_seam_meets_the_north_view():
    m = _meta([{"dist": 50.0, "bearing": 175.0, "span": [165.0, 185.0], "inside": False}])
    assert view_labels(m)[4] == 1  # yaw -180 == 180


def test_the_head_learns_a_separable_direction_and_screens_on_the_best_view():
    rng = np.random.default_rng(0)
    pos = rng.normal(0, 1, (60, 8)) + np.array([3.0] + [0.0] * 7)
    neg = rng.normal(0, 1, (60, 8)) - np.array([3.0] + [0.0] * 7)
    w, b = fit_head(np.vstack([pos, neg]).astype(np.float32), np.array([1] * 60 + [0] * 60))
    h = Head(w, b, 0.5)
    commit, best, per = screen(h, np.vstack([neg[:7], pos[:1]]).astype(np.float32))
    assert commit and best > 0.5 and len(per) == 8
    assert not screen(h, neg[:8].astype(np.float32))[0]
