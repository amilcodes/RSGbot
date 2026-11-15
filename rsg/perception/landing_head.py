"""The landing strike's head detector (research loop 2026-11-08, docs/END_RESEARCH.md, E9-E11).

From the landing strike's stance (pit cell 1 east, 2 south of the End pillar, looking at the pillar's top: yaw 166,
pitch -42), a small CNN tells from the frame and its difference from the previous tick's whether the LANDING dragon's
head is within ~4.5 of the strike spot now (fire the waiting bed). Trained on bench frames labelled with the oracle head
(live/end/train_head_detector.py: the same architecture); the model file is operator data on the run machine
(RSG_LANDING_DETECTOR, default ~/rsg/live/end/head_det_v6.pt), never in a run's reach otherwise.

No magenta gate by default (2026-11-08, E12). The gate (the LANDING's breath particles at the head) was meant to rule
out far frames, but after a blast the smoke hides the breath: at the blast moments of the recorded landings the largest
blob was a median 20 px at 640x360, so a 150 px gate shut the detector exactly when the follow-ups were due (E10b 0 of 4,
END-58 one firing). Ungated at P >= 0.8 the bench killed 2 of 4 landings in 6 blasts (E12). A gate, when given, is in
640x360 pixels whatever the frame's size (live frames are 1280x720).

torch is imported only when a detector is loaded.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_PATH = "~/rsg/live/end/head_det_v8.pt"
# v8 (2026-11-15): v6's bench frames plus 23k oracle-aligned live ticks (live/end/live_align.py). On held-out live calls:
# P >= 0.8 on 42% of the head-near ticks (v6 2%), replayed fires a median 6.0 from the spot (v6 9.2). v6 (2026-11-09:
# bench frames under the live conditions; 97% of the bench's blast moments, 2 of 4 bench kills in the loop) caught
# almost nothing live. docs/END_RESEARCH.md
W, H = 160, 90
GATE_PX = 0.0  # off (E12); a gate is the largest magenta blob, in 640x360 pixels, under which nothing fires
GATE_REF_AREA = 640 * 360  # the gate's reference frame area


def magenta_area(img: np.ndarray, *, normalized: bool = False) -> float:
    """The largest magenta blob (dragon-breath particles) in a BGR frame, the boss bar and the hotbar masked; with
    ``normalized`` in 640x360 pixels whatever the frame's size."""
    import cv2

    h = img.shape[0]
    scale = GATE_REF_AREA / float(img.shape[0] * img.shape[1]) if normalized else 1.0
    m = cv2.inRange(cv2.cvtColor(img, cv2.COLOR_BGR2HSV), (140, 120, 110), (170, 255, 255))
    m[: int(h * 0.06)] = 0
    m[int(h * 0.88):] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    return float(max((int(a) for a in stats[1:, cv2.CC_STAT_AREA]), default=0)) * scale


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
        self.crop = float(ck.get("crop") or 1.0)  # the central fraction of the frame the model was trained on
        self.gate_px = gate_px
        self.path = str(p)
        self._prev: np.ndarray | None = None
        torch.set_num_threads(2)

    def reset(self) -> None:
        """Forget the previous frame (after a turn or a gap in ticks: the difference would be the camera's own motion)."""
        self._prev = None

    def p_near(self, img: np.ndarray) -> float:
        """The probability for one BGR frame (the next tick's frame after the previous call); 0 when a gate is set and
        not met, and for a two-frame model with no motion to read (the first frame after a reset, or a repeat)."""
        import cv2
        import torch

        if self.crop < 0.999:  # the frame's centre, as the model was trained (live/end/train_head_detector.py --crop)
            h, w = img.shape[:2]
            ch, cw = int(round(h * self.crop)), int(round(w * self.crop))
            img = img[(h - ch) // 2:(h - ch) // 2 + ch, (w - cw) // 2:(w - cw) // 2 + cw]
        x = (cv2.resize(img, (int(self.size[0]), int(self.size[1])), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0).transpose(2, 0, 1)
        prev, self._prev = self._prev, x
        if self.gate_px > 0 and magenta_area(img, normalized=True) < self.gate_px:
            return 0.0
        if self.pairs:
            # no motion, no reading: the first frame after a reset, or one equal to the previous (no new render), gives
            # the two-frame model a zero difference, which it reads as 'near' (live 2026-11-11: P >= 0.8 on 16% of the
            # first frames after a re-arm, 13% with the head > 6.5 out, against 0.3% of the other far frames; 13 of 48
            # live fires, a bed wasted a landing). The next frame pairs with this one.
            if prev is None or np.array_equal(x, prev):
                return 0.0
            x = np.concatenate([x, x - prev])
        with torch.no_grad():
            return float(torch.sigmoid(self.net(torch.tensor(x)[None])[0, 0]))


__all__ = ["DEFAULT_PATH", "GATE_PX", "GATE_REF_AREA", "LandingHeadDetector", "magenta_area"]
