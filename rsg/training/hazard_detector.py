"""The hazard detector: a compact anchor-free detector in plain torch for the danger sentinel.

Why: the sentinel (``rsg.supervisor.sentinel``) and the reflexes read fireballs, blazes, ghasts,
piglins and lava from ``view.detections`` / ``view.hazards``; today those come from classical
pixel tests and subtitles only. This module trains the learned detector the runtime already has
a slot for (``rsg.perception.detector.runtime.TorchDetector``, ``models.detector_runtime=torch``),
without any download (no pretrained weights, no ultralytics, no torchvision):

* :func:`hazard_class_map`: the 15 classes (``HAZARD_CLASSES``) as a runtime ``ClassMap``
  (``yolo_v8`` output, per-class thresholds, entity names for distance facts, hazard kinds);
* :func:`build_hazard_net`: ~0.2 M parameters; depthwise-separable backbone to stride 32, a
  two-level top-down neck, one shared head on strides 8 and 16 (stride 8 for far fireballs and
  arrows: a fireball 30 blocks away is ~6 px on a 512 px input);
* target assignment (:func:`assign_level`): every cell whose centre lies in the central region of
  a box (half-size max(stride/2, box/4)) on a level whose size range holds the box, plus the cell
  holding the box centre; ties go to the smaller box. Box = centre offset + log size in stride units;
* loss: sigmoid focal loss (classes) + GIoU + L1 (boxes), normalised by positives;
* :class:`YoloHazardDataset`: reads ``detector_train.export_yolo_dataset`` output (the shared
  YOLO export of practice-label episodes), letterboxed with the runtime's own ``letterbox``;
  train-time crop-zoom, horizontal flip and brightness / contrast / gamma jitter;
* :func:`train_hazard_detector`: AdamW + warm-up + cosine; refuses to start, and stops with a
  checkpoint, while the memory gate (:func:`check_memory`, program rule: free >= 25 % and swap
  free >= 2 GB while the live game runs) is closed;
* :func:`evaluate_hazard_detector`: per-class AP / recall at IoU 0.5 through the shared
  ``evaluate_detections`` on held-out images in ORIGINAL pixels, plus per-image latency;
* :func:`export_hazard_detector`: TorchScript whose output is the runtime's ``yolo_v8`` layout
  ``(1, 4 + nc, N)`` (cx, cy, w, h in input pixels, then class scores), its class map and a
  MANIFEST (sha256, metrics, parity error between eager and scripted outputs).

:func:`make_synthetic_dataset` draws labelled shapes for SMOKE tests of the pipeline only; its
numbers say nothing about real frames. Real data comes from :mod:`rsg.training.hazard_collect`.

CLI: ``python -m rsg.training.hazard_detector {gate,synth,train,eval,export,smoke} ...``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.observation import HazardKind
from rsg.perception.detector.boxes import nms
from rsg.perception.detector.class_map import ClassMap, ClassSpec, OutputFormat
from rsg.perception.detector.runtime import decode_yolo_v8, letterbox

from .detector_train import DetectionEval, GtBox, PredBox, evaluate_detections
from .torch_models import require_torch

__all__ = [
    "DEFAULT_INPUT_SIZE",
    "HAZARD_CLASSES",
    "STRIDES",
    "HazardEvalReport",
    "HazardTrainConfig",
    "MemoryGate",
    "MemoryGateClosed",
    "TrainReport",
    "YoloHazardDataset",
    "assign_level",
    "build_export_module",
    "build_hazard_net",
    "check_memory",
    "evaluate_hazard_detector",
    "export_hazard_detector",
    "hazard_class_map",
    "hazard_loss",
    "load_checkpoint",
    "make_synthetic_dataset",
    "parse_memory_pressure",
    "parse_swap_free_mb",
    "postprocess",
    "train_hazard_detector",
]

COMPONENT = "training.hazard_detector"

HAZARD_CLASSES: tuple[tuple[str, str | None, HazardKind | None, float | None], ...] = (
    # (Detection.cls, entity name for height facts, hazard kind, per-class min score)
    ("entity.minecraft.ghast", "ghast", None, None),
    ("entity.minecraft.fireball", "fireball", None, 0.25),  # small and critical: a lower threshold
    ("entity.minecraft.blaze", "blaze", None, None),
    ("entity.minecraft.small_fireball", "small_fireball", None, 0.25),
    ("entity.minecraft.piglin", "piglin", None, None),
    ("entity.minecraft.zombified_piglin", "zombified_piglin", None, None),
    ("entity.minecraft.hoglin", "hoglin", None, None),
    ("entity.minecraft.magma_cube", "magma_cube", None, None),
    ("entity.minecraft.wither_skeleton", "wither_skeleton", None, None),
    ("entity.minecraft.enderman", "enderman", None, None),
    ("entity.minecraft.creeper", "creeper", None, None),
    ("entity.minecraft.skeleton", "skeleton", None, None),
    ("entity.minecraft.arrow", "arrow", None, 0.25),
    ("hazard.lava", None, HazardKind.LAVA, None),
    ("hazard.fire", None, HazardKind.FIRE, None),
)
"""The classes, in index order. Names are the practice mod's ``det_cls`` (``entity.{ns}.{path}``,
``hazard.lava`` / ``hazard.fire``), i.e. what the sentinel (``fireball_classes``), the reflexes
(``SHOOTER_PREFIXES``) and the lava signals (``hazard.lava``) already read."""

DEFAULT_INPUT_SIZE: tuple[int, int] = (512, 288)  # (w, h): 16:9, divisible by 32
STRIDES: tuple[int, int] = (8, 16)
LEVEL_RANGES: tuple[tuple[float, float], ...] = ((0.0, 96.0), (48.0, 1e9))  # max box side (input px) per level
TAG = "hazard_detector"


def hazard_class_map(input_size: tuple[int, int] = DEFAULT_INPUT_SIZE, *, score_threshold: float = 0.35, nms_iou: float = 0.5) -> ClassMap:
    """The runtime class map of the hazard detector (written next to the exported weights)."""
    return ClassMap(
        input_size=input_size,
        output_format=OutputFormat.YOLO_V8,
        score_threshold=score_threshold,
        nms_iou=nms_iou,
        input_rgb=True,
        classes=tuple(
            ClassSpec(index=i, cls=c, entity=e, hazard=h, min_score=m, tags=(TAG,)) for i, (c, e, h, m) in enumerate(HAZARD_CLASSES)
        ),
    )


# --- memory gate (program rule) ---------------------------------------------------------------------------------


class MemoryGateClosed(RuntimeError):
    """Training refused or stopped: the live game must not be starved of memory."""


class MemoryGate(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    free_pct: float | None
    swap_free_mb: float | None
    reason: str


def parse_memory_pressure(text: str) -> float | None:
    """``memory_pressure``'s "System-wide memory free percentage: 34%" -> 34.0."""
    m = re.search(r"free percentage:\s*([\d.]+)\s*%", text)
    return float(m.group(1)) if m else None


