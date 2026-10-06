"""Offline replay of the learned controller on saved live frames (no game input, no capture).

Three probes, all with the real weights:

* ``seq``     sequences of saved frames, in order, with the recurrent state **carried** across
  the sequence (as the live skill would), ``--repeats`` decisions per frame (the frame held
  still). Per frame: P(attack/forward/jump/...), mean camera, and an overlay image (frame +
  predicted camera arrow + key bars). The saved frames are periodic snapshots ~10 s apart,
  not 50 ms ticks, so this is still open-loop and out of the model's training cadence.
* ``pan``     a camera-only closed loop on one frame: a virtual FOV-70 16:9 camera is rotated
  inside the FOV-110 source frame (exact rotation homography, static world) by the model's
  own camera outputs, and the rendered view is fed back. Measures whether the crosshair
  converges onto log pixels (a bark mask from :func:`birch_log_mask`) and whether attack
  fires when it is on a log. Translation (forward/jump) has no effect here. Controls: the
  ``dig`` prompt, unconditioned VPT, a "stand still" baseline and a sign-shuffled baseline
  (same camera magnitudes, random direction).
* ``latency`` steady-state (128-frame memory full) per-decision latency on MPS and CPU,
  including preprocessing of a full 2880x1744 frame; one decision = one chunk.

``python -m rsg.policy_vpt.replay seq|pan|latency ...`` (see ``--help``).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .decode import decode_factored
from .model import ModelSpec, TorchVptModel
from .preprocess import PreprocessConfig, to_agent_rgb

KEYS = ("attack", "forward", "jump", "sprint", "sneak", "back", "left", "right", "use")


# ----------------------------------------------------------------------------- model runner
class Runner:
    """A loaded model plus its goal; ``decide(img128)`` is one recurrent step, decoded."""

    def __init__(self, alias: str, spec: ModelSpec, prompt: str | None, device: str | None) -> None:
        self.alias = alias
        self.spec = replace(spec, device=device or spec.device)
        self.model = TorchVptModel(self.spec)
        self.model.load()
        self.goal_source: str | None = None
        if self.spec.kind == "steve1":
            from .conditioning import GoalResolver  # noqa: PLC0415

            g = GoalResolver().resolve(prompt or self.spec.prompt or "wood")
            self.model.set_goal(g.embedding)
            self.goal_source = g.source
        self._first = True

    def reset(self) -> None:
        self.model.reset()
        self._first = True

    def decide(self, img: np.ndarray) -> tuple[Any, float]:
        t = time.perf_counter()
        out = self.model.step(img, first=self._first)
        self._first = False
        return decode_factored(out.factored), (time.perf_counter() - t) * 1000.0


def flags(a: Any) -> dict[str, bool]:
    k = a.keys
    return {name: bool(getattr(k, name)) for name in KEYS}


def model_spec(alias: str) -> ModelSpec:
    from .evaluate import MODEL_ALIASES  # noqa: PLC0415

    return MODEL_ALIASES[alias]()


# ----------------------------------------------------------------------------- overlays
def render_overlay(frame_bgr: np.ndarray, decisions: Sequence[Any], title: str, subtitle: str = "", width: int = 720) -> np.ndarray:
    """Frame + crosshair + per-decision camera dots + mean camera arrow + key probability bars."""
    import cv2  # noqa: PLC0415

    h0, w0 = frame_bgr.shape[:2]
    h = int(round(width * h0 / w0))
    img = cv2.resize(frame_bgr, (width, h), interpolation=cv2.INTER_AREA)
    cx, cy = width // 2, h // 2
    px_per_deg = 12.0
    yaws = np.array([d.d_yaw for d in decisions]) if decisions else np.zeros(1)
    pitches = np.array([d.d_pitch for d in decisions]) if decisions else np.zeros(1)
    for y, p in zip(yaws, pitches):
        cv2.circle(img, (int(cx + y * px_per_deg), int(cy + p * px_per_deg)), 3, (0, 220, 255), -1)
    my, mp = float(yaws.mean()), float(pitches.mean())
    tip = (int(cx + my * px_per_deg), int(cy + mp * px_per_deg))
    cv2.arrowedLine(img, (cx, cy), tip, (0, 0, 0), 6, tipLength=0.25)
    cv2.arrowedLine(img, (cx, cy), tip, (0, 255, 0), 3, tipLength=0.25)
    cv2.circle(img, (cx, cy), int(10 * px_per_deg), (255, 255, 255), 1)  # 10 deg/tick ring
    cv2.drawMarker(img, (cx, cy), (0, 0, 255), cv2.MARKER_CROSS, 18, 2)
    # key bars
    n = max(1, len(decisions))
    rates = {k: sum(flags(d)[k] for d in decisions) / n for k in KEYS}
    panel = np.full((70, width, 3), 30, np.uint8)
    bw = width // len(KEYS)
    for i, k in enumerate(KEYS):
        x0 = i * bw + 6
        r = rates[k]
        col = (60, 60, 230) if k == "attack" else (90, 200, 90)
        cv2.rectangle(panel, (x0, 50), (x0 + int((bw - 12) * r), 64), col, -1)
        cv2.rectangle(panel, (x0, 50), (x0 + bw - 12, 64), (200, 200, 200), 1)
        cv2.putText(panel, f"{k} {r:.2f}", (x0, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(panel, f"mean cam/tick: yaw {my:+.1f}  pitch {mp:+.1f} deg   (n={len(decisions)})", (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
    head = np.full((26, width, 3), 0, np.uint8)
    cv2.putText(head, title[:95], (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    out = np.vstack([head, img, panel])
    if subtitle:
        cv2.putText(out, subtitle[:95], (6, 26 + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 2, cv2.LINE_AA)
    return out


def contact_sheet(images: Sequence[np.ndarray], cols: int = 4, scale: float = 0.5) -> np.ndarray:
    import cv2  # noqa: PLC0415

    ims = [cv2.resize(i, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) for i in images]
    hh = max(i.shape[0] for i in ims)
    ww = max(i.shape[1] for i in ims)
    ims = [np.pad(i, ((0, hh - i.shape[0]), (0, ww - i.shape[1]), (0, 0))) for i in ims]
    while len(ims) % cols:
        ims.append(np.zeros_like(ims[0]))
    return np.vstack([np.hstack(ims[r : r + cols]) for r in range(0, len(ims), cols)])


# ----------------------------------------------------------------------------- seq probe
def run_seq(runner: Runner, frames: Sequence[dict[str, Any]], *, repeats: int, seed: int, pre: PreprocessConfig, out_dir: Path | None, tag: str) -> dict[str, Any]:
    import cv2  # noqa: PLC0415
    import torch  # noqa: PLC0415

    torch.manual_seed(seed)
    runner.reset()
    rows = []
    overlays = []
    lat = []
    for item in frames:
        img = cv2.imread(str(item["path"]), cv2.IMREAD_COLOR)
        if img is None:
            continue
        x = to_agent_rgb(img, pre)
        ds = []
        for _ in range(repeats):
            a, ms = runner.decide(x)
            lat.append(ms)
            ds.append(a)
        rates = {k: round(sum(flags(d)[k] for d in ds) / len(ds), 3) for k in KEYS}
        row = {
            "path": str(item["path"]),
            "name": Path(item["path"]).parent.parent.name[9:15] + "/" + Path(item["path"]).name[:4],
            "label": item.get("label"),
            "rates": rates,
            "mean_yaw": round(float(np.mean([d.d_yaw for d in ds])), 2),
            "mean_pitch": round(float(np.mean([d.d_pitch for d in ds])), 2),
            "yaws": [round(d.d_yaw, 2) for d in ds],
            "pitches": [round(d.d_pitch, 2) for d in ds],
        }
        rows.append(row)
        if out_dir is not None:
            title = f"{runner.alias} {runner.goal_source or ''} | {row['name']} | label={item.get('label') or '-'}"
            ov = render_overlay(img, ds, title)
            overlays.append(ov)
            cv2.imwrite(str(out_dir / f"{tag}_{row['name'].replace('/', '_')}.jpg"), ov, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if out_dir is not None and overlays:
        for j in range(0, len(overlays), 16):
            cv2.imwrite(str(out_dir / f"{tag}_sheet{j // 16:02d}.jpg"), contact_sheet(overlays[j : j + 16]), [cv2.IMWRITE_JPEG_QUALITY, 80])
    return {"alias": runner.alias, "goal": runner.goal_source, "repeats": repeats, "seed": seed, "latency_ms_p50": round(float(np.percentile(lat, 50)), 1) if lat else None, "frames": rows}


# ----------------------------------------------------------------------------- virtual camera
@dataclass
class VirtualCamera:
    """A rotated pinhole view rendered from one rectilinear source frame (static world).

    Minecraft's FOV option is the vertical FOV. Source: our frames at FOV 110. Output: VPT's
    training view, FOV 70 at 16:9 (MineRL 640x360)."""

    src: np.ndarray  # BGR, game content only (no title bar)
    src_vfov: float = 110.0
    out_size: tuple[int, int] = (640, 360)
    out_vfov: float = 70.0

    def __post_init__(self) -> None:
        h, w = self.src.shape[:2]
        fs = (h / 2) / math.tan(math.radians(self.src_vfov / 2))
        self.K_src = np.array([[fs, 0, w / 2], [0, fs, h / 2], [0, 0, 1]], float)
        ow, oh = self.out_size
        fo = (oh / 2) / math.tan(math.radians(self.out_vfov / 2))
        self.K_out = np.array([[fo, 0, ow / 2], [0, fo, oh / 2], [0, 0, 1]], float)

    @staticmethod
    def rotation(yaw: float, pitch: float) -> np.ndarray:
        y, p = math.radians(yaw), math.radians(pitch)
        ry = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
        rx = np.array([[1, 0, 0], [0, math.cos(p), math.sin(p)], [0, -math.sin(p), math.cos(p)]])  # +pitch looks down
        return ry @ rx

    def homography(self, yaw: float, pitch: float) -> np.ndarray:
        """Output pixel -> source pixel."""
        return self.K_src @ self.rotation(yaw, pitch) @ np.linalg.inv(self.K_out)

    def render(self, yaw: float, pitch: float) -> tuple[np.ndarray, float]:
        """(view BGR with a crosshair drawn at its centre, fraction of the view outside the source).
        Pixels outside the source are edge-replicated (smeared), not black."""
        import cv2  # noqa: PLC0415

        H = self.homography(yaw, pitch)
        view = cv2.warpPerspective(self.src, H, self.out_size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        ones = np.full(self.src.shape[:2], 255, np.uint8)
        cover = cv2.warpPerspective(ones, H, self.out_size, flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP, borderValue=0)
        outside = float((cover == 0).mean())
        ow, oh = self.out_size
        cv2.drawMarker(view, (ow // 2, oh // 2), (230, 230, 230), cv2.MARKER_CROSS, 10, 1)
        return view, outside

    def centre_in_src(self, yaw: float, pitch: float) -> tuple[float, float]:
        ow, oh = self.out_size
        v = self.homography(yaw, pitch) @ np.array([ow / 2, oh / 2, 1.0])
        return float(v[0] / v[2]), float(v[1] / v[2])

    def angle_to(self, yaw: float, pitch: float, sx: float, sy: float) -> float:
        """Angle (deg) between the view's centre ray and the ray through source pixel (sx, sy)."""
        r = self.rotation(yaw, pitch) @ np.array([0, 0, 1.0])
        d = np.linalg.inv(self.K_src) @ np.array([sx, sy, 1.0])
        d /= np.linalg.norm(d)
        return math.degrees(math.acos(max(-1.0, min(1.0, float(r @ d)))))


