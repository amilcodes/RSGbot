"""``python -m rsg.live.inspect``: read one attempt's evidence (analysis helpers and a watcher).
The package home of the night's ``cmdr.summarize``, ``watch.py`` and the attempt-finding one-liners.

    latest [--segment S] [--root DIR]     the newest attempt directory (under <paths.live_dir>/attempts)
    summary [ATTEMPT] [--json]            model calls / tokens / latency by role and model, Commander
                                          programs and plans, fallbacks, milestones (decisions + oracle
                                          timeline), skill outcomes, the results row's outcome
    trace [ATTEMPT] [--follow] [--interval S]
                                          a readable line per Commander line / step / call and per notable
                                          decision event; ``--follow`` keeps tailing until summary.json appears

ATTEMPT defaults to the latest attempt. Training / validation evidence only: privileged oracle files
are read for judging, never fed back to the agent.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

NOTABLE = ("alarm_raised", "milestone_reached", "skill_finished", "replan_forced", "reflex_fired", "stall_detected")


def rows(path: Path) -> Iterator[dict[str, Any]]:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            yield r


def attempts_root(root: Path | None = None) -> Path:
    if root is not None:
        return root
    from .paths import live_paths

    return live_paths().attempts


def is_attempt(p: Path) -> bool:
    return p.is_dir() and any((p / n).exists() for n in ("spec.json", "decisions.jsonl", "summary.json"))


def latest_attempt(root: Path, segment: str | None = None) -> Path | None:
    """Newest ``<root>/<segment>/<attempt>`` or ``<root>/i<N>/<segment>/<attempt>`` (practice instance N)
    folder (attempt ids are timestamps); None when none."""
    import re

    bases = [root] + (sorted(p for p in root.iterdir() if p.is_dir() and re.fullmatch(r"i\d+", p.name)) if root.exists() else [])
    if segment:
        segs = [b / segment for b in bases]
    else:
        segs = [p for b in bases for p in b.iterdir() if p.is_dir() and not re.fullmatch(r"i\d+", p.name)]
    cands = [a for s in segs if s.is_dir() for a in s.iterdir() if is_attempt(a)]
    return max(cands, key=lambda p: (p.name, p.stat().st_mtime)) if cands else None


def summarize(ev: Path) -> dict[str, Any]:
    """Model calls by role:model, Commander programs / lines, milestones, skill outcomes (pure over files)."""
    out: dict[str, Any] = {"attempt": ev.name, "segment": ev.parent.name, "calls_by_model": {}, "tokens_by_model": {}, "programs": 0, "plans": [], "fallbacks": [], "lines": {}, "steps": {}, "milestones": [], "skills": {}}
    for r in rows(ev / "model_calls.jsonl"):
        key = f"{r.get('role')}:{r.get('model')}"
        out["calls_by_model"][key] = out["calls_by_model"].get(key, 0) + 1
        t = out["tokens_by_model"].setdefault(key, {"in": 0, "out": 0, "latency_s": 0.0, "errors": 0})
        t["in"] += int(r.get("tokens_in") or 0)
        t["out"] += int(r.get("tokens_out") or 0)
        t["latency_s"] = round(t["latency_s"] + float(r.get("latency_ms") or 0) / 1000.0, 1)
        if r.get("outcome") not in ("ok", "accepted", None):
            t["errors"] += 1
    for r in rows(ev / "commander.jsonl"):
        k = r.get("kind")
        if k == "program":
            out["programs"] += 1
            if len(out["plans"]) < 12:
                steps = " ; ".join(f"{s.get('op')} {s.get('args')}"[:60] for s in r.get("steps") or [])
                out["plans"].append(f"P{r.get('no')} {r.get('model')}: {str(r.get('intent'))[:100]} | {steps}")
        elif k == "line":
            tag = str(r.get("tag"))
            out["lines"][tag] = out["lines"].get(tag, 0) + 1
            if tag in ("FALLBACK", "PAUSE") and len(out["fallbacks"]) < 10:
                out["fallbacks"].append(str(r.get("text"))[:200])
        elif k == "step":
            key = f"{r.get('op')}:{r.get('outcome')}"
            out["steps"][key] = out["steps"].get(key, 0) + 1
    for r in rows(ev / "decisions.jsonl"):
        k = r.get("kind")
        if k == "milestone_reached":
            out["milestones"].append(r.get("milestone") or r.get("milestone_id") or r.get("id"))
        elif k == "skill_finished":
            key = f"{r.get('skill')}:{r.get('status')}:{r.get('reason')}"
            out["skills"][key] = out["skills"].get(key, 0) + 1
    if (ev / "oracle.jsonl").exists():
        from .timeline import line, timeline

        tl = timeline(ev)
        out["oracle_milestones"] = tl.get("milestones", {})
        out["timeline"] = line(tl)
    s = ev / "summary.json"
    if s.exists():
        try:
            row = json.loads(s.read_text(encoding="utf-8"))
            out["result"] = {k: row.get(k) for k in ("outcome", "failure_cause", "igt_s", "rta_s", "deaths", "arbiter", "mode", "input_path", "capture_path", "variant", "scenario")}
        except ValueError:
            pass
    return out


def trace_line(source: str, r: dict[str, Any]) -> str | None:
    """One readable line for a commander.jsonl / decisions.jsonl row; None to skip (pure)."""
    k = r.get("kind")
    if source == "commander":
        if k == "line":
            t = str(r.get("text"))
            if r.get("tag") == "PLAN" and t.startswith("  "):
                return f"    {t[:200]}"
            return f"L {r.get('tag')} {t[:300]}"
        if k == "step":
            return f"S {r.get('op')} {r.get('outcome')} {r.get('reason') or ''} igt={r.get('igt_used_s')} {str(r.get('verify') or '')[:200]}".rstrip()
        if k == "call":
            return f"C {r.get('role')} {r.get('model')} {r.get('latency_s')}s{' ERROR ' + str(r.get('error')) if r.get('error') else ''}"
        if k == "program":
            return f"P{r.get('no')} {r.get('model')}: {str(r.get('intent'))[:160]}"
        return None
    if k in NOTABLE:
        rest = {kk: v for kk, v in r.items() if kk not in ("t", "kind")}
        return f"D {k} {json.dumps(rest, default=str)[:250]}"
    return None


def trace(ev: Path, *, follow: bool = False, interval: float = 2.0, emit: Callable[[str], Any] = print, sleep: Callable[[float], Any] = time.sleep, max_polls: int | None = None) -> int:
    seen = {"commander": 0, "decisions": 0}
    polls = 0
    while True:
        for src in ("commander", "decisions"):
            p = ev / f"{src}.jsonl"
            if not p.exists():
                continue
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for raw in lines[seen[src]:]:
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                s = trace_line(src, r) if isinstance(r, dict) else None
                if s:
                    emit(s)
            seen[src] = len(lines)
        polls += 1
        if not follow or (ev / "summary.json").exists() or (max_polls is not None and polls >= max_polls):
            return 0
        sleep(interval)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.inspect", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=None, help="attempts root (default <paths.live_dir>/attempts)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("latest")
    p.add_argument("--segment", default=None)
    p = sub.add_parser("summary")
    p.add_argument("attempt", nargs="?", type=Path)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("trace")
    p.add_argument("attempt", nargs="?", type=Path)
    p.add_argument("--follow", action="store_true")
    p.add_argument("--interval", type=float, default=2.0)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    root = attempts_root(a.root)
    if a.cmd == "latest":
        p = latest_attempt(root, a.segment)
        print(p if p else "")
        return 0 if p else 1
    ev = a.attempt or latest_attempt(root)
    if ev is None or not Path(ev).is_dir():
        print(f"no attempt found under {root}", file=sys.stderr)
        return 1
    ev = Path(ev)
    if a.cmd == "summary":
        s = summarize(ev)
        if a.json:
            print(json.dumps(s, indent=1, default=str))
        else:
            print(f"{s['segment']}/{s['attempt']}: {json.dumps(s.get('result') or {}, default=str)}")
            print(f"  timeline: {s.get('timeline', '-')}")
            print(f"  calls: {', '.join(f'{k} x{v}' for k, v in s['calls_by_model'].items()) or 'none'}")
            print(f"  programs {s['programs']}; steps {json.dumps(s['steps'])}; lines {json.dumps(s['lines'])}")
            for pl in s["plans"]:
                print(f"  {pl}")
            for fb in s["fallbacks"]:
                print(f"  ! {fb}")
            print(f"  milestones: {', '.join(map(str, s['milestones'])) or 'none'}")
        return 0
    print(ev)
    return trace(ev, follow=a.follow, interval=a.interval)


__all__ = ["is_attempt", "latest_attempt", "main", "rows", "summarize", "trace", "trace_line"]

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
