"""Offline replay of saved attempts through the spatial memory (tuning / review tool; no game).

``python -m rsg.worldmodel.spatial_replay DIR [DIR ...] [--json out.json] [--cfg '{"loop_window_s": 60}']``

Each DIR is an attempt evidence directory (or a tree of them: every directory holding an
``agent_view.jsonl`` is replayed). Per attempt:

* **the memory sees only the agent side**: ``agent_view.jsonl`` rows (rebuilt into WorldViews with
  :func:`rsg.commander.replay.view_of`, the same helper the Commander replay uses), the skill
  outcomes in ``decisions.jsonl`` (``motor.blocked`` ...) and agent-side progress (milestones in
  ``decisions.jsonl``, inventory counts the agent believed). ``check_loop`` runs once per row with
  ``since_progress_s`` computed the way the planner does (IGT since the last agent-side progress);
* **the oracle is used only to judge**: ``oracle.jsonl`` gives the true position (drift of the F3
  position the map was built from) and the true inventory (independent progress labels). It never
  reaches the memory.

Labels (independent of the detector's thresholds):

* ``confined stall`` episode: >= ``stall_min_s`` IGT with no true inventory gain, the player alive
  and moving through it (true path >= 20 blocks and >= 3 blocks in at least 40% of its 30 s bins)
  inside a true radius <= ``confined_radius`` blocks. These are the stalls a loop detector must
  catch (shuffling under a canopy it cannot reach, jumping at the same step, a lake shore).
  ``stationary`` episodes (standing / mostly standing: perception or skill stalls) are the
  supervisor's 120 s stall detector's job, not the map's; ``roaming`` ones (radius larger) are
  exploration that found nothing, not loops;
* ``productive`` moment: within ``productive_s`` IGT before / after a true inventory gain or an
  agent milestone (gathering at a tree moves back and forth too: a warning there is a false alarm);
* supervisor ``stall_detected`` / movement-skill ``loop_detected`` events are reported beside.

A warning is a hit when it falls inside (or ``late_s`` after the start of) a confined stall, a
false alarm when it falls in a productive moment or the true radius of its window is > 2x the
warning's radius (the loop came from position drift, not from the player), else ``other``.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from rsg.worldmodel.spatial import TICKS_PER_SECOND, LoopWarning, SpatialConfig, SpatialMemory


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a live attempt may be mid-write
    return out


def _inv_total(counts: Any) -> dict[str, int]:
    if not isinstance(counts, dict):
        return {}
    return {str(k): int(v) for k, v in counts.items() if isinstance(v, (int, float))}


def _gained(prev: dict[str, int], cur: dict[str, int]) -> bool:
    return any(cur.get(k, 0) > prev.get(k, 0) for k in cur)


@dataclass
class Episode:
    start_s: float
    end_s: float
    path: float
    radius: float
    kind: str  # confined | roaming | stationary
    active: float = 0.0  # share of 30 s bins with >= 3 blocks of true movement

    def to_json(self) -> dict[str, Any]:
        return {"start_s": round(self.start_s, 1), "end_s": round(self.end_s, 1), "path": round(self.path, 1), "radius": round(self.radius, 1), "kind": self.kind, "active": round(self.active, 2)}


@dataclass
class AttemptReplay:
    path: str
    outcome: str | None
    igt_s: float
    rows: int
    warnings: list[dict[str, Any]] = field(default_factory=list)
    episodes: list[Episode] = field(default_factory=list)
    supervisor: list[dict[str, Any]] = field(default_factory=list)
    drift: dict[str, Any] = field(default_factory=dict)
    agent_path: float = 0.0
    true_path: float = 0.0
    cells: int = 0
    hits: int = 0
    false_alarms: int = 0
    others: int = 0
    caught: int = 0  # confined episodes with >= 1 warning
    map_tokens_max: int = 0
    map_tokens_mean: float = 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path, "outcome": self.outcome, "igt_s": round(self.igt_s, 1), "rows": self.rows, "warnings": self.warnings,
            "episodes": [e.to_json() for e in self.episodes], "supervisor": self.supervisor, "drift": self.drift,
            "agent_path": round(self.agent_path, 1), "true_path": round(self.true_path, 1), "cells": self.cells,
            "hits": self.hits, "false_alarms": self.false_alarms, "others": self.others, "caught": self.caught,
            "confined": sum(1 for e in self.episodes if e.kind == "confined"),
            "map_tokens_max": self.map_tokens_max, "map_tokens_mean": round(self.map_tokens_mean, 1),
        }


def _geometry(pts: Sequence[tuple[float, float, float]]) -> tuple[float, float]:
    """(path, radius around the centroid) of (t, x, z) points."""
    if len(pts) < 2:
        return 0.0, 0.0
    path = sum(math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(pts, pts[1:]))
    cx = sum(p[1] for p in pts) / len(pts)
    cz = sum(p[2] for p in pts) / len(pts)
    return path, max(math.hypot(p[1] - cx, p[2] - cz) for p in pts)


def true_episodes(oracle: Sequence[dict[str, Any]], igt0: int, *, stall_min_s: float = 60.0, confined_radius: float = 16.0) -> tuple[list[Episode], list[float]]:
    """No-progress episodes from the oracle (true inventory + position) and the true gain times."""
    pts: list[tuple[float, float, float]] = []
    gains: list[float] = []
    prev: dict[str, int] | None = None
    deaths = 0
    for r in oracle:
        tk, pos = r.get("igt_ticks"), r.get("pos")
        if tk is None or not pos:
            continue
        t = (int(tk) - igt0) / TICKS_PER_SECOND
        inv = _inv_total(r.get("inventory"))
        if prev is not None and _gained(prev, inv):
            gains.append(t)
        prev = inv
        d = int(r.get("scenario_deaths") or 0)
        if d > deaths:
            deaths = d
            gains.append(t)  # a death splits episodes (it is not a loop)
        pts.append((t, float(pos[0]), float(pos[2])))
    out: list[Episode] = []
    if not pts:
        return out, gains
    bounds = [pts[0][0]] + sorted(g for g in gains if pts[0][0] < g < pts[-1][0]) + [pts[-1][0]]
    for a, b in zip(bounds, bounds[1:]):
        if b - a < stall_min_s:
            continue
        seg = [p for p in pts if a <= p[0] <= b]
        path, radius = _geometry(seg)
        bins = max(1, int((b - a) // 30.0))
        moving = 0
        for i in range(bins):
            lo, hi = a + i * 30.0, a + (i + 1) * 30.0 if i < bins - 1 else b
            if _geometry([p for p in seg if lo <= p[0] <= hi])[0] >= 3.0:
                moving += 1
        active = moving / bins
        kind = "stationary" if path < 20.0 or active < 0.4 else "confined" if radius <= confined_radius else "roaming"
        out.append(Episode(a, b, path, radius, kind, active))
    return out, gains


def replay_attempt(evidence: Path, cfg: SpatialConfig | None = None, *, stall_min_s: float = 60.0, confined_radius: float = 16.0, productive_s: float = 20.0, late_s: float = 30.0, map_every: int = 10) -> AttemptReplay | None:
    from rsg.commander.replay import _VEC, view_of  # the Commander replay's row parsing (no second parser)
    from rsg.worldmodel.spatial import approx_tokens

    rows = _jsonl(evidence / "agent_view.jsonl")
    if not rows:
        return None
    decisions = _jsonl(evidence / "decisions.jsonl")
    oracle = _jsonl(evidence / "oracle.jsonl")
    summ: dict[str, Any] = {}
    sp = evidence / "summary.json"
    if sp.exists():
        try:
            summ = json.loads(sp.read_text())
        except (OSError, json.JSONDecodeError):
            summ = {}
    cfg = cfg or SpatialConfig()
    mem = SpatialMemory(cfg)
    rows.sort(key=lambda r: float(r.get("t") or 0.0))
    t0_ticks = int(rows[0].get("igt_est") or 0)

    def igt_of_wall(w: float) -> float:
        best = min(rows, key=lambda r: abs(float(r.get("t") or 0.0) - w))
        return (int(best.get("igt_est") or 0) - t0_ticks) / TICKS_PER_SECOND

    # agent-side progress: milestones (decisions) + believed inventory gains (rows)
    progress: list[float] = [0.0]
    for d in decisions:
        if d.get("kind") == "milestone_reached":
            progress.append(igt_of_wall(float(d.get("t") or 0.0)))
    outcomes = sorted(((float(d.get("t") or 0.0), str(d.get("reason") or "")) for d in decisions if d.get("kind") == "skill_finished" and d.get("status") not in ("succeeded", "ok")), key=lambda a: a[0])
    sup_ev = [d for d in decisions if d.get("kind") == "stall_detected" or (d.get("kind") == "loop_detected" and not str(d.get("skill", "")).startswith(("reflex.", "survival.")))]
    oi = 0
    prev_inv: dict[str, int] | None = None
    warns: list[tuple[LoopWarning, float]] = []
    agent_pts: list[tuple[float, float, float]] = []
    toks: list[int] = []
    for n, r in enumerate(rows):
        wall = float(r.get("t") or 0.0)
        t = (int(r.get("igt_est") or 0) - t0_ticks) / TICKS_PER_SECOND
        while oi < len(outcomes) and outcomes[oi][0] <= wall:
            mem.on_outcome(outcomes[oi][1], t=t)
            oi += 1
        inv = r.get("inventory") or {}
        if inv.get("known"):
            cur = _inv_total(inv.get("counts"))
            if prev_inv is not None and _gained(prev_inv, cur):
                progress.append(t)
            prev_inv = cur
        death = ((r.get("death") or {}).get("v") or {})
        if isinstance(death, dict) and death.get("dead"):
            mem.on_death(t=t, cause=str(death.get("cause") or ""))
            progress.append(t)
            continue
        try:
            v = view_of(r)
        except Exception:  # noqa: BLE001 - a malformed row is skipped, as live
            continue
        v = _with_clock(v, int(r.get("igt_est") or 0) - t0_ticks)
        mem.observe_view(v)
        if mem.pos is not None:
            agent_pts.append((t, mem.pos[0], mem.pos[2]))
        last_p = max(p for p in progress if p <= t + 1e-6)
        w = mem.check_loop(since_progress_s=t - last_p)
        if w is not None:
            warns.append((w, t - last_p))
        if map_every and n % map_every == 0 and mem.pos is not None:
            toks.append(approx_tokens(mem.map_text()))
    # -- judge with the oracle ------------------------------------------------------------------------------------
    igt0 = None
    for o in oracle:
        if o.get("igt_ticks") is not None:
            igt0 = int(o["igt_ticks"])
            break
    # align: the oracle IGT at the first agent row
    if oracle and igt0 is not None:
        w0 = float(rows[0].get("t") or 0.0)
        first = min((o for o in oracle if o.get("igt_ticks") is not None), key=lambda o: abs(float(o.get("wall") or 0.0) - w0))
        igt0 = int(first["igt_ticks"])
    episodes, gains = true_episodes(oracle, igt0 or 0, stall_min_s=stall_min_s, confined_radius=confined_radius) if oracle else ([], [])
    true_pts = [((int(o["igt_ticks"]) - (igt0 or 0)) / TICKS_PER_SECOND, float(o["pos"][0]), float(o["pos"][2])) for o in oracle if o.get("igt_ticks") is not None and o.get("pos")]
    # drift: agent F3 position vs the oracle at the nearest wall time
    errs = []
    ow = [(float(o.get("wall") or 0.0), o) for o in oracle if o.get("pos")]
    if ow:
        for r in rows:
            v = (r.get("position") or {}).get("v")
            if not v or (r.get("position") or {}).get("s") not in ("ok", "low_confidence"):
                continue
            m = _VEC.search(str(v))
            if not m:
                continue
            wall = float(r.get("t") or 0.0)
            j = min(range(len(ow)), key=lambda i: abs(ow[i][0] - wall))
            if abs(ow[j][0] - wall) > 1.5:
                continue
            p = ow[j][1]["pos"]
            errs.append(math.hypot(float(m.group(1)) - float(p[0]), float(m.group(3)) - float(p[2])))
    errs.sort()
    drift = {"n": len(errs)}
    if errs:
        drift.update(median=round(errs[len(errs) // 2], 2), p95=round(errs[int(0.95 * (len(errs) - 1))], 2), max=round(errs[-1], 2), over_4b=sum(1 for e in errs if e > 4.0))
    rep = AttemptReplay(str(evidence), summ.get("outcome"), float(summ.get("igt_s") or (agent_pts[-1][0] if agent_pts else 0.0)), len(rows))
    rep.drift = drift
    rep.agent_path = _geometry(agent_pts)[0]
    rep.true_path = _geometry(true_pts)[0]
    rep.cells = len(mem.visited_cells())
    rep.episodes = episodes
    rep.supervisor = [{"kind": d.get("kind"), "igt_s": round(igt_of_wall(float(d.get("t") or 0.0)), 1), "skill": d.get("skill"), "detail": str(d.get("detail") or d.get("seconds_without_progress") or "")[:100]} for d in sup_ev]
    rep.map_tokens_max = max(toks) if toks else 0
    rep.map_tokens_mean = sum(toks) / len(toks) if toks else 0.0
    prod = sorted(set(gains) | {p for p in progress if p > 0.0})
    for w, sp_s in warns:
        verdict = "other"
        why = ""
        ep = next((e for e in episodes if e.kind == "confined" and e.start_s - late_s <= w.t <= e.end_s + 5.0), None)
        near_gain = next((g for g in prod if -productive_s <= g - w.t <= productive_s), None)
        tw = [p for p in true_pts if w.t - cfg.loop_window_s <= p[0] <= w.t]
        _tp, tr = _geometry(tw)
        if near_gain is not None:
            verdict, why = "false_alarm", f"progress at {near_gain:.0f}s"
        elif tw and tr > 2.0 * max(w.radius, 4.0) + 4.0:
            verdict, why = "false_alarm", f"true radius {tr:.0f}b (drift)"
        elif ep is not None:
            verdict, why = "hit", f"confined {ep.start_s:.0f}-{ep.end_s:.0f}s r{ep.radius:.0f}"
        rep.warnings.append({"t": round(w.t, 1), "kind": w.kind, "verdict": verdict, "why": why, "since_progress_s": round(sp_s, 1), "detail": w.detail[:140]})
    rep.hits = sum(1 for w in rep.warnings if w["verdict"] == "hit")
    rep.false_alarms = sum(1 for w in rep.warnings if w["verdict"] == "false_alarm")
    rep.others = sum(1 for w in rep.warnings if w["verdict"] == "other")
    rep.caught = sum(1 for e in episodes if e.kind == "confined" and any(e.start_s - late_s <= w["t"] <= e.end_s + 5.0 for w in rep.warnings))
    return rep


def _with_clock(view: Any, ticks: int) -> Any:
    """The view with its clock at ``ticks`` (``view_of`` already sets it from ``igt_est``; rebased here)."""
    try:
        import dataclasses

        clk = view.clock
        if dataclasses.is_dataclass(clk):
            return dataclasses.replace(view, clock=dataclasses.replace(clk, igt_ticks=ticks))
        if hasattr(clk, "model_copy"):
            return view.model_copy(update={"clock": clk.model_copy(update={"igt_ticks": ticks})})
    except Exception:  # noqa: BLE001
        pass
    return view


def attempt_dirs(roots: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    for r in roots:
        r = Path(r)
        if (r / "agent_view.jsonl").exists():
            out.append(r)
        else:
            out += sorted(p.parent for p in r.rglob("agent_view.jsonl"))
    return out


def summarize(reps: Sequence[AttemptReplay]) -> dict[str, Any]:
    conf = sum(1 for r in reps for e in r.episodes if e.kind == "confined")
    caught = sum(r.caught for r in reps)
    hits = sum(r.hits for r in reps)
    fa = sum(r.false_alarms for r in reps)
    oth = sum(r.others for r in reps)
    igt_h = sum(r.igt_s for r in reps) / 3600.0
    toks = [r.map_tokens_max for r in reps if r.map_tokens_max]
    meds = [r.drift["median"] for r in reps if "median" in r.drift]
    return {
        "attempts": len(reps), "igt_hours": round(igt_h, 2), "confined_stalls": conf, "caught": caught, "recall": round(caught / conf, 2) if conf else None,
        "warnings": hits + fa + oth, "hits": hits, "false_alarms": fa, "other": oth, "false_alarms_per_igt_hour": round(fa / igt_h, 2) if igt_h else None,
        "roaming_stalls": sum(1 for r in reps for e in r.episodes if e.kind == "roaming"), "stationary_stalls": sum(1 for r in reps for e in r.episodes if e.kind == "stationary"),
        "map_tokens_max": max(toks) if toks else 0, "drift_median_of_medians": sorted(meds)[len(meds) // 2] if meds else None,
        "drift_max": max((r.drift.get("max", 0.0) for r in reps), default=0.0),
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsg.worldmodel.spatial_replay", description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("dirs", nargs="+", help="attempt evidence dirs or trees of them")
    ap.add_argument("--cfg", default="{}", help="SpatialConfig overrides as JSON")
    ap.add_argument("--json", default=None, help="write the per-attempt report here")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    cfg = SpatialConfig.model_validate(json.loads(a.cfg))
    reps = [r for d in attempt_dirs(Path(x) for x in a.dirs) if (r := replay_attempt(d, cfg)) is not None]
    s = summarize(reps)
    if not a.quiet:
        for r in reps:
            if r.warnings or any(e.kind == "confined" for e in r.episodes):
                print(f"{Path(r.path).name}: {r.outcome} igt {r.igt_s:.0f}s path {r.agent_path:.0f}/{r.true_path:.0f}b drift {r.drift.get('median')}/{r.drift.get('max')} "
                      f"episodes {[e.to_json() for e in r.episodes if e.kind != 'stationary']} warnings {[(w['t'], w['kind'], w['verdict'], w['why']) for w in r.warnings]}")
    print(json.dumps(s))
    if a.json:
        Path(a.json).write_text(json.dumps({"config": cfg.model_dump(), "summary": s, "attempts": [r.to_json() for r in reps]}, indent=1))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["AttemptReplay", "Episode", "attempt_dirs", "replay_attempt", "summarize", "true_episodes"]