def inpaint_crosshair(src: np.ndarray, half: int | None = None) -> np.ndarray:
    import cv2  # noqa: PLC0415

    h, w = src.shape[:2]
    half = half or max(6, w // 90)
    m = np.zeros((h, w), np.uint8)
    m[h // 2 - half : h // 2 + half, w // 2 - half : w // 2 + half] = 255
    return cv2.inpaint(src, m, 3, cv2.INPAINT_TELEA)


def birch_log_mask(src: np.ndarray) -> np.ndarray:
    """Heuristic birch-bark mask: unsaturated, bright, wide regions (thin F3 text strokes and
    the HUD are removed; clouds are rejected in the top 15%). Verify visually per frame."""
    import cv2  # noqa: PLC0415

    h, w = src.shape[:2]
    hsv = cv2.cvtColor(src, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 1] < 30) & (hsv[..., 2] > 85)).astype(np.uint8) * 255
    k = max(5, w // 160)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3 * k, 3 * k), np.uint8))  # bridge the black bark patches
    m[: int(0.15 * h)] = 0
    m[int(0.90 * h) :] = 0  # hotbar
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m)
    keep = np.zeros_like(m)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= (w * h) * 0.002:
            keep[lab == i] = 255
    return keep


def pan_trial(runner: Runner | None, vc: VirtualCamera, mask: np.ndarray, *, yaw0: float, pitch0: float, steps: int, seed: int, baseline: str | None = None, sign_rng: np.random.Generator | None = None, pre: PreprocessConfig | None = None, keep_views: int = 0, max_outside: float = 0.2) -> dict[str, Any]:
    """One closed-loop camera trial. ``baseline``: None (model), 'still' (no camera), 'shuffle'
    (the model's camera with random signs: same magnitudes, no direction). ``runner`` is anything
    with ``reset()`` and ``decide(img128) -> (PolicyAction, ms)``."""
    pre = pre or PreprocessConfig(aspect="squash", title_bar_px=0)
    ys, xs = np.nonzero(mask)
    sub = np.linspace(0, len(xs) - 1, min(len(xs), 400)).astype(int) if len(xs) else np.array([], int)
    pts = list(zip(xs[sub], ys[sub]))

    def dist(yaw: float, pitch: float) -> float:
        return min((vc.angle_to(yaw, pitch, float(x), float(y)) for x, y in pts), default=float("nan"))

    def on_log(yaw: float, pitch: float) -> bool:
        sx, sy = vc.centre_in_src(yaw, pitch)
        ix, iy = int(round(sx)), int(round(sy))
        h, w = mask.shape
        r = max(2, w // 300)
        return 0 <= ix < w and 0 <= iy < h and bool(mask[max(0, iy - r) : iy + r + 1, max(0, ix - r) : ix + r + 1].any())

    if runner is not None:
        try:
            import torch  # noqa: PLC0415

            torch.manual_seed(seed)
        except ImportError:
            pass
        runner.reset()
    yaw, pitch = yaw0, pitch0
    traj = []
    views = []
    for t in range(steps):
        view, _ = vc.render(yaw, pitch)
        if len(views) < keep_views and (t % max(1, steps // keep_views) == 0):
            views.append((t, view.copy()))
        ol = on_log(yaw, pitch)
        if runner is not None:
            a, _ms = runner.decide(to_agent_rgb(view, pre))
            dy, dp, atk = a.d_yaw, a.d_pitch, a.keys.attack
        else:
            dy, dp, atk = 0.0, 0.0, False
        if baseline == "still":
            dy = dp = 0.0
        elif baseline == "shuffle" and sign_rng is not None:
            dy *= float(sign_rng.choice((-1, 1)))
            dp *= float(sign_rng.choice((-1, 1)))
        traj.append({"t": t, "yaw": round(yaw, 2), "pitch": round(pitch, 2), "on_log": ol, "attack": bool(atk), "d_yaw": dy, "d_pitch": dp})
        ny, npt = yaw + dy, max(-60.0, min(60.0, pitch + dp))
        _, outside = vc.render(ny, npt)
        if outside <= max_outside:  # stay (mostly) inside the source frame; a blocked step is recorded as a clamp
            yaw, pitch = ny, npt
        else:
            traj[-1]["clamped"] = True
    d0 = dist(yaw0, pitch0)
    dend = dist(yaw, pitch)
    on = [s for s in traj if s["on_log"]]
    off = [s for s in traj if not s["on_log"]]
    first_on = next((s["t"] for s in traj if s["on_log"]), None)
    return {
        "yaw0": yaw0,
        "pitch0": pitch0,
        "dist0_deg": round(d0, 2),
        "dist_end_deg": round(dend, 2),
        "dist_min_deg": round(min(dist(s["yaw"], s["pitch"]) for s in traj[:: max(1, steps // 12)] + [traj[-1]]), 2),
        "first_on_log_t": first_on,
        "frac_on_log": round(len(on) / len(traj), 3),
        "attack_on_log": round(sum(s["attack"] for s in on) / len(on), 3) if on else None,
        "attack_off_log": round(sum(s["attack"] for s in off) / len(off), 3) if off else None,
        "clamped": sum(1 for s in traj if s.get("clamped")),
        "traj": traj,
        "views": views,
    }


def pan_figure(vc: VirtualCamera, mask: np.ndarray, trials: dict[str, dict[str, Any]], title: str) -> np.ndarray:
    """Source frame with the bark mask outlined and each condition's crosshair path."""
    import cv2  # noqa: PLC0415

    img = vc.src.copy()
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(img, cnts, -1, (255, 0, 255), 3)
    colours = {"steve1:wood": (0, 255, 0), "steve1:dig": (0, 165, 255), "vpt-2x": (255, 128, 0), "shuffle": (200, 200, 200), "still": (0, 0, 255)}
    y_text = 40
    for name, tr in trials.items():
        col = colours.get(name, (255, 255, 0))
        pts = [vc.centre_in_src(s["yaw"], s["pitch"]) for s in tr["traj"]]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            cv2.line(img, (int(x0), int(y0)), (int(x1), int(y1)), col, 3)
        for s, (x, y) in zip(tr["traj"], pts):
            if s["attack"]:
                cv2.circle(img, (int(x), int(y)), 7, (0, 0, 255), -1)
        cv2.circle(img, (int(pts[0][0]), int(pts[0][1])), 12, col, 3)
        cv2.drawMarker(img, (int(pts[-1][0]), int(pts[-1][1])), col, cv2.MARKER_TILTED_CROSS, 30, 4)
        txt = f"{name}: d0 {tr['dist0_deg']:.0f} -> end {tr['dist_end_deg']:.0f} deg, on-log {tr['frac_on_log']:.2f}, atk|log {tr['attack_on_log']}"
        cv2.putText(img, txt, (20, y_text), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 5, cv2.LINE_AA)
        cv2.putText(img, txt, (20, y_text), cv2.FONT_HERSHEY_SIMPLEX, 1.0, col, 2, cv2.LINE_AA)
        y_text += 40
    cv2.putText(img, title, (20, img.shape[0] - 30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
    return cv2.resize(img, (1440, int(1440 * img.shape[0] / img.shape[1])), interpolation=cv2.INTER_AREA)


# ----------------------------------------------------------------------------- latency
def run_latency(alias: str, device: str, *, warm: int, measure: int, full_frame: np.ndarray, threads: int | None) -> dict[str, Any]:
    import torch  # noqa: PLC0415

    if threads:
        torch.set_num_threads(threads)
    spec = model_spec(alias)
    prompt = "chop a tree" if spec.kind == "steve1" else None
    t0 = time.perf_counter()
    r = Runner(alias, spec, prompt, device)
    load_s = time.perf_counter() - t0
    pre = PreprocessConfig(aspect="squash", title_bar_px=0)
    pre_ms, step_ms = [], []
    for i in range(warm + measure):
        # jitter the frame a little so nothing is cached
        f = full_frame if i % 2 else np.ascontiguousarray(full_frame[:, ::-1])
        t = time.perf_counter()
        x = to_agent_rgb(f, pre)
        tp = (time.perf_counter() - t) * 1000.0
        _a, ms = r.decide(x)
        if i >= warm:
            pre_ms.append(tp)
            step_ms.append(ms)
    tot = np.asarray(pre_ms) + np.asarray(step_ms)

    def pct(a: Any) -> dict[str, float]:
        a = np.asarray(a)
        return {"p50": round(float(np.percentile(a, 50)), 1), "p95": round(float(np.percentile(a, 95)), 1), "max": round(float(a.max()), 1)}

    return {"alias": alias, "device": device, "threads": torch.get_num_threads(), "load_s": round(load_s, 1), "steady_after": warm, "n": measure, "preprocess_ms": pct(pre_ms), "model_ms": pct(step_ms), "decision_ms": pct(tot)}


# ----------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    import cv2  # noqa: PLC0415

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seq")
    s.add_argument("--frames", required=True, type=Path, help="JSON: [{path, label?, seq?}] in order; 'seq' groups sequences")
    s.add_argument("--model", action="append", required=True, help="alias[:prompt], e.g. steve1:'chop a tree'")
    s.add_argument("--repeats", type=int, default=8)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--device", default=None)
    s.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("pan")
    p.add_argument("--frames", required=True, type=Path, help="JSON: [{path, yaw0s?: [..]}]")
    p.add_argument("--model", action="append", required=True)
    p.add_argument("--steps", type=int, default=60)
    p.add_argument("--seeds", type=int, default=2)
    p.add_argument("--device", default=None)
    p.add_argument("--out", type=Path, required=True)
    q = sub.add_parser("latency")
    q.add_argument("--model", action="append", required=True)
    q.add_argument("--device", action="append", required=True)
    q.add_argument("--frame", type=Path, required=True)
    q.add_argument("--warm", type=int, default=130)
    q.add_argument("--measure", type=int, default=60)
    q.add_argument("--threads", type=int, default=None)
    q.add_argument("--out", type=Path, required=True)
    ns = ap.parse_args(argv)
    ns.out.mkdir(parents=True, exist_ok=True)

    if ns.cmd == "latency":
        full = cv2.imread(str(ns.frame), cv2.IMREAD_COLOR)
        res = []
        for dev in ns.device:
            for alias in ns.model:
                print(f"[latency] {alias} on {dev}", file=sys.stderr, flush=True)
                r = run_latency(alias, dev, warm=ns.warm, measure=ns.measure, full_frame=full, threads=ns.threads)
                print(json.dumps(r), flush=True)
                res.append(r)
        (ns.out / f"latency_{int(time.time())}.json").write_text(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S"), "frame_shape": list(full.shape), "results": res}, indent=1))
        return 0

    items = json.loads(ns.frames.read_text())
    if ns.cmd == "seq":
        pre = PreprocessConfig(aspect="squash", title_bar_px=0)
        seqs: dict[str, list[dict[str, Any]]] = {}
        for it in items:
            seqs.setdefault(it.get("seq", "all"), []).append(it)
        results = []
        for arg in ns.model:
            alias, _, prompt = arg.partition(":")
            runner = Runner(alias, model_spec(alias), prompt or None, ns.device)
            for sname, frames in seqs.items():
                tag = f"seq_{alias}_{(prompt or 'none').replace(' ', '-')}_{sname}"
                print(f"[seq] {tag} ({len(frames)} frames)", file=sys.stderr, flush=True)
                r = run_seq(runner, frames, repeats=ns.repeats, seed=ns.seed, pre=pre, out_dir=ns.out, tag=tag)
                r.update({"prompt": prompt, "seq": sname})
                results.append(r)
            del runner
        (ns.out / "seq_results.json").write_text(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S"), "results": results}, indent=1))
        return 0

    # pan
    runners: dict[str, Runner] = {}
    for arg in ns.model:
        alias, _, prompt = arg.partition(":")
        name = f"{alias}:{prompt}" if prompt else alias
        runners[name] = Runner(alias, model_spec(alias), prompt or None, ns.device)
    names = {"steve1:chop a tree": "steve1:wood", "steve1:mine stone": "steve1:dig"}
    out_rows = []
    for it in items:
        src = cv2.imread(str(it["path"]), cv2.IMREAD_COLOR)
        src = inpaint_crosshair(src)
        mask = birch_log_mask(src)
        vc = VirtualCamera(src)
        stem = Path(it["path"]).parent.parent.name[9:15] + "_" + Path(it["path"]).name[:4]
        cv2.imwrite(str(ns.out / f"pan_{stem}_mask.jpg"), cv2.resize(np.where(mask[..., None] > 0, (src * 0.4 + np.array([255, 0, 255]) * 0.6).astype(np.uint8), src), (1080, int(1080 * src.shape[0] / src.shape[1]))))
        for yaw0 in it.get("yaw0s", [0.0]):
            for seed in range(ns.seeds):
                trials: dict[str, dict[str, Any]] = {}
                for name, runner in runners.items():
                    tr = pan_trial(runner, vc, mask, yaw0=yaw0, pitch0=0.0, steps=ns.steps, seed=100 + seed, keep_views=6 if seed == 0 else 0)
                    trials[names.get(name, name)] = tr
                ref = runners.get("steve1:chop a tree")
                if ref is not None:
                    trials["shuffle"] = pan_trial(ref, vc, mask, yaw0=yaw0, pitch0=0.0, steps=ns.steps, seed=100 + seed, baseline="shuffle", sign_rng=np.random.default_rng(seed))
                trials["still"] = pan_trial(None, vc, mask, yaw0=yaw0, pitch0=0.0, steps=ns.steps, seed=0, baseline="still")
                fig = pan_figure(vc, mask, trials, f"{stem} yaw0={yaw0:+.0f} seed={seed}  (circle=start, X=end, red dot=attack)")
                cv2.imwrite(str(ns.out / f"pan_{stem}_y{yaw0:+.0f}_s{seed}.jpg"), fig, [cv2.IMWRITE_JPEG_QUALITY, 82])
                if seed == 0 and "steve1:wood" in trials and trials["steve1:wood"]["views"]:
                    strip = np.hstack([cv2.putText(cv2.resize(v, (320, 180)), f"t={t}", (5, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2) for t, v in trials["steve1:wood"]["views"]])
                    cv2.imwrite(str(ns.out / f"pan_{stem}_y{yaw0:+.0f}_wood_views.jpg"), strip)
                for name, tr in trials.items():
                    tr.pop("views", None)
                    out_rows.append({"frame": stem, "yaw0": yaw0, "seed": seed, "cond": name, **{k: v for k, v in tr.items() if k != "traj"}, "yaw_path": [s["yaw"] for s in tr["traj"]], "attack_path": [int(s["attack"]) for s in tr["traj"]], "on_log_path": [int(s["on_log"]) for s in tr["traj"]]})
                print(json.dumps({k: (v["dist0_deg"], v["dist_end_deg"], v["frac_on_log"], v["attack_on_log"]) for k, v in trials.items()}), file=sys.stderr, flush=True)
    (ns.out / "pan_results.json").write_text(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": ns.steps, "rows": out_rows}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