def parse_swap_free_mb(text: str) -> float | None:
    """``sysctl vm.swapusage``'s "free = 1593.06M" (or G) -> MB."""
    m = re.search(r"free\s*=\s*([\d.]+)\s*([KMG])", text)
    if not m:
        return None
    v = float(m.group(1))
    return {"K": v / 1024.0, "M": v, "G": v * 1024.0}[m.group(2)]


def _run(cmd: Sequence[str]) -> str:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"error: {exc}"
    return r.stdout + r.stderr


def check_memory(min_free_pct: float = 25.0, min_swap_free_mb: float = 2048.0, *, run: Callable[[Sequence[str]], str] = _run) -> MemoryGate:
    """The program's training gate. Unreadable numbers close it (fail closed)."""
    free = parse_memory_pressure(run(["/usr/bin/memory_pressure"]))
    swap = parse_swap_free_mb(run(["/usr/sbin/sysctl", "vm.swapusage"]))
    if free is None or swap is None:
        return MemoryGate(ok=False, free_pct=free, swap_free_mb=swap, reason="memory numbers unreadable (fail closed)")
    why = []
    if free < min_free_pct:
        why.append(f"free {free:.0f}% < {min_free_pct:.0f}%")
    if swap < min_swap_free_mb:
        why.append(f"swap free {swap:.0f} MB < {min_swap_free_mb:.0f} MB")
    return MemoryGate(ok=not why, free_pct=free, swap_free_mb=swap, reason="; ".join(why) or f"free {free:.0f}%, swap free {swap:.0f} MB")


# --- the network ---------------------------------------------------------------------------------------------------


