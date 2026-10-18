"""Live action-mix bench: the game ticks each body action costs through the whole live stack, lockstep on or off.

A scripted Direct v2 pilot (no model calls; vision off) plays one action per decision from a fixed list on a
practice instance already in a world (segment FULL_rsg_lives: the 'continue' setup, nothing teleported), then
idles until the IGT budget ends the attempt. The attempt folder's commander.jsonl carries each action's measured
IGT (the same numbers as the 2026-10-18 time-leak analysis).

    PYTHONPATH=. .venv/bin/python scripts/bench_action_mix.py --instance 1 --lockstep on|off
    PYTHONPATH=. .venv/bin/python scripts/bench_action_mix.py --report <attempt dir> [<attempt dir> ...]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
from pathlib import Path

MIX = [
    ("scan", "views=8 pitch=10"),
    ("look", "dyaw=90 dpitch=0"),
    ("look_at", "target=bearing:0"),
    ("move", "keys=forward ticks=20"),
    ("wait_ticks", "ticks=5"),
    ("use", "ticks=1"),
    ("attack", "ticks=1"),
    ("hotbar", "slot=2"),
    ("hit", "n=3 gap=12"),
    ("move", "keys=forward,sprint ticks=40"),
    ("inventory", "action=open"),
    ("click_slot", "slot=36"),
    ("click_slot", "slot=36"),
    ("inventory", "action=close"),
    ("hotbar", "slot=1"),
    ("look", "dyaw=-90 dpitch=20"),
    ("wait_ticks", "ticks=20"),
    ("move", "keys=back ticks=20"),
]
TAIL = ("wait_ticks", "ticks=40")
MIXES = {
    "all": MIX,
    # walking checked against the oracle's positions: away from whatever is ahead, then each direction
    "walk": [("look", "dyaw=180 dpitch=0"), ("move", "keys=forward ticks=20"), ("move", "keys=back ticks=20"), ("move", "keys=left ticks=10"),
             ("move", "keys=right ticks=10"), ("move", "keys=forward,sprint ticks=30"), ("wait_ticks", "ticks=5")],
}


def answers(mix: list[tuple[str, str]] = MIX) -> list[dict]:
    out = [{"observation": "bench", "reasoning": "bench", "plan": "action mix", "actions": [{"do": d, "args": a, "why": "bench"}], "notes": None, "summary": None} for d, a in mix]
    out.append({"observation": "bench", "reasoning": "bench", "plan": "idle", "actions": [{"do": TAIL[0], "args": TAIL[1], "why": "end"}], "notes": None, "summary": None})
    return out


def run(instance: int, lockstep: bool, igt_budget: float, mix: str = "all") -> dict:
    os.environ.setdefault("RSG__VISION__ENABLED", "false")
    from rsg.commander.testing import FakeSessionScript, FixedCritic, FixedGlance, ScriptedCommander, fake_session_provider
    from rsg.live import __main__ as live_main
    from rsg.live import director as D
    from rsg.live.parallel import ARM_VARIANTS

    script = FakeSessionScript(answers(MIXES[mix]))
    v1 = ScriptedCommander([{"observation": "v1", "plan": "v1", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    clients = {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    orig = D.DirectorOptions

    def with_clients(**kw):  # run_one imports DirectorOptions at call time
        kw["commander_clients"] = clients
        return orig(**kw)

    D.DirectorOptions = with_clients  # type: ignore[assignment]
    cfg = {**ARM_VARIANTS["pure"], "provider": "scripted", "lockstep": lockstep}
    cfg["direct2"] = {**cfg["direct2"], "max_actions": 1} if "max_actions" in cfg["direct2"] else dict(cfg["direct2"])
    a = live_main.parser().parse_args(["run", "FULL_rsg_lives", "--arbiter", "direct2", "--mode", "training", "--background", "--instance", str(instance),
                                       "--knowledge", "none", "--igt-budget", str(igt_budget), "--commander-config", json.dumps(cfg)])
    try:
        return asyncio.run(live_main.run_one(a))
    finally:
        D.DirectorOptions = orig  # type: ignore[assignment]


def exact(d: str) -> None:
    """Exact ticks per action from the lockstep trace (RSG_LOCKSTEP_TRACE=1): the steps between each RUN and END."""
    rows = [json.loads(l) for l in open(Path(d) / "commander.jsonl")]
    tr = (json.loads((Path(d) / "summary.json").read_text()).get("lockstep") or {}).get("trace") or []
    runs, prev = [], 0.0
    for r in rows:  # every step between the previous action's end and this one's belongs to it (thinking is frozen)
        if r.get("kind") == "direct_action":
            runs.append((r["label"][:44], prev, r["t"]))
            prev = r["t"]
    per: dict[str, list[int]] = {}
    for lab, t0, t1 in runs:
        per.setdefault(lab, []).append(sum(n for n, _w, ts in tr if t0 < ts <= t1 + 0.05))
    print(f"== exact ticks per action (lockstep trace) {Path(d).name}")
    for lab, v in per.items():
        print(f"   {lab:44s} n={len(v):2d}  ticks {sorted(v)}")


def report(dirs: list[str]) -> None:
    for d in dirs:
        rows = [json.loads(l) for l in open(Path(d) / "commander.jsonl")]
        summ = json.loads((Path(d) / "summary.json").read_text()) if (Path(d) / "summary.json").exists() else {}
        print(f"== {Path(d).name}  lockstep={summ.get('lockstep')}")
        per: dict[str, list[float]] = {}
        for r in rows:
            if r.get("kind") != "direct_action":
                continue
            m = re.search(r"([\d.]+)s IGT", r.get("effects", ""))
            per.setdefault(r["label"][:44], []).append(float(m.group(1)) * 20 if m else 0.0)
        for lab, v in per.items():
            print(f"   {lab:44s} n={len(v):2d}  ticks median {statistics.median(v):6.1f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--lockstep", choices=("on", "off"), default="on")
    ap.add_argument("--igt-budget", type=float, default=60.0)
    ap.add_argument("--report", nargs="*")
    ap.add_argument("--mix", choices=tuple(MIXES), default="all")
    x = ap.parse_args()
    if x.report:
        report(x.report)
        for d in x.report:
            if (json.loads((Path(d) / "summary.json").read_text()).get("lockstep") or {}).get("trace"):
                exact(d)
        sys.exit(0)
    out = run(x.instance, x.lockstep == "on", x.igt_budget, x.mix)
    print(json.dumps({k: out.get(k) for k in ("outcome", "detail", "igt_s", "rta_s", "evidence_dir", "lockstep")}, default=str))
