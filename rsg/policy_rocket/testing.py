"""Test doubles for the pointing controller (no torch, no weights, no SAM).

Frame sources come from :mod:`rsg.policy_vpt.testing` (``StaticFrameSource``).
"""

from __future__ import annotations

import time
from typing import Any, Callable, Sequence

import numpy as np

from rsg.motor.policy.actions import PolicyAction
from rsg.policy_vpt.decode import encode_factored

from .policy import RocketPolicy, RocketStep

Script = Sequence[PolicyAction] | Callable[[np.ndarray, int], "PolicyAction | tuple[PolicyAction, float]"]


class FakeRocketModel:
    """A :class:`~rsg.policy_rocket.policy.RocketModel` replaying scripted actions.

    ``script`` is a sequence of ``PolicyAction`` (encoded to VPT's factored layout so the real
    decoder runs) or a callable ``(img, step) -> action`` or ``-> (action, visibility)``.
    ``visibility`` (a float, a sequence or a callable ``step -> float``) is the auxiliary
    target-visibility output. Everything the skill feeds in is recorded."""

    name = "fake-rocket"

    def __init__(self, script: Script, *, visibility: float | Sequence[float] | Callable[[int], float] | None = 0.9, loop: bool = True, delay_s: float = 0.0) -> None:
        self.script = script
        self.visibility = visibility
        self.loop = loop
        self.delay_s = float(delay_s)
        self.seen: list[np.ndarray] = []
        self.prev: list[dict[str, Any] | None] = []
        self.goals: list[dict[str, Any]] = []
        self.memory_resets = 0
        self._i = 0

    def set_goal(self, goal_rgb: np.ndarray, goal_mask: np.ndarray, interaction: int, *, reset_memory: bool) -> None:
        assert goal_rgb.shape == (224, 224, 3) and goal_rgb.dtype == np.uint8
        assert goal_mask.shape == (224, 224) and set(np.unique(goal_mask)).issubset({0, 1})
        self.goals.append({"rgb": goal_rgb, "mask": goal_mask, "interaction": int(interaction), "reset_memory": reset_memory})
        if reset_memory:
            self.reset_memory()

    def reset_memory(self) -> None:
        self.memory_resets += 1

    def _vis(self, i: int) -> float | None:
        v = self.visibility
        if v is None or isinstance(v, (int, float)):
            return v
        if callable(v):
            return float(v(i))
        seq = list(v)
        return float(seq[min(i, len(seq) - 1)])

    def step(self, img: np.ndarray, prev_env: dict[str, Any] | None) -> RocketStep:
        assert img.shape == (224, 224, 3) and img.dtype == np.uint8
        self.seen.append(img)
        self.prev.append(prev_env)
        if self.delay_s:
            time.sleep(self.delay_s)
        vis = self._vis(self._i)
        if callable(self.script):
            out = self.script(img, self._i)
            if isinstance(out, tuple):
                out, vis = out
        else:
            seq = list(self.script)
            out = seq[self._i % len(seq) if self.loop else min(self._i, len(seq) - 1)]
        self._i += 1
        return RocketStep(factored=encode_factored(out), target_visible=vis, target_point=(0.5, 0.5), info={"fake": True})


class FakeSegmenter:
    """SAM stand-in: a filled box (for a box prompt) or a disc of ``radius_frac`` x image height
    around the point; ``score`` is reported as SAM's. ``mask_fn`` overrides both."""

    def __init__(self, *, score: float = 0.95, radius_frac: float = 0.06, mask_fn: Callable[[np.ndarray, Any, Any], np.ndarray] | None = None) -> None:
        self.score = float(score)
        self.radius_frac = float(radius_frac)
        self.mask_fn = mask_fn
        self.calls: list[dict[str, Any]] = []

    def __call__(self, frame_rgb: np.ndarray, xy: tuple[float, float] | None = None, *, box: tuple[float, float, float, float] | None = None) -> tuple[np.ndarray, float]:
        h, w = frame_rgb.shape[:2]
        self.calls.append({"shape": (h, w), "xy": xy, "box": box})
        if self.mask_fn is not None:
            return self.mask_fn(frame_rgb, xy, box).astype(bool), self.score
        m = np.zeros((h, w), bool)
        if box is not None:
            x0, y0, x1, y1 = (int(round(v)) for v in box)
            m[max(0, y0) : min(h, y1), max(0, x0) : min(w, x1)] = True
        else:
            assert xy is not None
            yy, xx = np.ogrid[:h, :w]
            r = max(2.0, self.radius_frac * h)
            m = (xx - xy[0]) ** 2 + (yy - xy[1]) ** 2 <= r * r
        return m, self.score


def fake_rocket_policy(script: Script, *, segmenter: FakeSegmenter | None = None, **kw: Any) -> tuple[RocketPolicy, FakeRocketModel, FakeSegmenter]:
    model_kw = {k: kw.pop(k) for k in ("visibility", "loop", "delay_s") if k in kw}
    model = FakeRocketModel(script, **model_kw)
    seg = segmenter or FakeSegmenter()
    return RocketPolicy(model=model, segmenter=seg, **kw), model, seg
