"""MobNet: a small CenterNet-style mob detector for the fight loop (rsg/commander/fight.py).

A ResNet-50 trunk (ImageNet weights from the local torch cache, no download) to layer3 (stride 16), upsampled and
fused with layer1 (stride 4); heads at stride 4: one heatmap per class (sigmoid), box width/height (log pixels) and
the sub-cell centre offset. Trained on frames labelled by the practice mod's own projection of every entity
(scripts/collect_mob_frames.py, scripts/train_mobnet.py). Classes: rsg.perception.mobnet.CLASSES.

``MobDetector(path).detect(rgb)`` -> [Detection(cls, score, box)] in the frame's own pixels.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

CLASSES = ["zombie", "skeleton", "spider", "creeper", "enderman", "witch", "passive"]
HOSTILE = frozenset(CLASSES[:6])
HEIGHTS = {"zombie": 1.95, "skeleton": 1.99, "spider": 0.9, "creeper": 1.7, "enderman": 2.9, "witch": 1.95, "passive": 1.0}
WIDTHS = {"spider": 1.4}
IN_W, IN_H = 416, 256  # network input (the 16:10 game frame, letterboxed)
STRIDE = 4


def build(num_classes: int = len(CLASSES), pretrained: bool = True) -> Any:
    import torch
    from torch import nn
    import torchvision

    class Net(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            r = torchvision.models.resnet50(weights=None)
            if pretrained:
                ck = Path.home() / ".cache/torch/hub/checkpoints/resnet50-0676ba61.pth"
                if ck.exists():
                    r.load_state_dict(torch.load(ck, map_location="cpu"))
            self.stem = nn.Sequential(r.conv1, r.bn1, r.relu, r.maxpool)
            self.l1, self.l2, self.l3 = r.layer1, r.layer2, r.layer3
            self.lat3 = nn.Conv2d(1024, 128, 1)
            self.lat2 = nn.Conv2d(512, 128, 1)
            self.lat1 = nn.Conv2d(256, 128, 1)
            self.fuse = nn.Sequential(nn.Conv2d(128, 128, 3, padding=1), nn.BatchNorm2d(128), nn.ReLU(inplace=True))

            def head(c: int, bias: float = 0.0) -> nn.Module:
                h = nn.Sequential(nn.Conv2d(128, 64, 3, padding=1), nn.ReLU(inplace=True), nn.Conv2d(64, c, 1))
                nn.init.constant_(h[-1].bias, bias)
                return h

            self.hm = head(num_classes, -2.19)  # the focal-loss prior (p = 0.1)
            self.wh = head(2)
            self.off = head(2)

        def forward(self, x: Any) -> tuple[Any, Any, Any]:
            import torch.nn.functional as F

            c1 = self.l1(self.stem(x))
            c2 = self.l2(c1)
            c3 = self.l3(c2)
            p = self.lat3(c3)
            p = F.interpolate(p, size=c2.shape[-2:], mode="nearest") + self.lat2(c2)
            p = F.interpolate(p, size=c1.shape[-2:], mode="nearest") + self.lat1(c1)
            p = self.fuse(p)
            return self.hm(p), self.wh(p), self.off(p)

    return Net()


def letterbox(rgb: np.ndarray) -> tuple[np.ndarray, float, float, float]:
    """(IN_H x IN_W x 3 float image, scale, pad_x, pad_y): the frame resized to fit, centred."""
    import cv2

    h, w = rgb.shape[:2]
    s = min(IN_W / w, IN_H / h)
    nw, nh = int(round(w * s)), int(round(h * s))
    px, py = (IN_W - nw) / 2.0, (IN_H - nh) / 2.0
    canvas = np.zeros((IN_H, IN_W, 3), np.uint8)
    canvas[int(py):int(py) + nh, int(px):int(px) + nw] = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
    return canvas, s, px, py


MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)


def to_tensor(img: np.ndarray) -> Any:
    import torch

    x = (img.astype(np.float32) / 255.0 - MEAN) / STD
    return torch.from_numpy(x.transpose(2, 0, 1).copy())


@dataclass
class Detection:
    cls: str
    score: float
    box: tuple[float, float, float, float]  # x0, y0, x1, y1 in the frame's pixels

    @property
    def center(self) -> tuple[float, float]:
        return (self.box[0] + self.box[2]) / 2.0, (self.box[1] + self.box[3]) / 2.0


def decode(hm: Any, wh: Any, off: Any, *, k: int = 20, thresh: float = 0.3) -> list[tuple[int, float, float, float, float, float]]:
    """(class, score, cx, cy, w, h) in network-input pixels, from one image's head outputs (C,H,W tensors)."""
    import torch
    import torch.nn.functional as F

    heat = torch.sigmoid(hm)
    peaks = (F.max_pool2d(heat[None], 3, stride=1, padding=1)[0] == heat).float() * heat
    c, h, w = peaks.shape
    scores, idx = peaks.reshape(-1).topk(min(k, peaks.numel()))
    out = []
    for s, i in zip(scores.tolist(), idx.tolist()):
        if s < thresh:
            break
        cls, rem = divmod(i, h * w)
        y, x = divmod(rem, w)
        ox, oy = off[0, y, x].item(), off[1, y, x].item()
        bw, bh = math.exp(wh[0, y, x].item()), math.exp(wh[1, y, x].item())
        out.append((cls, s, (x + ox) * STRIDE, (y + oy) * STRIDE, bw, bh))
    return out


class MobDetector:
    """The trained MobNet for inference (MPS when available)."""

    def __init__(self, path: str | Path, *, device: str | None = None, thresh: float = 0.3) -> None:
        import torch

        self.device = device or ("mps" if torch.backends.mps.is_available() else "cpu")
        self.net = build(pretrained=False)
        self.net.load_state_dict(torch.load(path, map_location="cpu"))
        self.net.eval().to(self.device)
        self.thresh = thresh

    def detect(self, rgb: np.ndarray) -> list[Detection]:
        import torch

        img, s, px, py = letterbox(rgb)
        with torch.inference_mode():
            hm, wh, off = self.net(to_tensor(img)[None].to(self.device))
        out = []
        for cls, score, cx, cy, bw, bh in decode(hm[0].cpu(), wh[0].cpu(), off[0].cpu(), thresh=self.thresh):
            x0, y0 = (cx - bw / 2 - px) / s, (cy - bh / 2 - py) / s
            x1, y1 = (cx + bw / 2 - px) / s, (cy + bh / 2 - py) / s
            out.append(Detection(CLASSES[cls], float(score), (x0, y0, x1, y1)))
        return out
