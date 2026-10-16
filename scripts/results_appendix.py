"""Rows for RESULTS_LOG.md's "every attempt" appendix, from live/operator_log.md and each attempt's decisions.md.

    python scripts/results_appendix.py ../live [--after "2026-10-13 17:56"]

One row per attempt that ended (oldest first): ended | segment | game | policy | decider | spawn | outcome | IGT s | deaths |
decisions | portal milestones. The decider is the model of the first DECIDE line; kit milestones (ow.*) are left out.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

END = re.compile(r"^- (\d{4}-\d\d-\d\d \d\d:\d\d):\d\d \[segment (\S+)\] attempt (\S+) end -> (.*?) igt=([\d.]+)s .*?deaths=(\d+) evidence=(.*?) summary=")
START = re.compile(r"\] attempt (\S+) start -> .*?variant=(\d+)")
MODEL = re.compile(r"DECIDE #\d+ (claude-[a-z]+-[\d-]+|gpt-[\w.-]+)")


def decider(text: str) -> str:
    m = MODEL.search(text)
    if not m:
        return "-"
    model = m.group(1)
    if model.startswith("claude-"):
        _, name, ver = model.split("-", 2)
        return f"{name} {ver.replace('-', '.')}"
    return model.removeprefix("gpt-").replace("-", " ", 1).join(("gpt-", ""))


STARTED = re.compile(r"^- (\d{4}-\d\d-\d\d \d\d:\d\d):\d\d \[segment (\S+)\] attempt (\S+) start -> .*?variant=(\d+)")


def rows(live: Path, after: str | None) -> list[str]:
    import time

    log = (live / "operator_log.md").read_text(encoding="utf-8", errors="replace").splitlines()
    variants = {m.group(1): m.group(2) for line in log if (m := START.search(line))}
    ended_ids = {m.group(3) for line in log if (m := END.match(line))}
    out = []
    # attempts stopped before they wrote an end record (no summary): "stopped by operator (not finalized)"; one still
    # writing (decisions.md changed in the last 10 minutes) is left out
    for line in log:
        m = STARTED.match(line)
        if not m or m.group(3) in ended_ids:
            continue
        _, seg, att, var = m.groups()
        dirs = list((live / "attempts").glob(f"*/{seg}/{att}")) or list((live / "attempts").glob(f"*/*/{att}"))
        if not dirs or not (dirs[0] / "decisions.md").exists():
            continue
        d = dirs[0] / "decisions.md"
        if time.time() - d.stat().st_mtime < 600 or "DECIDE #" not in d.read_text(encoding="utf-8", errors="replace"):
            continue
        ended = time.strftime("%Y-%m-%d %H:%M", time.localtime(d.stat().st_mtime))
        if after and ended <= after:
            continue
        text = d.read_text(encoding="utf-8", errors="replace")
        n = len(re.findall(r"DECIDE #\d+", text))
        miles = sorted({x for x in re.findall(r"MILESTONE\*\* (\S+)", text) if not x.startswith("ow.")})
        out.append((ended, f"| {ended} | {seg} | {att.rsplit('-', 1)[-1]} | {att.split('-')[2]} | {decider(text)} | v{var} | stopped by operator (not finalized) |  | 0 | {n} | {', '.join(miles)} |"))
    for line in log:
        m = END.match(line)
        if not m:
            continue
        ended, seg, att, outcome, igt, deaths, evidence = m.groups()
        if after and ended <= after:
            continue
        game = att.rsplit("-", 1)[-1]
        policy = att.split("-")[2] if att.count("-") >= 3 else "-"
        text = ""
        p = Path(evidence) / "decisions.md"
        if p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
        n = len(re.findall(r"DECIDE #\d+", text))
        miles = sorted({x for x in re.findall(r"MILESTONE\*\* (\S+)", text) if not x.startswith("ow.")})
        out.append((ended, f"| {ended} | {seg} | {game} | {policy} | {decider(text)} | v{variants.get(att, '?')} | {outcome.strip()} | "
                   f"{float(igt):.0f} | {deaths} | {n} | {', '.join(miles)} |"))
    return [r for _, r in sorted(out)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("live", type=Path)
    ap.add_argument("--after", default=None)
    a = ap.parse_args()
    for r in rows(a.live, a.after):
        print(r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
