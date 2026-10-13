"""Overnight watcher (2026-10-13): exits with one JSON line when the newest attempt needs the coordinator.

    python watch.py <attempts dir> [--stuck-ticks 1200] [--poll 15]

Reasons: ended (summary.json written), death, paused (operator pause on for 60 s+), stuck (the last 60 s of game time
brought no inventory change, no move of 3+ blocks, no dimension change and no milestone), stale (no oracle sample for
5 min while the attempt process runs). Reads the attempt's own evidence files (oracle.jsonl is the scoring channel; it
never reaches the agent).
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path


def newest(root: Path) -> Path | None:
    dirs = [d for d in root.glob("*/2026*") if d.is_dir()]
    return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None


def inv_key(inv: object) -> tuple:
    out: dict[str, int] = {}
    for it in inv or []:
        if isinstance(it, dict):
            k = str(it.get("id") or it.get("item") or "")
            out[k] = out.get(k, 0) + int(it.get("count") or 1)
    return tuple(sorted(out.items()))


def tail_samples(path: Path, n: int = 1200) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def paused() -> bool:
    p = Path.home() / ".rsg" / "operator_pause.json"
    try:
        return bool(json.loads(p.read_text()).get("paused"))
    except (OSError, ValueError):
        return False


def mem_free_pct() -> float | None:
    try:
        out = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if "free percentage" in line:
            try:
                return float(line.rsplit(":", 1)[1].strip().rstrip("%"))
            except ValueError:
                return None
    return None


def running() -> bool:
    return subprocess.run(["pgrep", "-f", "rsg.live run"], capture_output=True).returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--stuck-ticks", type=int, default=1200)
    ap.add_argument("--poll", type=float, default=15.0)
    ap.add_argument("--attempt", default="")
    a = ap.parse_args()
    root = Path(a.root)
    att = Path(a.attempt) if a.attempt else None
    pause_since: float | None = None
    low_mem = 0
    deaths0 = None
    milestones0 = None
    while True:
        cur = att or newest(root)
        if cur is None:
            time.sleep(a.poll)
            continue

        def done(reason: str, **kw: object) -> int:
            print(json.dumps({"reason": reason, "attempt": str(cur), **kw}), flush=True)
            return 0

        if (cur / "summary.json").exists():
            return done("ended")
        dec = (cur / "decisions.md").read_text(encoding="utf-8", errors="replace") if (cur / "decisions.md").exists() else ""
        deaths = dec.count("**DEATH**")
        milestones = dec.count("**MILESTONE**")
        if deaths0 is None:
            deaths0, milestones0 = deaths, milestones
        if deaths > deaths0:
            return done("death")
        free = mem_free_pct()
        low_mem = low_mem + 1 if (free is not None and free < 12) else 0
        if low_mem >= 2:
            return done("memory", mem_free_pct=free)
        if paused():
            pause_since = pause_since or time.time()
            if time.time() - pause_since >= 60:
                return done("paused")
        else:
            pause_since = None
        samples = tail_samples(cur / "oracle.jsonl")
        if samples and running():
            last = samples[-1]
            if time.time() - (cur / "oracle.jsonl").stat().st_mtime > 300 and not paused():
                return done("stale")
            t_end = int(last.get("igt_ticks") or 0)
            window = [s for s in samples if int(s.get("igt_ticks") or 0) >= t_end - a.stuck_ticks]
            first = window[0] if window else None
            if first is not None and t_end - int(first.get("igt_ticks") or 0) >= a.stuck_ticks * 0.95 and milestones == milestones0:
                p0, p1 = first.get("pos") or [0, 0, 0], last.get("pos") or [0, 0, 0]
                moved = max(math.dist(p0, s.get("pos") or p0) for s in window)
                same_inv = len({inv_key(s.get("inventory")) for s in window}) == 1
                same_dim = len({s.get("dimension") for s in window}) == 1
                if moved < 3.0 and same_inv and same_dim:
                    return done("stuck", igt_s=round(t_end / 20), pos=[round(v, 1) for v in p1], moved=round(moved, 2))
            # the long window (live 2026-10-13: 2.5 h pushed around by water in a 5-block area, never "still" for 60 s):
            # 3 minutes of game time within ~6 blocks, at most one inventory change and no milestone
            t_long = t_end - 3 * 1200
            win = [s for s in samples if int(s.get("igt_ticks") or 0) >= t_long]
            if win and t_end - int(win[0].get("igt_ticks") or 0) >= 3 * 1200 * 0.95 and milestones == milestones0:
                p0 = win[0].get("pos") or [0, 0, 0]
                spread = max(math.dist(p0, s.get("pos") or p0) for s in win)
                changes = sum(1 for a, b in zip(win, win[1:]) if inv_key(a.get("inventory")) != inv_key(b.get("inventory")))
                if spread < 6.0 and changes <= 1:
                    return done("stuck_long", igt_s=round(t_end / 20), pos=[round(v, 1) for v in (win[-1].get("pos") or [])], spread=round(spread, 2), inv_changes=changes)
            if milestones != milestones0:
                milestones0 = milestones
        time.sleep(a.poll)


if __name__ == "__main__":
    sys.exit(main())
