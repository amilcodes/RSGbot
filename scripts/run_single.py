"""Sequential live attempts on ONE practice instance with one arm (``rsg segment ab`` needs two arms).

    .venv/bin/python scripts/run_single.py S1_wood_to_stone direct2@early --instance 1 --n 4
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from rsg.commander.cli import build_overrides
from rsg.live import parallel as par
from rsg.live.paths import live_paths
from rsg.live.profile import live_settings
from rsg.practice.instances import resolve_instance


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("segment")
    ap.add_argument("arm")
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--n", type=int, default=4)
    ap.add_argument("--escalation", default="opus")
    ap.add_argument("--budget-usd", type=float, default=5000.0, help="shadow (API-equivalent) cap per attempt; the Max plan is not billed per token")
    ap.add_argument("--igt-budget", type=float, default=None, help="game-time cap per attempt (s)")
    ap.add_argument("--wall-budget", type=float, default=None, help="real-time cap per attempt (s); game time is what counts")
    ap.add_argument("--variants", default="", help="comma list of scenario variants (default: the segment pool)")
    a = ap.parse_args()
    from rsg.commander import segments as _segs  # noqa: F401 - registers the segments

    ov = build_overrides(commander="sonnet", effort="medium", escalation=a.escalation, glance="advisory", checkin_s=None, critic="on", provider="claude_code", budget_usd=a.budget_usd, mode="training", budget_profile="max")
    lp = live_paths(live_settings(None))
    inst = resolve_instance(a.instance)
    pool = par.variant_pool(a.segment, [int(v) for v in a.variants.split(",")] if a.variants else None)
    for k in range(a.n):
        slot = par.Slot(round=k, arm=a.arm, instance=a.instance, variant=pool[k % len(pool)])
        argv = par.slot_argv(slot, a.segment, commander_config=ov, operator_log=lp.operator_log, results=lp.results, igt_budget=a.igt_budget)
        if a.wall_budget:
            argv += ["--wall-budget", str(a.wall_budget)]
        env = par.slot_env(inst, "practice_lean", par._fb_of(inst), base=os.environ)
        print(f"attempt {k + 1}/{a.n}: {a.arm} on i{a.instance} variant {slot.variant}", flush=True)
        r = subprocess.run(argv, env=env, capture_output=True, text=True)
        last = par.last_json(r.stdout) or {}
        print(json.dumps({"rc": r.returncode, "outcome": last.get("outcome"), "reason": str(last.get("reason") or last.get("cause") or "")[:200]}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
