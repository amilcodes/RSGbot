"""Offline load/latency bench for ROCKET-3-1.5x and SAM 2.1-tiny (no game input, no capture).

ROCKET-3: strict load report, one forward pass on a dummy input, then per-step latency over
``--steps`` recurrent steps for {goal re-encoded every step (as released), goal cached} x
{fp32, fp16 vision stack}, on MPS (and CPU as the fallback reference). The Transformer-XL
memory fills at 128 steps, so steady-state numbers are taken after step 128. Also: goal-encode
(cache fill) cost, fp16-vs-fp32 logit agreement, and the end-to-end ``RocketController.act``
on a 1280x720 frame (resize + step + sample + decode).

SAM 2.1-tiny: point -> mask on a synthetic 1280x720 frame (smooth noise plus one solid
object), split into ``set_image`` (image encoder) and ``predict`` (prompt + mask decoder +
upsampling to 1280x720), on MPS and CPU, plus the same at 640x360 input.

``python -m rsg.policy_rocket.bench [--steps 160] [--out FILE]``
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path

import numpy as np

from rsg.policy_vpt.bench import _pct, _sync

from .controller import Interaction, PointToMask, RocketController
from .loader import build_rocket3, build_sam2_predictor
from .model import BINARY_ACTION_KEYS


def synthetic_frame(h: int = 720, w: int = 1280, seed: int = 0) -> tuple[np.ndarray, tuple[int, int], np.ndarray]:
    """Smooth random RGB frame with one solid rectangle; returns (frame, centre xy, true mask)."""
    import cv2  # noqa: PLC0415

    rng = np.random.default_rng(seed)
    f = cv2.resize(rng.integers(0, 256, (9, 16, 3), dtype=np.uint8), (w, h), interpolation=cv2.INTER_CUBIC)
    y0, y1, x0, x1 = int(h * 0.40), int(h * 0.62), int(w * 0.45), int(w * 0.58)
    f[y0:y1, x0:x1] = (200, 40, 40)
    m = np.zeros((h, w), bool)
    m[y0:y1, x0:x1] = True
    return f, ((x0 + x1) // 2, (y0 + y1) // 2), m


def _dummy_inputs(device: str, steps: int, seed: int = 0):
    import torch  # noqa: PLC0415

    rng = np.random.default_rng(seed)
    frames = torch.from_numpy(rng.integers(0, 256, (steps, 1, 224, 224, 3), dtype=np.uint8)).to(device)
    goal = torch.from_numpy(rng.integers(0, 256, (1, 224, 224, 3), dtype=np.uint8)).to(device)
    mask = torch.zeros((1, 224, 224), dtype=torch.uint8, device=device)
    mask[:, 80:150, 90:160] = 1
    oid = torch.tensor([int(Interaction.MINE)], device=device)
    prev = {k.replace("_", "."): torch.zeros(1, dtype=torch.long, device=device) for k in BINARY_ACTION_KEYS}
    prev["camera"] = torch.zeros((1, 2), device=device)
    return frames, goal, mask, oid, prev


def run_steps(policy, device: str, steps: int, *, cached: bool, keep_logits: bool = False):
    """Step the policy; per-step seconds include sampling and the copy of the action to CPU."""
    import torch  # noqa: PLC0415

    frames, goal, mask, oid, prev = _dummy_inputs(device, steps)
    times, logits = [], []
    state = policy.initial_state(1)
    with torch.inference_mode():
        g = policy.encode_goal(goal, mask, oid) if cached else None
        for i in range(steps):
            _sync(device)
            t0 = time.perf_counter()
            gi = g if cached else policy.encode_goal(goal, mask, oid)
            out, state = policy.step(frames[i], gi, state, prev_action=prev)
            a = policy.pi_head.sample(out["pi_logits"], deterministic=False)
            _ = {k: v.cpu() for k, v in a.items()}
            _sync(device)
            times.append(time.perf_counter() - t0)
            if keep_logits:
                logits.append(torch.cat([out["pi_logits"]["buttons"].reshape(-1), out["pi_logits"]["camera"].reshape(-1)]).float().cpu().numpy())
    return times, logits


def _lat(times: list[float], steps: int) -> dict:
    d = {"all_after_warmup": _pct(times[5:])}
    if steps > 133:
        d["steady_after_128"] = _pct(times[128:])
    return d


def bench_rocket(steps: int, devices: tuple[str, ...]) -> dict:
    import torch  # noqa: PLC0415

    out: dict = {}
    for device in devices:
        try:
            policy, rep = build_rocket3(device=device)
        except Exception as exc:  # noqa: BLE001 - MPS failure -> report, fall back to CPU below
            out[device] = {"load_error": f"{type(exc).__name__}: {exc}"[:400]}
            continue
        r: dict = {"load": {"params": rep.params, "missing_keys": rep.missing_keys, "unexpected_keys": rep.unexpected_keys, "load_seconds": round(rep.load_seconds, 2), **rep.extra}}
        # one forward pass on a dummy input through the reference (released, uncached) path
        frames, goal, mask, oid, prev = _dummy_inputs(device, 1)
        inp = {
            "image": frames[:1],
            "cross_view": {"cross_view_image": goal[:, None], "cross_view_obj_mask": mask[:, None], "cross_view_obj_id": oid[:, None]},
            "env_prev_action": {k: v[:, None] for k, v in prev.items()},
        }
        with torch.inference_mode():
            lat, _st = policy(inp)
            a = policy.pi_head.sample(lat["pi_logits"], deterministic=True)
        r["first_forward"] = {
            "shapes": {k: list(v.shape) for k, v in lat.items() if hasattr(v, "shape")} | {f"pi_logits.{k}": list(v.shape) for k, v in lat["pi_logits"].items()},
            "sampled": {k: v.reshape(-1).tolist() for k, v in a.items()},
        }
        n = steps if device == "mps" else min(steps, 40)
        res: dict = {}
        ref = None
        for prec in ("fp32", "fp16") if device == "mps" else ("fp32",):
            if prec == "fp16":
                policy.set_vision_dtype(torch.float16)
            for cached in (False, True):
                key = f"{prec}_{'goal_cached' if cached else 'goal_reencoded_each_step'}"
                try:
                    t, lg = run_steps(policy, device, n, cached=cached, keep_logits=cached)
                    res[key] = _lat(t, n)
                    if cached and prec == "fp32":
                        ref = np.stack(lg)
                    if cached and prec == "fp16" and ref is not None:
                        b = np.stack(lg)
                        fin = np.isfinite(ref) & np.isfinite(b)
                        res["fp16_vs_fp32"] = {
                            "steps": int(b.shape[0]),
                            "max_abs_logprob_diff": float(np.abs(ref - b)[fin].max()),
                            "mean_abs_logprob_diff": float(np.abs(ref - b)[fin].mean()),
                            "argmax_button_agree": float(np.mean([np.argmax(x[:8641]) == np.argmax(y[:8641]) for x, y in zip(ref, b)])),
                            "argmax_camera_agree": float(np.mean([np.argmax(x[8641:]) == np.argmax(y[8641:]) for x, y in zip(ref, b)])),
                        }
                except Exception as exc:  # noqa: BLE001
                    res[key] = {"error": f"{type(exc).__name__}: {exc}"[:400]}
            # goal-cache fill cost and end-to-end controller step on a 1280x720 frame
            ctl = RocketController(policy, device)
            frame, xy, true_mask = synthetic_frame()
            enc = [ctl.set_goal(frame, true_mask, Interaction.MINE) for _ in range(6)]
            acts = [ctl.act(frame).seconds for _ in range(min(n, 60))]
            res[f"{prec}_set_goal_encode"] = _pct(enc[1:])
            res[f"{prec}_controller_act_1280x720"] = _pct(acts[5:])
            res[f"{prec}_example_env_action"] = ctl.act(frame).env
        r["latency"] = res
        out[device] = r
        del policy
        gc.collect()
        if device == "mps":
            torch.mps.empty_cache()
    return out


def bench_sam2(devices: tuple[str, ...], reps: int = 8) -> dict:
    import cv2  # noqa: PLC0415
    import torch  # noqa: PLC0415

    out: dict = {}
    frame, xy, true_mask = synthetic_frame()
    small = cv2.resize(frame, (640, 360), interpolation=cv2.INTER_AREA)
    for device in devices:
        try:
            pred, rep = build_sam2_predictor(device=device)
        except Exception as exc:  # noqa: BLE001
            out[device] = {"load_error": f"{type(exc).__name__}: {exc}"[:400]}
            continue
        r: dict = {"load": {"params": rep.params, "load_seconds": round(rep.load_seconds, 2)}}
        for label, img, pt, multimask in (("1280x720_multimask", frame, xy, True), ("1280x720_single", frame, xy, False), ("640x360_multimask", small, (xy[0] // 2, xy[1] // 2), True)):
            t_set, t_pred, t_tot = [], [], []
            m = s = None
            for _ in range(reps):
                _sync(device)
                t0 = time.perf_counter()
                with torch.inference_mode():
                    pred.set_image(img)
                    _sync(device)
                    t1 = time.perf_counter()
                    masks, scores, _ = pred.predict(point_coords=np.array([pt], np.float32), point_labels=np.array([1]), multimask_output=multimask)
                _sync(device)
                t2 = time.perf_counter()
                t_set.append(t1 - t0)
                t_pred.append(t2 - t1)
                t_tot.append(t2 - t0)
                i = int(np.argmax(scores))
                m, s = masks[i] > 0, float(scores[i])
            tm = true_mask if img is frame else cv2.resize(true_mask.astype(np.uint8), (640, 360), interpolation=cv2.INTER_NEAREST) > 0
            iou = float((m & tm).sum() / max(1, (m | tm).sum()))
            r[label] = {"set_image": _pct(t_set[2:]), "predict": _pct(t_pred[2:]), "total": _pct(t_tot[2:]), "score": round(s, 3), "iou_vs_drawn_object": round(iou, 3)}
        # the wrapper the controller uses
        p2m = PointToMask(pred, device)
        t0 = time.perf_counter()
        mk, sc = p2m(frame, xy)
        r["PointToMask_1280x720_once"] = {"ms": round((time.perf_counter() - t0) * 1000, 1), "score": round(sc, 3), "mask_px": int(mk.sum())}
        out[device] = r
        del pred
        gc.collect()
        if device == "mps":
            torch.mps.empty_cache()
    return out


def main(argv: list[str] | None = None) -> int:
    import torch  # noqa: PLC0415

    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=160)
    ap.add_argument("--only", choices=("rocket", "sam2"), default=None)
    ap.add_argument("--cpu", action="store_true", help="also bench CPU (fallback reference)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    mps = torch.backends.mps.is_available()
    devices = (("mps",) if mps else ()) + (("cpu",) if args.cpu or not mps else ())
    res: dict = {"torch": torch.__version__, "mps_available": mps, "devices": list(devices), "results": {}}
    for key, job in (("rocket3", lambda: bench_rocket(args.steps, devices)), ("sam2_tiny", lambda: bench_sam2(devices))):
        if args.only and not key.startswith(args.only):
            continue
        t0 = time.perf_counter()
        res["results"][key] = job()
        res["results"][key]["bench_wall_s"] = round(time.perf_counter() - t0, 1)
        print(f"[bench] {key} done in {res['results'][key]['bench_wall_s']}s", file=sys.stderr, flush=True)
        if args.out:
            args.out.write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
