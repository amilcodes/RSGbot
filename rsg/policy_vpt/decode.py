"""VPT's factored action (MineRL layout) -> our :class:`~rsg.motor.policy.actions.PolicyAction`.

The model's joint head (8641 button combinations x 121 camera combinations) is sampled by the
vendored ``pi_head`` and mapped back to the factored form by ``CameraHierarchicalMapping.
to_factored``: ``{"buttons": (20,) 0/1 in VPT's Buttons.ALL order, "camera": (2,) bin
indices [pitch, yaw]}``. This module decodes that in plain numpy:

* buttons are held states per tick (``attack`` held across ticks mines; 0->1 is a key-down);
* ``hotbar.N`` (1-9) becomes ``hotbar=N-1``; VPT never emits Esc, swapHands or pickItem;
* the camera bins are VPT's mu-law bins (maxval 10, binsize 2, mu 10): 0, +-0.62, +-1.61,
  +-3.22, +-5.81, +-10 degrees per tick. MineRL's camera is ``[pitch, yaw]`` with positive
  pitch looking down and positive yaw turning right, the F3 convention, so ``d_yaw = deg[1]``
  and ``d_pitch = deg[0]``.

Degrees reach the mouse through the body's calibrated aim gain (``AimGain.counts``). On this
machine the calibration is 6.667 counts per degree (0.15 deg per count), exactly VPT's
contractor ``CAMERA_SCALER = 360 / 2400`` at sensitivity 0.5, so one model degree is one game
degree; :func:`camera_counts` reports the counts a decoded action sends.
"""

from __future__ import annotations

from typing import Any, Mapping

import numpy as np

from rsg.core.body import KeyState
from rsg.motor.policy.actions import CameraQuantizer, PolicyAction

VPT_BUTTONS: tuple[str, ...] = (
    "attack",
    "back",
    "forward",
    "jump",
    "left",
    "right",
    "sneak",
    "sprint",
    "use",
    "drop",
    "inventory",
) + tuple(f"hotbar.{i}" for i in range(1, 10))
"""``vpt_lib.actions.Buttons.ALL`` (checked against the vendored code by the tests)."""

VPT_CAMERA = CameraQuantizer(max_deg=10.0, bin_deg=2.0, mu=10.0)
"""VPT's ``ACTION_TRANSFORMER_KWARGS``: mu-law, maxval 10, binsize 2, mu 10 (11 bins)."""

VPT_DEG_PER_COUNT = 360.0 / 2400.0
"""OpenAI's contractor recordings: ``CAMERA_SCALER`` at mouse sensitivity 0.5."""

_HELD = ("attack", "back", "forward", "jump", "left", "right", "sneak", "sprint", "use")


def _vec(x: Any, n: int, what: str) -> np.ndarray:
    a = np.asarray(x).reshape(-1)
    if a.shape[0] != n:
        raise ValueError(f"{what}: expected {n} values, got shape {np.asarray(x).shape}")
    return a


def decode_factored(factored: Mapping[str, Any], *, camera: CameraQuantizer = VPT_CAMERA) -> PolicyAction:
    """``{"buttons": (20,), "camera": (2,) [pitch_bin, yaw_bin]}`` (leading batch dims of 1 allowed)."""
    b = _vec(factored["buttons"], len(VPT_BUTTONS), "buttons").astype(np.int64) != 0
    cam = _vec(factored["camera"], 2, "camera").astype(np.int64)
    named = dict(zip(VPT_BUTTONS, (bool(x) for x in b)))
    hot = next((i for i in range(9) if named[f"hotbar.{i + 1}"]), None)
    deg = camera.decode(cam)
    return PolicyAction(
        keys=KeyState(**{k: named[k] for k in _HELD}),
        camera=(float(deg[1]), float(deg[0])),
        hotbar=hot,
        drop=named["drop"],
        inventory=named["inventory"],
    )


def encode_factored(action: PolicyAction, *, camera: CameraQuantizer = VPT_CAMERA) -> dict[str, np.ndarray]:
    """Inverse of :func:`decode_factored` up to camera binning (tests, offline comparisons)."""
    keys = action.keys.model_dump()
    out = np.zeros(len(VPT_BUTTONS), dtype=np.int64)
    for i, name in enumerate(VPT_BUTTONS):
        if name in _HELD:
            out[i] = int(bool(keys[name]))
        elif name == "drop":
            out[i] = int(action.drop)
        elif name == "inventory":
            out[i] = int(action.inventory)
        else:
            out[i] = int(action.hotbar == int(name.split(".")[1]) - 1)
    bins = camera.encode(np.asarray([action.d_pitch, action.d_yaw], dtype=np.float64))
    return {"buttons": out, "camera": bins.astype(np.int64)}


def camera_counts(action: PolicyAction, counts_per_degree_yaw: float, counts_per_degree_pitch: float) -> tuple[float, float]:
    """Mouse counts the body sends for the action's camera delta (before sub-count accumulation)."""
    return action.d_yaw * counts_per_degree_yaw, action.d_pitch * counts_per_degree_pitch


def gain_matches_vpt(counts_per_degree: float, *, rel_tol: float = 0.05) -> bool:
    """Whether a calibrated gain gives VPT's 0.15 deg/count (the camera bins then mean game degrees)."""
    expected = 1.0 / VPT_DEG_PER_COUNT
    return abs(counts_per_degree - expected) <= rel_tol * expected
