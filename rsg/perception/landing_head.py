"""The landing strike's head detector (research loop 2026-11-08, docs/END_RESEARCH.md, E9-E11).

From the landing strike's stance (pit cell 1 east, 2 south of the End pillar, looking at the pillar's top: yaw 166,
pitch -42), a small CNN tells from the frame and its difference from the previous tick's whether the LANDING dragon's
head is within ~4.5 of the strike spot now (fire the waiting bed). Trained on bench frames labelled with the oracle head
(live/end/train_head_detector.py: the same architecture); the model file is operator data on the run machine
(RSG_LANDING_DETECTOR, default ~/rsg/live/end/head_det_v3.pt), never in a run's reach otherwise. A magenta gate (the
LANDING's breath particles at the head: few past ~12 blocks) rules out far frames.

torch is imported only when a detector is loaded.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_PATH = "~/rsg/live/end/head_det_v3.pt"
W, H = 160, 90
GATE_PX = 150.0  # the largest magenta blob below this: no landing dragon near (bench E9c)


def magenta_area(img: np.ndarray) -> float:
    """The largest magenta blob (dragon-breath particles) in a BGR frame, the boss bar and the hotbar masked."""
    import cv2

    h = img.shape[0]
    m = cv2.inRange(cv2.cvtColor(img, cv2.COLOR_BGR2HSV), (140, 120, 110), (170, 255, 255))
    m[: int(h * 0.06)] = 0
    m[int(h * 0.88):] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    return float(max((int(a) for a in stats[1:, cv2.CC_STAT_AREA]), default=0))


def _net(channels: int) -> Any:
    from torch import nn

    class Net(nn.Module):
        def __init__(self) -> None:
            super().__init__()

            def block(i: int, o: int) -> nn.Sequential:
                return nn.Sequential(nn.Conv2d(i, o, 3, padding=1), nn.BatchNorm2d(o), nn.ReLU(), nn.MaxPool2d(2))

            self.body = nn.Sequential(block(channels, 16), block(16, 32), block(32, 48), block(48, 64), nn.AdaptiveAvgPool2d((3, 5)))
            self.head = nn.Sequential(nn.Flatten(), nn.Linear(64 * 15, 64), nn.ReLU(), nn.Linear(64, 2))

        def forward(self, x: Any) -> Any:
            return self.head(self.body(x))

    return Net()


class LandingHeadDetector:
    """P(the head is within ~4.5 of the strike spot) per frame; keeps the previous frame for the two-frame models."""

    def __init__(self, path: str | None = None, *, threshold: float | None = None, gate_px: float = GATE_PX) -> None:
        import torch

        p = Path(os.path.expanduser(path or os.environ.get("RSG_LANDING_DETECTOR", DEFAULT_PATH)))
        ck = torch.load(p, map_location="cpu")
        self.pairs = bool(ck.get("pairs"))
        self.net = _net(6 if self.pairs else 3)
        self.net.load_state_dict(ck["state"])
        self.net.eval()
        self.threshold = float(threshold if threshold is not None else ck.get("threshold", 0.8))
        self.size = tuple(ck.get("size") or (W, H))  # the model's input size (W, H)
        self.gate_px = gate_px
        self.path = str(p)
        self._prev: np.ndarray | None = None
        torch.set_num_threads(2)

    def reset(self) -> None:
        """Forget the previous frame (after a turn or a gap in ticks: the difference would be the camera's own motion)."""
        self._prev = None

    def p_near(self, img: np.ndarray) -> float:
        """The probability for one BGR frame (the next tick's frame after the previous call); 0 when the gate is not met."""
        import cv2
        import torch

        x = (cv2.resize(img, (int(self.size[0]), int(self.size[1])), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0).transpose(2, 0, 1)
        prev, self._prev = self._prev, x
        if magenta_area(img) < self.gate_px:
            return 0.0
        if self.pairs:
            x = np.concatenate([x, x - (prev if prev is not None else x)])
        with torch.no_grad():
            return float(torch.sigmoid(self.net(torch.tensor(x)[None])[0, 0]))


__all__ = ["DEFAULT_PATH", "GATE_PX", "LandingHeadDetector", "magenta_area"]
