"""rsg.policy_vpt.replay: virtual camera geometry, bark mask, closed-loop pan and overlays (no torch, no weights)."""

import math

import numpy as np
import pytest

from rsg.core.body import KeyState
from rsg.motor.policy.actions import PolicyAction
from rsg.policy_vpt.replay import VirtualCamera, birch_log_mask, pan_trial, render_overlay

cv2 = pytest.importorskip("cv2")


def _src(w=1440, h=872):
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = (40, 120, 60)  # saturated "grass"
    return img


def test_virtual_camera_centre_and_rotation_direction():
    vc = VirtualCamera(_src())
    h, w = vc.src.shape[:2]
    cx, cy = vc.centre_in_src(0.0, 0.0)
    assert abs(cx - w / 2) < 1e-6 and abs(cy - h / 2) < 1e-6
    rx, _ = vc.centre_in_src(10.0, 0.0)  # +yaw turns right
    _, dy = vc.centre_in_src(0.0, 10.0)  # +pitch looks down
    assert rx > w / 2 and dy > h / 2
    # the centre ray after a 10 deg yaw sits 10 deg from the source centre
    assert vc.angle_to(10.0, 0.0, w / 2, h / 2) == pytest.approx(10.0, abs=1e-6)
    view, outside = vc.render(0.0, 0.0)
    assert view.shape == (360, 640, 3) and outside == 0.0
    _, far = vc.render(60.0, 0.0)
    assert far > 0.2


def test_birch_mask_finds_a_wide_bright_grey_column_but_not_thin_text():
    img = _src()
    img[200:780, 900:1000] = (110, 110, 110)  # bark: unsaturated, bright, wide
    img[150:400, 20:400:6] = (220, 220, 220)  # F3-like thin strokes
    m = birch_log_mask(img)
    assert m[500, 950] == 255
    assert not m[150:400, 20:400].any()


class _TurnRight:
    """Turns right 2 deg per decision; attacks when the view centre is bright grey."""

    def __init__(self):
        self.resets = 0

    def reset(self):
        self.resets += 1

    def decide(self, img):
        c = img[60:68, 60:68].reshape(-1, 3).astype(int)
        on_grey = bool((np.ptp(c, axis=1) < 20).all() and c.mean() > 80)
        return PolicyAction(keys=KeyState(attack=on_grey), camera=(0.0 if on_grey else 2.0, 0.0)), 1.0


def test_pan_trial_reaches_a_log_to_the_right_and_attacks_on_it():
    img = _src()
    h, w = img.shape[:2]
    f = (h / 2) / math.tan(math.radians(55))
    x10 = int(w / 2 + f * math.tan(math.radians(10)))  # a column 10 deg right of centre
    img[150:780, x10 - 30 : x10 + 30] = (110, 110, 110)
    m = birch_log_mask(img)
    vc = VirtualCamera(img)
    r = _TurnRight()
    tr = pan_trial(r, vc, m, yaw0=0.0, pitch0=0.0, steps=20, seed=0)
    assert r.resets == 1
    assert tr["first_on_log_t"] is not None and tr["first_on_log_t"] <= 6
    assert tr["attack_on_log"] >= 0.8  # the mask counts a few px of tolerance at the edge
    assert tr["dist_end_deg"] < tr["dist0_deg"]
    still = pan_trial(None, vc, m, yaw0=0.0, pitch0=0.0, steps=5, seed=0, baseline="still")
    assert still["first_on_log_t"] is None and still["dist_end_deg"] == still["dist0_deg"]


def test_overlay_has_header_frame_and_key_panel():
    img = _src()
    a = PolicyAction(keys=KeyState(attack=True, forward=True), camera=(3.0, -1.0))
    out = render_overlay(img, [a, a], "title", width=720)
    assert out.shape[1] == 720 and out.shape[0] == 26 + int(round(720 * 872 / 1440)) + 70
