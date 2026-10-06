"""Offline probe of the learned controller on saved game frames (no game input).

This is **not** a success-rate measurement: a saved frame does not react to the action, so
the model is probed open-loop. For every labelled frame the recurrent state is reset and the
same frame is fed ``--steps`` times (as if the player stood still), with ``--seeds``
stochastic runs. Reported per frame group (from a labels file):

* how often each input is chosen (attack, forward, jump, sneak, sprint, use, drop,
  inventory, hotbar) and the mean signed yaw / pitch per decision;
* the share of decisions the task filter would rewrite (use, drop, inventory, hotbar);
* per-step latency on real frames with the real preprocessing.

Labels file (JSON): ``[{"path": "...png", "group": "log_at_crosshair", "tree_side": "right"}, ...]``
(``tree_side`` optional: left/right/centre). The directional check is "mean yaw has the sign
of the tree's side".

``python -m rsg.policy_vpt.evaluate --labels labels.json --model vpt-2x --model steve1:wood --out models/eval.json``
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from .decode import decode_factored
from .model import ModelSpec, TorchVptModel, default_spec
from .preprocess import PreprocessConfig, to_agent_rgb
from .vendor import MODELS_DIR

MODEL_ALIASES = {
    "vpt-1x": lambda: ModelSpec(kind="vpt", weights_file=MODELS_DIR / "vpt" / "foundation-model-1x.weights", model_file=MODELS_DIR / "vpt" / "foundation-model-1x.model"),
    "vpt-2x": lambda: default_spec("vpt"),
    "vpt-2x-found": lambda: ModelSpec(kind="vpt", weights_file=MODELS_DIR / "vpt" / "rl-from-foundation-2x.weights", model_file=MODELS_DIR / "vpt" / "2x.model"),
    "steve1": lambda: default_spec("steve1"),
}
INPUTS = ("attack", "forward", "back", "left", "right", "jump", "sneak", "sprint", "use", "drop", "inventory", "hotbar")
FILTERED = ("use", "drop", "inventory", "hotbar")


def parse_model(arg: str) -> tuple[str, ModelSpec]:
    name, _, prompt = arg.partition(":")
    if name not in MODEL_ALIASES:
        raise SystemExit(f"unknown model {name!r} (one of {sorted(MODEL_ALIASES)})")
    spec = MODEL_ALIASES[name]()
    if prompt:
        spec = replace(spec, prompt=prompt)
    return arg, spec


def _flags(a: Any) -> dict[str, bool]:
    k = a.keys
    return {
        "attack": k.attack,
        "forward": k.forward,
        "back": k.back,
        "left": k.left,
        "right": k.right,
        "jump": k.jump,
        "sneak": k.sneak,
        "sprint": k.sprint,
        "use": k.use,
        "drop": a.drop,
        "inventory": a.inventory,
        "hotbar": a.hotbar is not None,
    }


def probe(spec: ModelSpec, labels: list[dict[str, Any]], *, steps: int, seeds: int, device: str | None, preprocess: PreprocessConfig) -> dict[str, Any]:
    import cv2  # noqa: PLC0415
    import torch  # noqa: PLC0415

    spec = replace(spec, device=device or spec.device)
    model = TorchVptModel(spec)
    t0 = time.perf_counter()
    report = model.load()
    load_s = time.perf_counter() - t0
    goal_source = None
    if spec.kind == "steve1":
        from .conditioning import GoalResolver  # noqa: PLC0415

        g = GoalResolver().resolve(spec.prompt or "wood")
        model.set_goal(g.embedding)
        goal_source = g.source
    per_frame: list[dict[str, Any]] = []
    lat: list[float] = []
    for item in labels:
        img = cv2.imread(str(item["path"]), cv2.IMREAD_COLOR)
        if img is None:
            continue
        x = to_agent_rgb(img, preprocess)
        counts: dict[str, int] = defaultdict(int)
        yaw: list[float] = []
        pitch: list[float] = []
        n = 0
        for seed in range(seeds):
            torch.manual_seed(1000 + seed)
            model.reset()
            for i in range(steps):
                t = time.perf_counter()
                out = model.step(x, first=(i == 0))
                lat.append((time.perf_counter() - t) * 1000.0)
                a = decode_factored(out.factored)
                for key, v in _flags(a).items():
                    counts[key] += int(v)
                yaw.append(a.d_yaw)
                pitch.append(a.d_pitch)
                n += 1
        per_frame.append(
            {
                "path": str(item["path"]),
                "group": item.get("group", "unlabelled"),
                "tree_side": item.get("tree_side"),
                "n": n,
                "rates": {k: round(counts[k] / n, 3) for k in INPUTS},
                "mean_yaw": round(float(np.mean(yaw)), 3),
                "mean_pitch": round(float(np.mean(pitch)), 3),
                "mean_abs_cam": round(float(np.mean(np.abs(yaw)) + np.mean(np.abs(pitch))), 3),
                "filtered_rate": round(sum(counts[k] for k in FILTERED) / n, 3),
            }
        )
    groups: dict[str, Any] = {}
    for g in sorted({f["group"] for f in per_frame}):
        fs = [f for f in per_frame if f["group"] == g]
        groups[g] = {
            "frames": len(fs),
            "rates": {k: round(float(np.mean([f["rates"][k] for f in fs])), 3) for k in INPUTS},
            "mean_yaw": round(float(np.mean([f["mean_yaw"] for f in fs])), 3),
            "mean_pitch": round(float(np.mean([f["mean_pitch"] for f in fs])), 3),
            "filtered_rate": round(float(np.mean([f["filtered_rate"] for f in fs])), 3),
        }
    sided = [f for f in per_frame if f.get("tree_side") in ("left", "right")]
    direction = None
    if sided:
        ok = [(f["mean_yaw"] > 0) == (f["tree_side"] == "right") for f in sided if abs(f["mean_yaw"]) > 1e-9]
        direction = {"frames": len(sided), "turned_toward_tree": int(sum(ok)), "turned_at_all": len(ok)}
    a = np.asarray(lat)
    return {
        "model": spec.label,
        "prompt": goal_source,
        "device": model.device,
        "params": getattr(report, "params", None),
        "load_s": round(load_s, 1),
        "latency_ms": {"p50": round(float(np.percentile(a, 50)), 1), "p95": round(float(np.percentile(a, 95)), 1), "n": int(a.size), "note": "short contexts (state reset per frame), so cheaper than the 128-frame steady state"},
        "groups": groups,
        "direction": direction,
        "frames": per_frame,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--labels", required=True, type=Path)
    ap.add_argument("--model", action="append", required=True, help="vpt-1x | vpt-2x | vpt-2x-found | steve1[:prompt]")
    ap.add_argument("--steps", type=int, default=16)
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--device", default=None)
    ap.add_argument("--aspect", default="squash", choices=("squash", "crop_16_9"))
    ap.add_argument("--out", type=Path, default=None)
    ns = ap.parse_args(argv)
    labels = json.loads(ns.labels.read_text(encoding="utf-8"))
    results = []
    for arg in ns.model:
        name, spec = parse_model(arg)
        print(f"[evaluate] {name}", file=sys.stderr, flush=True)
        r = probe(spec, labels, steps=ns.steps, seeds=ns.seeds, device=ns.device, preprocess=PreprocessConfig(aspect=ns.aspect))
        r["alias"] = name
        results.append(r)
        print(json.dumps({k: v for k, v in r.items() if k != "frames"}, indent=1), flush=True)
    out = {"when": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": ns.steps, "seeds": ns.seeds, "aspect": ns.aspect, "results": results}
    if ns.out:
        ns.out.parent.mkdir(parents=True, exist_ok=True)
        ns.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