def build_hazard_net(num_classes: int, *, width: float = 1.0) -> Any:
    """The detector (train-time forward: per level ``(cls_logits (B,nc,H,W), box (B,4,H,W))``)."""
    torch = require_torch(COMPONENT)
    nn = torch.nn
    F = torch.nn.functional

    def ch(c: int) -> int:
        return max(8, int(round(c * width / 8.0)) * 8)

    class ConvBN(nn.Sequential):  # type: ignore[misc, name-defined]
        def __init__(self, c1: int, c2: int, k: int = 3, s: int = 1, g: int = 1) -> None:
            super().__init__(nn.Conv2d(c1, c2, k, s, k // 2, groups=g, bias=False), nn.BatchNorm2d(c2), nn.SiLU(inplace=True))

    class DW(nn.Module):  # type: ignore[misc, name-defined]
        def __init__(self, c1: int, c2: int, s: int = 1) -> None:
            super().__init__()
            self.dw = ConvBN(c1, c1, 3, s, g=c1)
            self.pw = ConvBN(c1, c2, 1)
            self.res = s == 1 and c1 == c2

        def forward(self, x: Any) -> Any:
            y = self.pw(self.dw(x))
            return x + y if self.res else y

    class HazardNet(nn.Module):  # type: ignore[misc, name-defined]
        def __init__(self) -> None:
            super().__init__()
            c16, c32, c64, c96, c128 = ch(16), ch(32), ch(64), ch(96), ch(128)
            self.stem = ConvBN(3, c16, 3, 2)
            self.s2 = nn.Sequential(DW(c16, c32, 2), DW(c32, c32))
            self.s3 = nn.Sequential(DW(c32, c64, 2), DW(c64, c64), DW(c64, c64))
            self.s4 = nn.Sequential(DW(c64, c96, 2), DW(c96, c96), DW(c96, c96))
            self.s5 = nn.Sequential(DW(c96, c128, 2), DW(c128, c128))
            self.lat5 = ConvBN(c128, c96, 1)
            self.lat4 = ConvBN(c96, c64, 1)
            self.out3 = DW(c64, c64)
            self.out4 = DW(c96, c64)
            self.tower = nn.Sequential(DW(c64, c64), DW(c64, c64))
            self.cls = nn.Conv2d(c64, num_classes, 1)
            self.box = nn.Conv2d(c64, 4, 1)
            self.scales = nn.Parameter(torch.ones(len(STRIDES)))
            nn.init.constant_(self.cls.bias, -math.log((1 - 0.01) / 0.01))  # prior 0.01: stable focal loss start
            nn.init.normal_(self.box.weight, std=0.01)
            nn.init.zeros_(self.box.bias)

        def forward(self, x: Any) -> list[tuple[Any, Any]]:
            x = self.s2(self.stem(x))
            p3 = self.s3(x)
            p4 = self.s4(p3)
            p5 = self.s5(p4)
            p4 = p4 + F.interpolate(self.lat5(p5), size=p4.shape[-2:], mode="nearest")
            p3 = p3 + F.interpolate(self.lat4(p4), size=p3.shape[-2:], mode="nearest")
            outs = []
            for i, f in enumerate((self.out3(p3), self.out4(p4))):
                t = self.tower(f)
                outs.append((self.cls(t), self.box(t) * self.scales[i]))
            return outs

    net = HazardNet()
    net.num_classes = num_classes
    net.width = width
    return net


def _grid(torch: Any, h: int, w: int, stride: int, device: Any) -> tuple[Any, Any]:
    ys = (torch.arange(h, device=device, dtype=torch.float32) + 0.5) * stride
    xs = (torch.arange(w, device=device, dtype=torch.float32) + 0.5) * stride
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")
    return gx, gy


def _decode_boxes(torch: Any, box: Any, stride: int) -> Any:
    """(B,4,H,W) raw box output -> (B,4,H,W) cx, cy, w, h in input pixels."""
    _b, _c, h, w = box.shape
    gx, gy = _grid(torch, h, w, stride, box.device)
    cx = gx + box[:, 0] * stride
    cy = gy + box[:, 1] * stride
    bw = torch.exp(box[:, 2].clamp(-4.0, 6.0)) * stride
    bh = torch.exp(box[:, 3].clamp(-4.0, 6.0)) * stride
    return torch.stack([cx, cy, bw, bh], 1)


def build_export_module(net: Any) -> Any:
    """``net`` wrapped to the runtime's ``yolo_v8`` layout: ``(B, 4 + nc, N)``, scores in [0, 1]."""
    torch = require_torch(COMPONENT)
    nn = torch.nn

    class HazardExport(nn.Module):  # type: ignore[misc, name-defined]
        def __init__(self, inner: Any) -> None:
            super().__init__()
            self.net = inner

        def forward(self, x: Any) -> Any:
            parts = []
            for (cls, box), s in zip(self.net(x), STRIDES):
                b = _decode_boxes(torch, box, s).flatten(2)
                parts.append(torch.cat([b, torch.sigmoid(cls).flatten(2)], 1))
            return torch.cat(parts, 2)

    return HazardExport(net)


# --- targets and loss ----------------------------------------------------------------------------------------------


def assign_level(gt_xyxy: Any, gt_cls: Any, h: int, w: int, stride: int, size_range: tuple[float, float], num_classes: int) -> tuple[Any, Any, Any, Any]:
    """Targets of one image on one level: (cls (nc,H,W), box (4,H,W), positive (H,W), gt xyxy (4,H,W)).

    Box targets are (dx, dy) centre offsets and (log w, log h), all in stride units."""
    torch = require_torch(COMPONENT)
    dev = gt_xyxy.device
    cls_t = torch.zeros(num_classes, h, w, device=dev)
    box_t = torch.zeros(4, h, w, device=dev)
    xy_t = torch.zeros(4, h, w, device=dev)
    pos = torch.zeros(h, w, dtype=torch.bool, device=dev)
    if gt_xyxy.numel() == 0:
        return cls_t, box_t, pos, xy_t
    gx, gy = _grid(torch, h, w, stride, dev)
    x0, y0, x1, y1 = gt_xyxy.unbind(1)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    bw, bh = (x1 - x0).clamp(min=1.0), (y1 - y0).clamp(min=1.0)
    side = torch.maximum(bw, bh)
    on_level = (side >= size_range[0]) & (side <= size_range[1])
    hw = torch.maximum(torch.full_like(bw, stride / 2.0), bw / 4.0)
    hh = torch.maximum(torch.full_like(bh, stride / 2.0), bh / 4.0)
    region = ((gx[None] - cx[:, None, None]).abs() <= hw[:, None, None]) & ((gy[None] - cy[:, None, None]).abs() <= hh[:, None, None])
    ix = (cx / stride).floor().long().clamp(0, w - 1)
    iy = (cy / stride).floor().long().clamp(0, h - 1)
    centre = torch.zeros_like(region)
    centre[torch.arange(len(cx), device=dev), iy, ix] = True
    cand = (region | centre) & on_level[:, None, None]
    if not bool(cand.any()):
        return cls_t, box_t, pos, xy_t
    area = (bw * bh)[:, None, None].expand_as(cand)
    masked = torch.where(cand, area, torch.full_like(area, float("inf")))
    best = masked.argmin(0)
    pos = cand.any(0)
    yy, xx = pos.nonzero(as_tuple=True)
    g = best[yy, xx]
    cls_t[gt_cls[g].long(), yy, xx] = 1.0
    box_t[0, yy, xx] = (cx[g] - gx[yy, xx]) / stride
    box_t[1, yy, xx] = (cy[g] - gy[yy, xx]) / stride
    box_t[2, yy, xx] = torch.log(bw[g] / stride)
    box_t[3, yy, xx] = torch.log(bh[g] / stride)
    xy_t[:, yy, xx] = gt_xyxy[g].T
    return cls_t, box_t, pos, xy_t


def _focal(torch: Any, logits: Any, target: Any, alpha: float = 0.25, gamma: float = 2.0) -> Any:
    p = torch.sigmoid(logits)
    ce = torch.nn.functional.binary_cross_entropy_with_logits(logits, target, reduction="none")
    pt = p * target + (1 - p) * (1 - target)
    a = alpha * target + (1 - alpha) * (1 - target)
    return (a * (1 - pt) ** gamma * ce).sum()


def _giou(torch: Any, a: Any, b: Any) -> Any:
    """GIoU of matched (N,4) xyxy boxes."""
    ix0, iy0 = torch.maximum(a[:, 0], b[:, 0]), torch.maximum(a[:, 1], b[:, 1])
    ix1, iy1 = torch.minimum(a[:, 2], b[:, 2]), torch.minimum(a[:, 3], b[:, 3])
    inter = (ix1 - ix0).clamp(min=0) * (iy1 - iy0).clamp(min=0)
    aa = (a[:, 2] - a[:, 0]).clamp(min=0) * (a[:, 3] - a[:, 1]).clamp(min=0)
    ab = (b[:, 2] - b[:, 0]).clamp(min=0) * (b[:, 3] - b[:, 1]).clamp(min=0)
    union = aa + ab - inter + 1e-6
    iou = inter / union
    cx0, cy0 = torch.minimum(a[:, 0], b[:, 0]), torch.minimum(a[:, 1], b[:, 1])
    cx1, cy1 = torch.maximum(a[:, 2], b[:, 2]), torch.maximum(a[:, 3], b[:, 3])
    hull = (cx1 - cx0) * (cy1 - cy0) + 1e-6
    return iou - (hull - union) / hull


def hazard_loss(outputs: Sequence[tuple[Any, Any]], gt_boxes: Sequence[Any], gt_cls: Sequence[Any], num_classes: int) -> tuple[Any, dict[str, float]]:
    """Focal + 2 GIoU + 0.5 L1 over both levels; normalised by the number of positive cells."""
    torch = require_torch(COMPONENT)
    cls_sum = torch.zeros((), device=outputs[0][0].device)
    giou_sum = torch.zeros_like(cls_sum)
    l1_sum = torch.zeros_like(cls_sum)
    n_pos = 0
    for (cls_out, box_out), stride, rng in zip(outputs, STRIDES, LEVEL_RANGES):
        _b, _nc, h, w = cls_out.shape
        targets = [assign_level(gb, gc, h, w, stride, rng, num_classes) for gb, gc in zip(gt_boxes, gt_cls)]
        cls_t = torch.stack([t[0] for t in targets])
        box_t = torch.stack([t[1] for t in targets])
        pos = torch.stack([t[2] for t in targets])
        xy_t = torch.stack([t[3] for t in targets])
        cls_sum = cls_sum + _focal(torch, cls_out, cls_t)
        k = int(pos.sum())
        if k:
            n_pos += k
            pb = _decode_boxes(torch, box_out, stride).permute(0, 2, 3, 1)[pos]  # (k, 4) cx cy w h
            pxy = torch.stack([pb[:, 0] - pb[:, 2] / 2, pb[:, 1] - pb[:, 3] / 2, pb[:, 0] + pb[:, 2] / 2, pb[:, 1] + pb[:, 3] / 2], 1)
            gxy = xy_t.permute(0, 2, 3, 1)[pos]
            giou_sum = giou_sum + (1.0 - _giou(torch, pxy, gxy)).sum()
            l1_sum = l1_sum + (box_out.permute(0, 2, 3, 1)[pos] - box_t.permute(0, 2, 3, 1)[pos]).abs().sum()
    norm = float(max(1, n_pos))
    total = cls_sum / norm + 2.0 * giou_sum / norm + 0.5 * l1_sum / norm
    return total, {"cls": float(cls_sum.detach()) / norm, "giou": float(giou_sum.detach()) / norm, "l1": float(l1_sum.detach()) / norm, "pos": float(n_pos)}


# --- data ----------------------------------------------------------------------------------------------------------


def read_yolo_labels(path: Path, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """A YOLO label file -> (xyxy pixel boxes (G,4), class indices (G,))."""
    boxes, cls = [], []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) != 5:
                continue
            c, x, y, bw, bh = int(parts[0]), *map(float, parts[1:])
            boxes.append([(x - bw / 2) * width, (y - bh / 2) * height, (x + bw / 2) * width, (y + bh / 2) * height])
            cls.append(c)
    return np.asarray(boxes, dtype=np.float32).reshape(-1, 4), np.asarray(cls, dtype=np.int64)


class YoloHazardDataset:
    """One split of a YOLO-format dataset, letterboxed to the model input (``runtime.letterbox``)."""

    def __init__(self, root: Path | str, split: str, input_size: tuple[int, int] = DEFAULT_INPUT_SIZE, *, augment: bool = False, seed: int = 0) -> None:
        self.root = Path(root)
        self.split = split
        self.input_size = input_size
        self.augment = augment
        self.rng = np.random.default_rng(seed)
        self.images = sorted((self.root / "images" / split).glob("*.png"))

    def __len__(self) -> int:
        return len(self.images)

    def raw(self, i: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        img = self.images[i]
        bgr = cv2.imread(str(img), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"unreadable image {img}")
        h, w = bgr.shape[:2]
        boxes, cls = read_yolo_labels(self.root / "labels" / self.split / f"{img.stem}.txt", w, h)
        return bgr, boxes, cls

    def _crop_zoom(self, bgr: np.ndarray, boxes: np.ndarray, cls: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        h, w = bgr.shape[:2]
        f = float(self.rng.uniform(0.6, 1.0))
        cw, chh = max(8, int(w * f)), max(8, int(h * f))
        x0 = int(self.rng.integers(0, w - cw + 1))
        y0 = int(self.rng.integers(0, h - chh + 1))
        crop = bgr[y0 : y0 + chh, x0 : x0 + cw]
        if boxes.size == 0:
            return crop, boxes, cls
        b = boxes - np.array([x0, y0, x0, y0], dtype=np.float32)
        clipped = np.stack([b[:, 0].clip(0, cw), b[:, 1].clip(0, chh), b[:, 2].clip(0, cw), b[:, 3].clip(0, chh)], 1)
        area0 = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
        area1 = (clipped[:, 2] - clipped[:, 0]) * (clipped[:, 3] - clipped[:, 1])
        keep = (area1 >= 0.4 * np.maximum(area0, 1e-6)) & ((clipped[:, 2] - clipped[:, 0]) >= 2) & ((clipped[:, 3] - clipped[:, 1]) >= 2)
        return crop, clipped[keep], cls[keep]

    def __getitem__(self, i: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(CHW float32 RGB in [0, 1], xyxy boxes in INPUT pixels, classes)."""
        bgr, boxes, cls = self.raw(i)
        if self.augment:
            if self.rng.random() < 0.5:
                bgr, boxes, cls = self._crop_zoom(bgr, boxes, cls)
            if self.rng.random() < 0.5:
                bgr = np.ascontiguousarray(bgr[:, ::-1])
                w = bgr.shape[1]
                if boxes.size:
                    boxes = np.stack([w - boxes[:, 2], boxes[:, 1], w - boxes[:, 0], boxes[:, 3]], 1)
        tensor, lb = letterbox(bgr, self.input_size, rgb=True)
        x = tensor[0]
        if self.augment:
            contrast = float(self.rng.uniform(0.7, 1.3))
            bright = float(self.rng.uniform(-0.12, 0.12))
            gamma = float(self.rng.uniform(0.7, 1.4))
            x = np.clip((x - 0.5) * contrast + 0.5 + bright, 0.0, 1.0) ** gamma
        if boxes.size:
            boxes = boxes * lb.scale + np.array([lb.pad_x, lb.pad_y, lb.pad_x, lb.pad_y], dtype=np.float32)
        return x.astype(np.float32), boxes.astype(np.float32), cls


def _batches(n: int, batch: int, rng: np.random.Generator, shuffle: bool) -> list[np.ndarray]:
    idx = rng.permutation(n) if shuffle else np.arange(n)
    return [idx[i : i + batch] for i in range(0, n, batch)]


# --- training ------------------------------------------------------------------------------------------------------


class HazardTrainConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    epochs: int = Field(30, ge=1)
    batch: int = Field(16, ge=1)
    lr: float = Field(2e-3, gt=0.0)
    weight_decay: float = Field(5e-4, ge=0.0)
    warmup_steps: int = Field(100, ge=0)
    width: float = Field(1.0, gt=0.0)
    input_size: tuple[int, int] = DEFAULT_INPUT_SIZE
    device: str = "auto"  # auto: mps when available, else cpu
    seed: int = 0
    max_steps: int | None = Field(None, ge=1)  # a smoke run stops here
    eval_every_epochs: int = Field(5, ge=1)
    threads: int = Field(2, ge=1)  # torch CPU threads: leave the live harness its cores
    # program rule: no training while the live game runs unless free >= 25 % and swap free >= 2 GB
    require_gate: bool = True
    min_free_pct: float = 25.0
    min_swap_free_mb: float = 2048.0
    gate_every_steps: int = Field(50, ge=1)


class TrainReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    steps: int
    epochs_done: int
    first_loss: float | None
    last_loss: float | None
    best_map: float | None
    stopped: str  # "done" | "max_steps" | "memory_gate: ..."
    checkpoint: str
    best_checkpoint: str | None
    seconds: float
    device: str
    train_images: int
    val_images: int
    params: int


def _device(torch: Any, name: str) -> Any:
    if name == "auto":
        return torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    return torch.device(name)


def _save(torch: Any, path: Path, net: Any, cfg: HazardTrainConfig, cmap: ClassMap, **meta: Any) -> None:
    state = {k: v.detach().cpu() for k, v in net.state_dict().items()}
    torch.save({"state_dict": state, "num_classes": cmap.num_classes, "width": cfg.width, "input_size": list(cfg.input_size), "class_map": cmap.model_dump(mode="json"), "config": cfg.model_dump(mode="json"), **meta}, str(path))


def train_hazard_detector(
    dataset_dir: Path | str,
    out_dir: Path | str,
    cfg: HazardTrainConfig | None = None,
    *,
    gate: Callable[..., MemoryGate] = check_memory,
    log: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
) -> TrainReport:
    """Train on ``dataset_dir`` (YOLO layout) into ``out_dir`` (``last.pt``, ``best.pt``, ``train_log.jsonl``)."""
    cfg = cfg or HazardTrainConfig()
    if cfg.require_gate:
        g = gate(cfg.min_free_pct, cfg.min_swap_free_mb)
        if not g.ok:
            raise MemoryGateClosed(f"training deferred: {g.reason}")
    torch = require_torch(COMPONENT)
    torch.manual_seed(cfg.seed)
    torch.set_num_threads(cfg.threads)
    dev = _device(torch, cfg.device)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cmap = hazard_class_map(cfg.input_size)
    train = YoloHazardDataset(dataset_dir, "train", cfg.input_size, augment=True, seed=cfg.seed)
    val = YoloHazardDataset(dataset_dir, "val", cfg.input_size, augment=False)
    if len(train) == 0:
        raise ValueError(f"no training images under {Path(dataset_dir) / 'images' / 'train'}")
    net = build_hazard_net(cmap.num_classes, width=cfg.width).to(dev)
    params = sum(p.numel() for p in net.parameters())
    opt = torch.optim.AdamW(net.parameters(), lr=cfg.lr, weight_decay=cfg.weight_decay)
    steps_per_epoch = math.ceil(len(train) / cfg.batch)
    total = min(cfg.max_steps or 10**12, steps_per_epoch * cfg.epochs)

    def lr_at(step: int) -> float:
        if step < cfg.warmup_steps:
            return cfg.lr * (step + 1) / cfg.warmup_steps
        t = (step - cfg.warmup_steps) / max(1, total - cfg.warmup_steps)
        return cfg.lr * 0.5 * (1 + math.cos(math.pi * min(1.0, t)))

    rng = np.random.default_rng(cfg.seed)
    t0 = time.monotonic()
    step = 0
    first = last = None
    best_map: float | None = None
    best_path: Path | None = None
    stopped = "done"
    epochs_done = 0
    log_path = out / "train_log.jsonl"
    with log_path.open("a", encoding="utf-8") as lf:
        for epoch in range(cfg.epochs):
            net.train()
            for idx in _batches(len(train), cfg.batch, rng, shuffle=True):
                items = [train[int(i)] for i in idx]
                x = torch.from_numpy(np.stack([it[0] for it in items])).to(dev)
                gb = [torch.from_numpy(it[1]).to(dev) for it in items]
                gc = [torch.from_numpy(it[2]).to(dev) for it in items]
                for g_ in opt.param_groups:
                    g_["lr"] = lr_at(step)
                loss, parts = hazard_loss(net(x), gb, gc, cmap.num_classes)
                opt.zero_grad(set_to_none=True)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), 10.0)
                opt.step()
                step += 1
                lv = float(loss.detach())
                first = lv if first is None else first
                last = lv
                if step % 10 == 0 or step == 1:
                    lf.write(json.dumps({"step": step, "epoch": epoch, "loss": round(lv, 5), **{k: round(v, 5) for k, v in parts.items()}, "lr": lr_at(step)}) + "\n")
                    lf.flush()
                if cfg.require_gate and step % cfg.gate_every_steps == 0:
                    g = gate(cfg.min_free_pct, cfg.min_swap_free_mb)
                    if not g.ok:
                        stopped = f"memory_gate: {g.reason}"
                        break
                if step >= total:
                    stopped = "max_steps" if cfg.max_steps is not None and step >= cfg.max_steps else "done"
                    break
            epochs_done = epoch + 1
            if stopped.startswith("memory_gate"):
                break
            if len(val) and (epochs_done % cfg.eval_every_epochs == 0 or step >= total):
                rep = evaluate_hazard_detector(net, dataset_dir, "val", device=str(dev), input_size=cfg.input_size)
                m = rep.eval.map
                lf.write(json.dumps({"step": step, "epoch": epoch, "val_map50": m, "val_recall": rep.eval.recall}) + "\n")
                if m is not None and (best_map is None or m > best_map):
                    best_map = m
                    best_path = out / "best.pt"
                    _save(torch, best_path, net, cfg, cmap, step=step, val_map50=m)
                net.train()
            if step >= total:
                break
    last_path = out / "last.pt"
    _save(torch, last_path, net, cfg, cmap, step=step, stopped=stopped)
    log(f"hazard detector: {step} steps, loss {first} -> {last}, best val mAP50 {best_map}, stopped {stopped}")
    return TrainReport(
        steps=step,
        epochs_done=epochs_done,
        first_loss=first,
        last_loss=last,
        best_map=best_map,
        stopped=stopped,
        checkpoint=str(last_path),
        best_checkpoint=str(best_path) if best_path else None,
        seconds=round(time.monotonic() - t0, 2),
        device=str(dev),
        train_images=len(train),
        val_images=len(val),
        params=int(params),
    )


def load_checkpoint(path: Path | str, device: str = "cpu") -> tuple[Any, ClassMap, dict[str, Any]]:
    torch = require_torch(COMPONENT)
    ck = torch.load(str(path), map_location=device, weights_only=False)
    cmap = ClassMap.model_validate(ck["class_map"])
    net = build_hazard_net(int(ck["num_classes"]), width=float(ck["width"]))
    net.load_state_dict(ck["state_dict"])
    net.to(device).eval()
    return net, cmap, ck


# --- inference / evaluation ------------------------------------------------------------------------------------------


def postprocess(raw: np.ndarray, cmap: ClassMap, lb: Any, *, max_det: int = 100) -> list[tuple[tuple[float, float, float, float], float, int]]:
    """One image's ``(4 + nc, N)`` output -> ``[(xyxy frame px, score, class index)]``: per-class
    thresholds, then per-class NMS (the runtime's own decode)."""
    dets = decode_yolo_v8(raw, cmap.num_classes, lb, min(cmap.threshold_for(i) for i in range(cmap.num_classes)))
    dets = [d for d in dets if d.score >= cmap.threshold_for(d.class_index)]
    out: list[tuple[tuple[float, float, float, float], float, int]] = []
    by_cls: dict[int, list[Any]] = {}
    for d in dets:
        by_cls.setdefault(d.class_index, []).append(d)
    for c, ds in by_cls.items():
        ds = sorted(ds, key=lambda d: -d.score)[: max_det * 3]
        keep = nms([d.bbox for d in ds], [d.score for d in ds], cmap.nms_iou)
        out.extend((ds[k].bbox, ds[k].score, c) for k in keep)
    out.sort(key=lambda t: -t[1])
    return out[:max_det]


class HazardEvalReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    split: str
    images: int
    eval: DetectionEval
    latency_ms_p50: float | None
    latency_ms_p95: float | None
    device: str
    gt_per_class: dict[str, int]
    pred_per_class: dict[str, int]


def evaluate_hazard_detector(
    model: Any,
    dataset_dir: Path | str,
    split: str = "val",
    *,
    device: str = "cpu",
    input_size: tuple[int, int] | None = None,
    iou_threshold: float = 0.5,
    max_images: int | None = None,
) -> HazardEvalReport:
    """AP / recall per class at ``iou_threshold`` on held-out images, boxes in ORIGINAL pixels."""
    torch = require_torch(COMPONENT)
    if isinstance(model, (str, Path)):
        net, cmap, _ = load_checkpoint(model, device)
    else:
        net = model
        cmap = hazard_class_map(input_size or DEFAULT_INPUT_SIZE)
    exp = build_export_module(net).to(device).eval()
    ds = YoloHazardDataset(dataset_dir, split, cmap.input_size, augment=False)
    n = len(ds) if max_images is None else min(len(ds), max_images)
    preds: dict[int, list[PredBox]] = {}
    gts: dict[int, list[GtBox]] = {}
    lat: list[float] = []
    names = {c.index: c.cls for c in cmap.classes}
    with torch.inference_mode():
        for i in range(n):
            bgr, boxes, cls = ds.raw(i)
            tensor, lb = letterbox(bgr, cmap.input_size, rgb=cmap.input_rgb)
            t0 = time.perf_counter()
            raw = exp(torch.from_numpy(tensor).to(device))[0].detach().cpu().numpy()
            dets = postprocess(raw, cmap, lb)
            lat.append((time.perf_counter() - t0) * 1000.0)
            preds[i] = [PredBox(cls=names[c], bbox=b, score=min(1.0, max(0.0, s))) for b, s, c in dets]
            gts[i] = [GtBox(cls=names[int(c)], bbox=tuple(float(v) for v in b)) for b, c in zip(boxes, cls)]
    ev = evaluate_detections(preds, gts, iou_threshold) if any(gts.values()) else DetectionEval(iou_threshold=iou_threshold, ap={}, recall={}, n_gt={}, map=None)
    lat.sort()
    pc: dict[str, int] = {}
    for ps in preds.values():
        for p in ps:
            pc[p.cls] = pc.get(p.cls, 0) + 1
    return HazardEvalReport(
        split=split,
        images=n,
        eval=ev,
        latency_ms_p50=round(lat[len(lat) // 2], 2) if lat else None,
        latency_ms_p95=round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 2) if lat else None,
        device=device,
        gt_per_class=dict(ev.n_gt),
        pred_per_class=pc,
    )


# --- export --------------------------------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def export_hazard_detector(checkpoint: Path | str, out_dir: Path | str, *, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    """TorchScript (``hazard_detector.ts``) + ``class_map.yaml`` + ``MANIFEST.json``; returns the manifest.

    The scripted module is checked against the eager one on a random input (max abs error in
    the manifest) and reloaded once. Enable at run time with ``models.detector_runtime=torch``,
    ``models.detector_weights_path=<out>/hazard_detector.ts``, ``models.detector_class_map_path=<out>/class_map.yaml``.
    """
    torch = require_torch(COMPONENT)
    net, cmap, ck = load_checkpoint(checkpoint, "cpu")
    exp = build_export_module(net).eval()
    w, h = cmap.input_size
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    example = torch.zeros(1, 3, h, w)
    with torch.no_grad():
        traced = torch.jit.trace(exp, example, check_trace=False)
    ts_path = out / "hazard_detector.ts"
    traced.save(str(ts_path))
    reloaded = torch.jit.load(str(ts_path), map_location="cpu").eval()
    g = torch.Generator().manual_seed(0)
    probe = torch.rand(1, 3, h, w, generator=g)
    with torch.no_grad():
        a = exp(probe)
        b = reloaded(probe)
    err = float((a - b).abs().max())
    if not tuple(b.shape) == (1, 4 + cmap.num_classes, b.shape[2]):
        raise ValueError(f"exported output has shape {tuple(b.shape)}, expected (1, {4 + cmap.num_classes}, N)")
    (out / "class_map.yaml").write_text(cmap.dump_yaml(), encoding="utf-8")
    manifest = {
        "schema": "rsg/hazard-detector-export@1",
        "weights": ts_path.name,
        "sha256": _sha256(ts_path),
        "bytes": ts_path.stat().st_size,
        "class_map": "class_map.yaml",
        "classes": [c.cls for c in cmap.classes],
        "input_size": list(cmap.input_size),
        "output": f"(1, {4 + cmap.num_classes}, {int(b.shape[2])}) yolo_v8: cx, cy, w, h (input px), class scores",
        "runtime": "torch (models.detector_runtime=torch; TorchDetector)",
        "onnx": "not exported: the onnx package is not installed and nothing is downloaded",
        "parity_max_abs_err": err,
        "params": int(sum(p.numel() for p in net.parameters())),
        "source_checkpoint": str(checkpoint),
        "train_step": ck.get("step"),
        "val_map50": ck.get("val_map50"),
        "metrics": metrics or {},
        "torch": torch.__version__,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return manifest


# --- synthetic data (pipeline smoke tests only) -----------------------------------------------------------------------


_SYN_COLORS = [
    (235, 235, 235), (40, 120, 255), (30, 200, 255), (0, 160, 255), (120, 170, 230), (130, 160, 120), (120, 110, 200),
    (40, 40, 120), (40, 40, 40), (20, 10, 20), (60, 200, 60), (190, 190, 190), (130, 90, 60), (0, 110, 255), (0, 220, 255),
]


def make_synthetic_dataset(out_dir: Path | str, *, n_train: int = 64, n_val: int = 16, size: tuple[int, int] = (256, 144), seed: int = 0, max_objects: int = 4) -> Path:
    """Labelled coloured shapes on noisy backgrounds in the YOLO layout (``images``/``labels``/``data.yaml``).

    For pipeline smoke tests ONLY: these images look nothing like Minecraft, so a model trained
    on them proves the code path, never detection quality."""
    rng = np.random.default_rng(seed)
    out = Path(out_dir)
    nc = len(HAZARD_CLASSES)
    w, h = size
    for split, n in (("train", n_train), ("val", n_val)):
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
        for i in range(n):
            base = rng.integers(20, 90, size=3)
            img = np.clip(base[None, None, :] + rng.normal(0, 12, size=(h, w, 3)), 0, 255).astype(np.uint8)
            lines = []
            for _ in range(int(rng.integers(0, max_objects + 1))):
                c = int(rng.integers(0, nc))
                bw = int(rng.integers(max(4, w // 40), max(6, w // 4)))
                bh = int(rng.integers(max(4, h // 30), max(6, h // 3)))
                x0 = int(rng.integers(0, w - bw))
                y0 = int(rng.integers(0, h - bh))
                color = _SYN_COLORS[c % len(_SYN_COLORS)]
                cv2.rectangle(img, (x0, y0), (x0 + bw - 1, y0 + bh - 1), color, -1)
                # a class-specific inner mark so classes differ by more than colour
                k = c % 4
                if k == 1:
                    cv2.line(img, (x0, y0), (x0 + bw - 1, y0 + bh - 1), (255 - color[0], 255 - color[1], 255 - color[2]), 1)
                elif k == 2:
                    cv2.circle(img, (x0 + bw // 2, y0 + bh // 2), max(1, min(bw, bh) // 4), (0, 0, 0), -1)
                elif k == 3:
                    cv2.rectangle(img, (x0 + bw // 4, y0 + bh // 4), (x0 + 3 * bw // 4, y0 + 3 * bh // 4), (255, 255, 255), 1)
                lines.append(f"{c} {(x0 + bw / 2) / w:.6f} {(y0 + bh / 2) / h:.6f} {bw / w:.6f} {bh / h:.6f}")
            stem = f"syn_{split}_{i:05d}"
            cv2.imwrite(str(out / "images" / split / f"{stem}.png"), img)
            (out / "labels" / split / f"{stem}.txt").write_text("".join(f"{ln}\n" for ln in lines), encoding="utf-8")
    cmap = hazard_class_map()
    (out / "class_map.yaml").write_text(cmap.dump_yaml(), encoding="utf-8")
    (out / "data.yaml").write_text(
        json.dumps({"path": str(out.resolve()), "train": "images/train", "val": "images/val", "nc": nc, "names": {i: c[0] for i, c in enumerate(HAZARD_CLASSES)}, "synthetic": True}),
        encoding="utf-8",
    )
    return out


# --- CLI -----------------------------------------------------------------------------------------------------------------


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m rsg.training.hazard_detector", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gate", help="print the memory gate (exit 3 when closed)")
    s = sub.add_parser("synth", help="write a synthetic smoke dataset")
    s.add_argument("out")
    s.add_argument("--train", type=int, default=64)
    s.add_argument("--val", type=int, default=16)
    t = sub.add_parser("train", help="train on a YOLO dataset (memory gate enforced)")
    t.add_argument("dataset")
    t.add_argument("out")
    t.add_argument("--config", default="{}", help="JSON HazardTrainConfig overrides")
    e = sub.add_parser("eval", help="evaluate a checkpoint on a split")
    e.add_argument("checkpoint")
    e.add_argument("dataset")
    e.add_argument("--split", default="val")
    e.add_argument("--device", default="cpu")
    x = sub.add_parser("export", help="TorchScript + class map + manifest")
    x.add_argument("checkpoint")
    x.add_argument("out")
    sm = sub.add_parser("smoke", help="gate -> synthetic data -> tiny train -> eval -> export (pipeline check only)")
    sm.add_argument("out")
    sm.add_argument("--steps", type=int, default=60)
    a = p.parse_args(argv)
    if a.cmd == "gate":
        g = check_memory()
        _print(g.model_dump())
        return 0 if g.ok else 3
    if a.cmd == "synth":
        _print({"dataset": str(make_synthetic_dataset(a.out, n_train=a.train, n_val=a.val))})
        return 0
    if a.cmd == "train":
        try:
            rep = train_hazard_detector(a.dataset, a.out, HazardTrainConfig(**json.loads(a.config)))
        except MemoryGateClosed as exc:
            _print({"deferred": str(exc)})
            return 3
        _print(rep.model_dump())
        return 0
    if a.cmd == "eval":
        _print(evaluate_hazard_detector(a.checkpoint, a.dataset, a.split, device=a.device).model_dump())
        return 0
    if a.cmd == "export":
        _print(export_hazard_detector(a.checkpoint, a.out))
        return 0
    if a.cmd == "smoke":
        out = Path(a.out)
        size = (256, 144)
        try:
            ds = make_synthetic_dataset(out / "synthetic", n_train=96, n_val=24, size=size)
            cfg = HazardTrainConfig(epochs=1000, batch=8, max_steps=a.steps, input_size=size, device="cpu", warmup_steps=10, eval_every_epochs=1000, lr=3e-3)
            rep = train_hazard_detector(ds, out / "train", cfg)
        except MemoryGateClosed as exc:
            _print({"deferred": str(exc)})
            return 3
        ev = evaluate_hazard_detector(rep.checkpoint, ds, "val")
        man = export_hazard_detector(rep.checkpoint, out / "export", metrics={"synthetic_val": ev.eval.model_dump()})
        _print({"train": rep.model_dump(), "eval_synthetic_val": {"map50": ev.eval.map, "latency_ms_p50": ev.latency_ms_p50}, "export": {k: man[k] for k in ("weights", "sha256", "parity_max_abs_err", "params")}})
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
