"""The client's vertical FOV measured from pixels: two frames a known pitch change apart.

Why: every pixel-to-angle step (the vision spotter's targets, screen aims, hazard and detector
projections) uses the FOV the run *declares* (the client profile's ``fov_normal``, or what
``set_fov`` left). If the client renders another FOV, every off-centre aim is wrong by the ratio
of the focal lengths. Live micro-bench T1 2026-10-06: the profile declared 110 (Quake Pro) while
the practice client still ran the default 70, so spotter targets were aimed about twice as far
off-centre as they were and hit leaves, grass or snow instead of the trunk.

How: the camera pitches down by ``d`` degrees (read exactly on F3 before and after). A pure
camera rotation maps frame A onto frame B by the homography ``K R K^-1`` (``K``: the pinhole
intrinsics with focal length ``f = (H / 2) / tan(vfov / 2)``, ``R``: the pitch rotation), with
no parallax whatever the scene depth. Frame A is warped for each candidate FOV and compared with
frame B (normalised cross-correlation) over a crop beside the crosshair; the best FOV wins
(a coarse scan, then a fine one). Pixels only: a human-analogous measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

CROP_X = (0.55, 0.72)  # right of the crosshair, left of the held item; F3's right column sits above
CROP_Y = (0.22, 0.80)  # about the centre row; the hotbar sits below, F3 lines end left of the crop
FOV_RANGE = (20.0, 150.0)  # vertical FOV search range (the slider covers 30-110; dynamic FOV scales it)
WORK_WIDTH = 720  # frames are downscaled to this width first (speed; the FOV is scale-free)


@dataclass(frozen=True)
class FovEstimate:
    vfov_deg: float | None
    score: float  # best normalised cross-correlation (-1..1)
    margin: float  # best score minus the best score more than 10 degrees away (peak distinctness)
    dpitch_deg: float
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.vfov_deg is not None


def _gray(px: np.ndarray, width: int) -> np.ndarray:
    g = px if px.ndim == 2 else cv2.cvtColor(np.ascontiguousarray(px[..., :3]), cv2.COLOR_BGR2GRAY)
    h, w = g.shape[:2]
    if w > width:
        g = cv2.resize(g, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)
    return g.astype(np.float32)


def pitch_homography(w: int, h: int, vfov_deg: float, dpitch_deg: float) -> np.ndarray:
    """Pixel map from a view to the same view pitched ``dpitch_deg`` further down (F3 pitch: + = down)."""
    f = (h / 2.0) / math.tan(math.radians(vfov_deg) / 2.0)
    k = np.array([[f, 0.0, w / 2.0], [0.0, f, h / 2.0], [0.0, 0.0, 1.0]])
    d = math.radians(dpitch_deg)
    # camera frame x right, y down, z forward; world = R(p) cam, so cam_B = R(p_A - p_B) cam_A
    c, s = math.cos(-d), math.sin(-d)
    r = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
    return k @ r @ np.linalg.inv(k)


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    den = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / den) if den > 1e-6 else -1.0


def estimate_vfov(a: np.ndarray, b: np.ndarray, dpitch_deg: float, *, min_score: float = 0.5, min_margin: float = 0.05, min_dpitch_deg: float = 3.0) -> FovEstimate:
    """Vertical FOV from frame ``a`` and frame ``b`` taken ``dpitch_deg`` further down (BGR or
    gray, same size). ``vfov_deg`` is None when the measurement is not trustworthy (a texture-poor
    or changing scene, too small a turn)."""
    if a.shape[:2] != b.shape[:2]:
        return FovEstimate(None, -1.0, 0.0, dpitch_deg, "frame sizes differ")
    if abs(dpitch_deg) < min_dpitch_deg:
        return FovEstimate(None, -1.0, 0.0, dpitch_deg, f"pitch change {dpitch_deg:.1f} too small")
    ga, gb = _gray(a, WORK_WIDTH), _gray(b, WORK_WIDTH)
    h, w = ga.shape[:2]
    x0, x1 = int(CROP_X[0] * w), int(CROP_X[1] * w)
    y0, y1 = int(CROP_Y[0] * h), int(CROP_Y[1] * h)
    crop_b = gb[y0:y1, x0:x1]
    if float(crop_b.std()) < 2.0:
        return FovEstimate(None, -1.0, 0.0, dpitch_deg, "texture-poor view")
    ones = np.ones_like(ga)

    def score(vfov: float) -> float:
        hm = pitch_homography(w, h, vfov, dpitch_deg)
        wa = cv2.warpPerspective(ga, hm, (w, h), flags=cv2.INTER_LINEAR, borderValue=0)
        valid = cv2.warpPerspective(ones, hm, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)[y0:y1, x0:x1] > 0.5
        if valid.mean() < 0.6:
            return -1.0
        return _ncc(wa[y0:y1, x0:x1][valid], crop_b[valid])

    coarse = {float(v): score(float(v)) for v in np.arange(FOV_RANGE[0], FOV_RANGE[1] + 0.1, 2.0)}
    best = max(coarse, key=lambda v: coarse[v])
    fine = {float(v): score(float(v)) for v in np.arange(best - 2.0, best + 2.01, 0.25)}
    best = max(fine, key=lambda v: fine[v])
    top = fine[best]
    far = max((s for v, s in coarse.items() if abs(v - best) > 10.0), default=-1.0)
    margin = top - far
    if top < min_score:
        return FovEstimate(None, top, margin, dpitch_deg, f"weak match {top:.2f} (texture-poor or moving scene)")
    if margin < min_margin:
        return FovEstimate(None, top, margin, dpitch_deg, f"ambiguous match (margin {margin:.3f})")
    return FovEstimate(round(best, 1), top, margin, dpitch_deg, "")


__all__ = ["FovEstimate", "estimate_vfov", "pitch_homography"]
