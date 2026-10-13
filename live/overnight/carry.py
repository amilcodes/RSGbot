"""Carry note for a CONTINUE attempt: the stopped attempt's latest steps first, then its last chapter summary and
pinned notes (the model's own words; planner data). Usage: python carry.py <attempt dir> <out file> [--steps 12]"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def main() -> int:
    att, out = Path(sys.argv[1]), Path(sys.argv[2])
    n = int(sys.argv[sys.argv.index("--steps") + 1]) if "--steps" in sys.argv else 12
    summ = notes = None
    for name in ("decisions.jsonl", "model_calls.jsonl", "commander.jsonl"):
        p = att / name
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            v = d.get("summary") or (d.get("extra") or {}).get("summary")
            if isinstance(v, str) and len(v) > 200:
                summ = v
            nt = d.get("notes")
            if isinstance(nt, str) and len(nt) > 50:
                notes = nt
    steps = []
    dec = att / "decisions.md"
    if dec.exists():
        for line in dec.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r'- `[^`]*` DECIDE (#\d+) \S+ [\d.]+s ~\$[\d.]+ ch[\d.]+ saw "(.*?)" why "(.*?)"', line)
            if m:
                steps.append(f"{m.group(1)} saw: {m.group(2)} | why: {m.group(3)}")
    parts = []
    if steps:
        parts.append("YOUR LAST STEPS BEFORE THE RESTART (most recent last):\n" + "\n".join(s[:420] for s in steps[-n:]))
    if notes:
        parts.append("PINNED NOTES: " + notes.strip())
    if summ:
        parts.append("LAST CHAPTER SUMMARY (may be older than the steps above): " + summ.strip())
    out.write_text("\n\n".join(parts), encoding="utf-8")
    print(len(steps), len(notes or ""), len(summ or ""), out.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
