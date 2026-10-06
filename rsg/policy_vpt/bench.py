"""Load every downloaded checkpoint, run it, and time it (offline; no game input).

For each policy: load report (missing / unexpected keys), one forward pass on a dummy
frame, recurrent latency over ``--steps`` steps (the transformer's KV cache fills at 128
steps, so steady-state numbers are taken after that), and CPU-vs-MPS agreement of the
action logits over the same frame sequence (fp32, deterministic).

``python -m rsg.policy_vpt.bench [--steps 160] [--agree-steps 32] [--out FILE]``
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import json
import sys
import time
from pathlib import Path

import numpy as np

from .loader import build_mineclip, build_prior, build_steve1, build_vpt, default_paths
from .prompts import load_visual_prompt


def _sync(device: str) -> None:
    import torch  # noqa: PLC0415

    if device == "mps":
        torch.mps.synchronize()


def _frames(n: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    # Smooth-ish random frames (low-res noise upsampled) rather than white noise.
    import cv2  # noqa: PLC0415

    out = np.empty((n, 128, 128, 3), np.uint8)
    for i in range(n):
        small = rng.integers(0, 256, (8, 8, 3), dtype=np.uint8)
        out[i] = cv2.resize(small, (128, 128), interpolation=cv2.INTER_LINEAR)
    return out


def _pct(xs: list[float]) -> dict[str, float]:
    a = np.asarray(xs) * 1000.0
    return {"p50_ms": round(float(np.percentile(a, 50)), 2), "p95_ms": round(float(np.percentile(a, 95)), 2), "max_ms": round(float(a.max()), 2), "n": len(xs)}


def _autocast(device: str, fp16: bool):
    import torch  # noqa: PLC0415

    if fp16:
        return torch.autocast(device_type=device, dtype=torch.float16)
    return contextlib.nullcontext()


def run_policy(kind: str, policy, device: str, frames: np.ndarray, *, goal: np.ndarray | None = None, cond_scale: float = 7.0, fp16: bool = False, keep_logits: bool = False):
    """Step the policy through ``frames``; return (per-step seconds, logits list, last action)."""
    import torch  # noqa: PLC0415

    times: list[float] = []
    logits: list[np.ndarray] = []
    state = policy.initial_state(2 if kind == "steve1" else 1)
    g = torch.from_numpy(goal).to(device) if goal is not None else None
    ac = None
    with torch.no_grad(), _autocast(device, fp16):
        for i, f in enumerate(frames):
            img = torch.from_numpy(f[None]).to(device)
            first = torch.tensor([i == 0], device=device)
            _sync(device)
            t0 = time.perf_counter()
            if kind == "steve1":
                pd, state = policy.guided_logits(img, g, first, state, cond_scale)
                ac = policy.pi_head.sample(pd, deterministic=False)
                ac = {k: v[:, 0].cpu().numpy() for k, v in ac.items()}
            else:
                obs = {"img": img.unsqueeze(1)}
                (pd, _v, _), state = policy(obs=obs, first=first.unsqueeze(1), state_in=state)
                a = policy.pi_head.sample(pd, deterministic=False)
                ac = {k: v[:, 0].cpu().numpy() for k, v in a.items()}
            _sync(device)
            times.append(time.perf_counter() - t0)
            if keep_logits:
                logits.append(np.concatenate([pd["buttons"].float().reshape(-1).cpu().numpy(), pd["camera"].float().reshape(-1).cpu().numpy()]))
    return times, logits, ac


def bench_policy(name: str, kind: str, model_file: Path, weights_file: Path, *, steps: int, agree_steps: int, goal=None, devices=("mps", "cpu")) -> dict:
    import torch  # noqa: PLC0415

    frames = _frames(max(steps, agree_steps))
    out: dict = {"name": name}
    ref_logits = {}
    for device in devices:
        builder = build_steve1 if kind == "steve1" else build_vpt
        policy, mapper, rep = builder(model_file, weights_file, device)
        out.setdefault("load", {})[device] = {
            "params": rep.params,
            "missing_keys": rep.missing_keys,
            "unexpected_keys": rep.unexpected_keys,
            "load_seconds": round(rep.load_seconds, 2),
            **{k: v for k, v in rep.extra.items() if k != "torch"},
        }
        # one forward pass on a dummy input, decoded to a factored VPT action
        _t, _l, ac = run_policy(kind, policy, device, frames[:1], goal=goal)
        out.setdefault("first_action", {})[device] = {k: v.tolist() for k, v in mapper.to_factored(ac).items()}
        # agreement trace (fp32)
        _t, lg, _ = run_policy(kind, policy, device, frames[:agree_steps], goal=goal, keep_logits=True)
        ref_logits[device] = np.stack(lg)
        # latency fp32
        t, _l, _ = run_policy(kind, policy, device, frames[:steps], goal=goal)
        lat = {"fp32_all": _pct(t[1:])}
        if steps > 129:
            lat["fp32_steady_after_128"] = _pct(t[129:])
        if device == "mps":
            try:
                t16, _l, _ = run_policy(kind, policy, device, frames[:steps], goal=goal, fp16=True)
                lat["fp16_autocast_all"] = _pct(t16[1:])
                if steps > 129:
                    lat["fp16_autocast_steady_after_128"] = _pct(t16[129:])
            except Exception as exc:  # noqa: BLE001 - report, do not hide
                lat["fp16_autocast_error"] = f"{type(exc).__name__}: {exc}"[:300]
        out.setdefault("latency", {})[device] = lat
        del policy
        gc.collect()
        if device == "mps":
            torch.mps.empty_cache()
    if "mps" in ref_logits and "cpu" in ref_logits:
        # pd entries are log-probabilities; -inf can appear for masked combinations
        a, b = ref_logits["mps"], ref_logits["cpu"]
        finite = np.isfinite(a) & np.isfinite(b)
        diff = np.abs(a - b)[finite]
        out["cpu_vs_mps"] = {
            "steps": int(a.shape[0]),
            "max_abs_logprob_diff": float(diff.max()),
            "mean_abs_logprob_diff": float(diff.mean()),
            "nonfinite_mismatch": int((np.isfinite(a) != np.isfinite(b)).sum()),
            "argmax_button_agree": float(np.mean([np.argmax(x[:8641]) == np.argmax(y[:8641]) for x, y in zip(a, b)])),
        }
    return out


def bench_prior(prior_file: Path, devices=("mps", "cpu")) -> dict:
    import torch  # noqa: PLC0415

    out: dict = {"name": prior_file.name}
    for device in devices:
        prior, rep = build_prior(prior_file, device)
        x = torch.randn(1, 512, device=device)
        times = []
        for _ in range(30):
            _sync(device)
            t0 = time.perf_counter()
            y = prior(x, deterministic=True)
            y.cpu()
            times.append(time.perf_counter() - t0)
        out[device] = {"params": rep.params, "missing": rep.missing_keys, "unexpected": rep.unexpected_keys, "out_shape": list(y.shape), "latency": _pct(times[3:])}
    return out


def bench_mineclip(ckpt: Path, devices=("mps", "cpu")) -> dict:
    import torch  # noqa: PLC0415

    out: dict = {"name": ckpt.name}
    vids = torch.from_numpy(np.random.default_rng(1).integers(0, 256, (1, 16, 3, 160, 256), dtype=np.uint8)).float()
    for device in devices:
        model, rep = build_mineclip(ckpt, device)
        v = vids.to(device)
        times_img, times_vid = [], []
        with torch.no_grad():
            for _ in range(8):
                _sync(device)
                t0 = time.perf_counter()
                f = model.forward_image_features(v[:, :1])
                f.cpu()
                times_img.append(time.perf_counter() - t0)
            for _ in range(5):
                _sync(device)
                t0 = time.perf_counter()
                e = model.encode_video(v)
                e.cpu()
                times_vid.append(time.perf_counter() - t0)
        out[device] = {
            "params": rep.params,
            "missing": rep.missing_keys,
            "unexpected": rep.unexpected_keys,
            "load_seconds": round(rep.load_seconds, 2),
            "video_embed_shape": list(e.shape),
            "one_frame_image_features": _pct(times_img[2:]),
            "video_16_frames_embed": _pct(times_vid[1:]),
        }
        if device == "mps":
            ref = e.cpu()
        else:
            out["cpu_vs_mps_video_embed_max_abs_diff"] = float((e.cpu() - ref).abs().max()) if "mps" in devices else None
        del model
        gc.collect()
    return out


def main(argv: list[str] | None = None) -> int:
    import torch  # noqa: PLC0415

    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=160)
    ap.add_argument("--agree-steps", type=int, default=32)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    p = default_paths()
    devices = ("mps", "cpu") if torch.backends.mps.is_available() else ("cpu",)
    res: dict = {"torch": torch.__version__, "mps_available": torch.backends.mps.is_available(), "devices": list(devices), "results": {}}
    jobs = {
        "vpt_foundation_1x": lambda: bench_policy("foundation-model-1x", "vpt", p["1x.model"], p["1x.weights"], steps=args.steps, agree_steps=args.agree_steps, devices=devices),
        "vpt_rl_early_game_2x": lambda: bench_policy("rl-from-early-game-2x", "vpt", p["2x.model"], p["rl-early-game-2x.weights"], steps=args.steps, agree_steps=args.agree_steps, devices=devices),
        "vpt_rl_foundation_2x": lambda: bench_policy("rl-from-foundation-2x", "vpt", p["2x.model"], p["rl-foundation-2x.weights"], steps=args.steps, agree_steps=args.agree_steps, devices=devices),
        "steve1_wood_visual_cfg7": lambda: bench_policy("steve1 (visual prompt 'wood', cond_scale 7, batch 2)", "steve1", p["2x.model"], p["steve1.weights"], steps=args.steps, agree_steps=args.agree_steps, goal=load_visual_prompt("wood"), devices=devices),
        "steve1_prior": lambda: bench_prior(p["steve1_prior.pt"], devices),
        "mineclip": lambda: bench_mineclip(p["mineclip"], devices),
    }
    for key, job in jobs.items():
        if args.only and key not in args.only:
            continue
        t0 = time.perf_counter()
        try:
            res["results"][key] = job()
        except Exception as exc:  # noqa: BLE001 - every failure is reported
            res["results"][key] = {"error": f"{type(exc).__name__}: {exc}"[:500]}
        res["results"][key]["bench_wall_s"] = round(time.perf_counter() - t0, 1)
        print(f"[bench] {key} done in {res['results'][key]['bench_wall_s']}s", file=sys.stderr, flush=True)
        if args.out:
            args.out.write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
