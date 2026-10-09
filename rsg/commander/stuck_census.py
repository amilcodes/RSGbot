"""R6 step 0: an offline census of today's no-progress / stuck detectors (docs/STUDY_EARLY_GAME.md section 8).

For every attempt under a root (a directory with an ``events.jsonl``), in event order: which of today's detectors
fired (section 1.6 of the study doc), which fired first, how often each fired, the IGT of each firing, and what the
next decision did (the first ``STEP`` line after it: the same op as the step before the firing -> ``repeated``,
another op -> ``changed``, none -> ``none``). The layered detector's thresholds start from these numbers.

    python -m rsg.commander.stuck_census ../live/attempts --out ../live/checks/study_early/stuck_census.json

Read-only over the evidence; never imports the game, the oracle or a model. The oracle's files are not read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

DETECTORS = (
    "supervisor.stall",  # rsg/supervisor/stall.py: StallDetected
    "supervisor.loop",  # LoopDetected (same skill + args failing K times)
    "commander.watchdog",  # planner.py: no milestone / exit-gate progress (FALLBACK "no objective progress", advisory "watchdog")
    "direct.no_effect",  # direct.py: decisions in a row that changed nothing
    "step_guard.no_progress",  # monitor.py: an ABORT by a no_progress guard
    "spatial.loop",  # spatial memory LOOP lines (stuck_area / oscillating)
    "motor.no_progress",  # a skill ended motor.blocked (the motor's own no-progress check)
)
LAYER_OF = {"supervisor.stall": "L4", "supervisor.loop": "L3", "commander.watchdog": "L5", "direct.no_effect": "L5", "step_guard.no_progress": "L1", "spatial.loop": "L2", "motor.no_progress": "L1"}

_STEP_CMD = re.compile(r"^\d+/\d+\s+(\S+)")
_STEP_DIRECT = re.compile(r"^#\d+\s+(?:skill|prims|v2):\s+(\S+)")


def classify(ev: dict[str, Any]) -> str | None:
    """The detector an event shows, or None."""
    kind = ev.get("kind")
    if kind == "stall_detected":
        return "supervisor.stall"
    if kind == "loop_detected":
        return "supervisor.loop"
    if kind == "skill_finished" and ev.get("reason") in ("motor.blocked", "motor.no_progress"):
        return "motor.no_progress"
    if kind != "commander.line":
        return None
    tag, text = str(ev.get("tag", "")), str(ev.get("text", ""))
    if tag == "ABORT" and "guard no_progress" in text:
        return "step_guard.no_progress"
    if tag == "LOOP":
        return "spatial.loop"
    if "no objective progress" in text or (tag == "ADVISE" and "watchdog:" in text) or "no_progress_global" in text:
        return "commander.watchdog"
    if "changed nothing" in text and tag in ("FALLBACK", "ADVISE", "TRIGGER", "DECIDE"):
        return "direct.no_effect"
    return None


def step_op(ev: dict[str, Any]) -> str | None:
    """The op of a ``STEP`` line (Commander ``1/4 gather -> ...``; Direct ``#3 skill: gather ...``)."""
    if ev.get("kind") != "commander.line" or ev.get("tag") != "STEP":
        return None
    text = str(ev.get("text", ""))
    m = _STEP_CMD.match(text) or _STEP_DIRECT.match(text)
    return m.group(1) if m else None


def _events(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                yield ev


def census_attempt(attempt: Path) -> dict[str, Any]:
    evs = sorted(_events(attempt / "events.jsonl"), key=lambda e: int(e.get("seq") or 0))
    tick: int | None = None
    last_op: str | None = None
    firings: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []  # firings whose next decision is not seen yet
    for ev in evs:
        st = ev.get("stamp")
        if isinstance(st, dict) and isinstance(st.get("tick"), int):
            tick = st["tick"]
        op = step_op(ev)
        if op is not None:
            for f in waiting:
                f["next_op"] = op
                f["after"] = "repeated" if f["op_before"] is not None and op == f["op_before"] else "changed"
            waiting = []
            last_op = op
            continue
        det = classify(ev)
        if det is None:
            continue
        f = {"detector": det, "layer": LAYER_OF[det], "igt_s": None if tick is None else round(tick / 20.0, 1), "op_before": last_op, "next_op": None, "after": "none"}
        firings.append(f)
        waiting.append(f)
    counts = Counter(f["detector"] for f in firings)
    after: dict[str, dict[str, int]] = {}
    for f in firings:
        a = after.setdefault(f["detector"], {"changed": 0, "repeated": 0, "none": 0})
        a[f["after"]] += 1
    first = firings[0] if firings else None
    return {
        "attempt": attempt.name,
        "steps": sum(1 for e in evs if step_op(e) is not None),
        "firings": len(firings),
        "first": first["detector"] if first else None,
        "first_igt_s": first["igt_s"] if first else None,
        "counts": dict(counts),
        "after": after,
        "sequence": [f"{'?' if f['igt_s'] is None else f['igt_s']}s {f['detector']} -> {f['after']}" for f in firings[:40]],
        "times": [[f["detector"], f["igt_s"]] for f in firings],
    }


def find_attempts(root: Path) -> list[Path]:
    return sorted({p.parent for p in root.rglob("events.jsonl")})


def census(root: Path) -> dict[str, Any]:
    rows = []
    for a in find_attempts(root):
        r = census_attempt(a)
        r["path"] = str(a.relative_to(root)) if a != root else "."
        rows.append(r)
    first = Counter(r["first"] for r in rows if r["first"])
    counts: Counter[str] = Counter()
    after: dict[str, Counter[str]] = {}
    gaps: dict[str, list[float]] = {}
    for r in rows:
        counts.update(r["counts"])
        for d, a in r["after"].items():
            after.setdefault(d, Counter()).update(a)
    for r in rows:
        last: dict[str, float] = {}
        for d, t in r.pop("times"):
            if t is None:
                continue
            if d in last:
                gaps.setdefault(d, []).append(round(t - last[d], 1))
            last[d] = t
    by_layer: Counter[str] = Counter()
    for d, n in counts.items():
        by_layer[LAYER_OF[d]] += n
    return {
        "root": str(root),
        "attempts": len(rows),
        "attempts_with_firings": sum(1 for r in rows if r["firings"]),
        "first_fired": dict(first.most_common()),
        "counts": dict(counts.most_common()),
        "by_layer": dict(sorted(by_layer.items())),
        "after": {d: dict(c) for d, c in sorted(after.items())},
        "repeat_gap_s": {d: {"n": len(g), "median": sorted(g)[len(g) // 2] if g else None, "min": min(g) if g else None} for d, g in sorted(gaps.items())},
        "detectors": list(DETECTORS),
        "per_attempt": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("root", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    out = census(a.root)
    text = json.dumps(out, indent=1, sort_keys=False)
    if a.out is not None:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text + "\n", encoding="utf-8")
    summary = {k: out[k] for k in ("attempts", "attempts_with_firings", "first_fired", "counts", "by_layer", "after", "repeat_gap_s")}
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
