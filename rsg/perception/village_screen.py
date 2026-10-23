"""Village screener: from the 8 level views at a fresh world's spawn, is a village in sight? (the user 2026-10-23: commit
to a run only when the starting views show a village, for its beds and bread, the way RSG runners reset for a spawn).

Pretrained features, a small trained head: MineCLIP's image encoder (Minecraft-trained ViT-B/16, the local
``models/mineclip/attn.pth``; its text side needs a tokenizer that is not approved, see docs/LICENSING.md) gives 512
features per view, and a logistic head on them gives P(village in this view). A world is committed to when the best view
scores at least the head's threshold, chosen on held-out samples for precision (a false commit costs a whole run; a
false reset costs a new world).

Labels come from ``scripts/collect_spawn_views.py`` (the oracle's village bounding boxes, for training only): a view is
positive when a village within ``D_POS`` blocks overlaps its horizontal field of view, negative when no village lies
within ``D_FAR``; anything between is left out as ambiguous (a village at 120 blocks may or may not show over the
terrain).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

D_POS = 96.0  # a village whose bounding box is this close counts as in sight (when it overlaps the view)
D_FAR = 160.0  # beyond this no village counts; between D_POS and D_FAR views are ambiguous and left out
VIEW_SHARE = 0.8  # the share of the horizontal FOV a village must overlap (the edges of a view show little)
MINECLIP_HW = (160, 256)  # MineCLIP's input resolution (height, width)


def horizontal_fov(fov_v: float, aspect: float) -> float:
    """Horizontal FOV in degrees from Minecraft's vertical FOV setting and the frame's aspect ratio."""
    return math.degrees(2.0 * math.atan(math.tan(math.radians(fov_v) / 2.0) * aspect))


def _overlaps(view_yaw: float, half: float, span: tuple[float, float]) -> bool:
    """Whether the yaw interval ``span`` (from, to; may run past +-180) meets [view_yaw - half, view_yaw + half]."""
    lo, hi = span
    centre = (lo + hi) / 2.0
    rel = ((centre - view_yaw + 180.0) % 360.0) - 180.0
    return abs(rel) <= half + (hi - lo) / 2.0


def view_labels(meta: dict[str, Any], d_pos: float = D_POS, d_far: float = D_FAR) -> list[int | None]:
    """Per view: 1 (a village within d_pos overlaps it), 0 (no village within d_far) or None (ambiguous)."""
    half = horizontal_fov(float(meta.get("fov_v") or 70.0), float(meta.get("aspect") or 16 / 9)) * VIEW_SHARE / 2.0
    near = [v for v in meta.get("villages") or [] if v["dist"] <= d_pos]
    far = [v for v in meta.get("villages") or [] if d_pos < v["dist"] <= d_far]
    out: list[int | None] = []
    for yaw in meta["yaws"]:
        if any(v.get("inside") or _overlaps(yaw, half, tuple(v["span"])) for v in near):
            out.append(1)
        elif near or far:
            out.append(None)  # a village close by but outside this view, or one at 96-160 blocks: not a clean negative
        else:
            out.append(0)
    return out


def sample_label(meta: dict[str, Any], d_pos: float = D_POS, d_far: float = D_FAR) -> int | None:
    """Per sample: 1 (a village within d_pos), 0 (none within d_far), None (only one between)."""
    ds = [v["dist"] for v in meta.get("villages") or []]
    if any(d <= d_pos for d in ds):
        return 1
    if any(d <= d_far for d in ds):
        return None
    return 0


@dataclass
class Sample:
    id: str
    images: list[Path]
    meta: dict[str, Any]


def load_samples(root: Path | str) -> list[Sample]:
    """The samples of a ``collect_spawn_views.py`` dataset (folders with meta.json and v0..v7.jpg)."""
    out = []
    for d in sorted(Path(root).iterdir()):
        mp = d / "meta.json"
        if not mp.exists():
            continue
        meta = json.loads(mp.read_text())
        imgs = [d / f"v{k}.jpg" for k in range(len(meta["yaws"]))]
        if all(p.exists() for p in imgs):
            out.append(Sample(d.name, imgs, meta))
    return out


class MineClipFeatures:
    """MineCLIP image features (512 per frame), loaded on first use."""

    def __init__(self, ckpt: Path | str | None = None, device: str | None = None) -> None:
        self.ckpt = Path(ckpt) if ckpt is not None else Path(__file__).resolve().parents[2] / "models" / "mineclip" / "attn.pth"
        self.device = device
        self._model: Any = None

    def __call__(self, frames_rgb: list[np.ndarray], batch: int = 32) -> np.ndarray:
        import cv2
        import torch

        if self._model is None:
            from rsg.policy_vpt.loader import build_mineclip

            self._model, _ = build_mineclip(self.ckpt, self.device)
        dev = next(self._model.parameters()).device
        h, w = MINECLIP_HW
        feats = []
        for i in range(0, len(frames_rgb), batch):
            x = np.stack([cv2.resize(f, (w, h), interpolation=cv2.INTER_AREA) for f in frames_rgb[i:i + batch]])
            t = torch.from_numpy(x).permute(0, 3, 1, 2).contiguous().to(dev)  # uint8 [N, 3, H, W]: the model normalises
            with torch.no_grad():
                feats.append(self._model.forward_image_features(t).float().cpu().numpy())
        f = np.concatenate(feats, axis=0)
        return f / np.maximum(np.linalg.norm(f, axis=1, keepdims=True), 1e-6)


def read_rgb(path: Path | str) -> np.ndarray:
    import cv2

    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    return img[..., ::-1].copy()


@dataclass
class Head:
    """Logistic head on the features: P(village in view) = sigmoid(w . f + b); ``threshold`` on the best view."""

    w: np.ndarray
    b: float
    threshold: float
    features: str = "mineclip"

    def prob(self, feats: np.ndarray) -> np.ndarray:
        return 1.0 / (1.0 + np.exp(-(feats @ self.w + self.b)))

    def save(self, path: Path | str) -> None:
        np.savez(path, w=self.w, b=np.array([self.b]), threshold=np.array([self.threshold]), features=np.array([self.features]))

    @classmethod
    def load(cls, path: Path | str) -> Head:
        z = np.load(path)
        return cls(z["w"], float(z["b"][0]), float(z["threshold"][0]), str(z["features"][0]))


def fit_head(x: np.ndarray, y: np.ndarray, *, l2: float = 1e-3, epochs: int = 400, lr: float = 0.05) -> tuple[np.ndarray, float]:
    """Logistic regression (full-batch Adam, class-balanced loss, L2) on features x [N, F] and labels y [N] in {0, 1}."""
    import torch

    xt, yt = torch.from_numpy(x.astype(np.float32)), torch.from_numpy(y.astype(np.float32))
    w = torch.zeros(x.shape[1], requires_grad=True)
    b = torch.zeros(1, requires_grad=True)
    pos = max(float(yt.sum()), 1.0)
    neg = max(float(len(yt) - yt.sum()), 1.0)
    weight = torch.where(yt > 0.5, torch.tensor(len(yt) / (2 * pos)), torch.tensor(len(yt) / (2 * neg)))
    opt = torch.optim.Adam([w, b], lr=lr)
    for _ in range(epochs):
        opt.zero_grad()
        logits = xt @ w + b
        loss = (torch.nn.functional.binary_cross_entropy_with_logits(logits, yt, reduction="none") * weight).mean() + l2 * (w * w).sum()
        loss.backward()
        opt.step()
    return w.detach().numpy().astype(np.float32), float(b.detach().numpy()[0])


def screen(head: Head, feats_views: np.ndarray) -> tuple[bool, float, list[float]]:
    """Commit (best view's P >= threshold), the best P, and every view's P."""
    p = head.prob(feats_views)
    return bool(p.max() >= head.threshold), float(p.max()), [round(float(v), 3) for v in p]
