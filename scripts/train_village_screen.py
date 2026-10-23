"""Train and evaluate the village screener head (rsg/perception/village_screen.py) on collect_spawn_views.py data.

Features are cached per dataset (<data>/features_<kind>.npz). Evaluation is 5-fold cross-validation over samples (views of
one spot never split across folds): out-of-fold P(village) per view, the best view per sample, then per sample the AUC
and, at the threshold with precision >= --precision, the recall. The head trained on all samples is saved with that
threshold.

    PYTHONPATH=. .venv/bin/python scripts/train_village_screen.py ../live/datasets/spawn_views_v1 --features mineclip --out models/village_screen/head_mineclip.npz
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import numpy as np

from rsg.perception.village_screen import Head, MineClipFeatures, fit_head, load_samples, read_rgb, sample_label, view_labels


class Resnet50Features:
    """torchvision ResNet-50 (ImageNet weights from the local torch hub cache), 2048 pooled features per frame."""

    def __init__(self) -> None:
        import torch
        import torchvision

        m = torchvision.models.resnet50()
        ck = Path.home() / ".cache" / "torch" / "hub" / "checkpoints" / "resnet50-0676ba61.pth"
        m.load_state_dict(torch.load(ck, map_location="cpu", weights_only=True))
        m.fc = torch.nn.Identity()
        self.dev = "mps" if torch.backends.mps.is_available() else "cpu"
        self.m = m.eval().to(self.dev)

    def __call__(self, frames_rgb: list[np.ndarray], batch: int = 32) -> np.ndarray:
        import cv2
        import torch

        mean, std = np.array([0.485, 0.456, 0.406], np.float32), np.array([0.229, 0.224, 0.225], np.float32)
        out = []
        for i in range(0, len(frames_rgb), batch):
            x = np.stack([(cv2.resize(f, (384, 224), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0 - mean) / std for f in frames_rgb[i:i + batch]])
            with torch.no_grad():
                out.append(self.m(torch.from_numpy(x).permute(0, 3, 1, 2).contiguous().to(self.dev)).float().cpu().numpy())
        f = np.concatenate(out)
        return f / np.maximum(np.linalg.norm(f, axis=1, keepdims=True), 1e-6)


def features_for(samples, data: Path, kind: str) -> dict[str, np.ndarray]:
    cache = data / f"features_{kind}.npz"
    have: dict[str, np.ndarray] = dict(np.load(cache)) if cache.exists() else {}
    todo = [s for s in samples if s.id not in have]
    if todo:
        fx = MineClipFeatures() if kind == "mineclip" else Resnet50Features()
        for i in range(0, len(todo), 16):
            chunk = todo[i:i + 16]
            frames = [read_rgb(p) for s in chunk for p in s.images]
            f = fx(frames)
            k = 0
            for s in chunk:
                have[s.id] = f[k:k + len(s.images)]
                k += len(s.images)
            print(f"features {kind}: {min(i + 16, len(todo))}/{len(todo)}", flush=True)
        np.savez(cache, **have)
    return have


def auc(scores: np.ndarray, labels: np.ndarray) -> float:
    pos, neg = scores[labels == 1], scores[labels == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    return float(np.mean([(p > n) + 0.5 * (p == n) for p in pos for n in neg]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--features", choices=("mineclip", "resnet50"), default="mineclip")
    ap.add_argument("--precision", type=float, default=0.9)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    samples = load_samples(a.data)
    feats = features_for(samples, a.data, a.features)
    rng = random.Random(0)
    order = list(range(len(samples)))
    rng.shuffle(order)
    fold = {samples[i].id: k % a.folds for k, i in enumerate(order)}

    def views(subset):
        xs, ys = [], []
        for s in subset:
            for f, y in zip(feats[s.id], view_labels(s.meta)):
                if y is not None:
                    xs.append(f)
                    ys.append(y)
        return np.array(xs), np.array(ys)

    best: dict[str, float] = {}
    for k in range(a.folds):
        tr = [s for s in samples if fold[s.id] != k]
        te = [s for s in samples if fold[s.id] == k]
        x, y = views(tr)
        if len(set(y.tolist())) < 2:
            continue
        w, b = fit_head(x, y)
        h = Head(w, b, 0.5, a.features)
        for s in te:
            best[s.id] = float(h.prob(feats[s.id]).max())
    lab = {s.id: sample_label(s.meta) for s in samples}
    ids = [i for i in best if lab[i] is not None]
    sc = np.array([best[i] for i in ids])
    yl = np.array([lab[i] for i in ids])
    res: dict = {"features": a.features, "samples": len(samples), "scored": len(ids), "positives": int(yl.sum()), "auc": round(auc(sc, yl), 3)}
    thr = None
    for t in sorted(set(sc.tolist())):
        pred = sc >= t
        if pred.sum() == 0:
            break
        prec = float((yl[pred] == 1).mean())
        if prec >= a.precision:
            thr = t
            break
    if thr is not None:
        pred = sc >= thr
        res.update({"threshold": round(thr, 3), "precision": round(float((yl[pred] == 1).mean()), 3), "recall": round(float(pred[yl == 1].mean()), 3),
                    "commits": int(pred.sum()), "false_commits": int((pred & (yl == 0)).sum())})
    x, y = views(samples)
    w, b = fit_head(x, y)
    if a.out is not None:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        Head(w, b, float(thr if thr is not None else 0.5), a.features).save(a.out)
        res["saved"] = str(a.out)
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
