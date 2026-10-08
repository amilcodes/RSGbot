"""Run the whole offline suite in parallel lanes and print one table of counts (the regression gate's runner).

    .venv/bin/python scripts/gate_lanes.py --out DIR [--lanes 3] [--jar auto|PATH|none] [--acceptance] [--only a,b]

One pytest process per ``tests/<dir>`` (logs in ``DIR/<dir>.log``), spread over ``--lanes`` parallel lanes by the
wall times of the last gate; ``tests/skills_nether`` gets a lane of its own. Then, with nothing else running, the
tests marked ``run_alone`` (timing-sensitive under machine load, e.g. the sim campaign; DEBT 2026-10-08 [cleanup])
in one process, and with ``--acceptance`` the opt-in ``acceptance`` sweeps. ``--jar auto`` sets
``RSG__PATHS__CLIENT_JAR_PATH`` to the user's 1.16.1 client jar when it exists (a read-only asset input that
un-skips ~93 tests). Writes ``DIR/summary.md`` (the docs/CLEANUP_GATE.md table) and exits 1 if anything failed.
No game input and no model calls (tests/conftest.py disables them).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JAR = Path.home() / "Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar"
DEFAULT_MARKS = "not acceptance"  # pyproject addopts; an explicit -m replaces it, so every -m below repeats it
OWN_LANE = ("skills_nether",)
# wall seconds per directory at the wave A2 gate (load 5-10 on 10 cores); unknown directories count 30 s
WALL_S = {
    "skills_nether": 553, "skills_endgame": 480, "skills_survival": 348, "skills_overworld": 317, "body_sim": 128,
    "commander": 96, "motor": 95, "live": 73, "perception_hud_gui": 55, "calculators": 49, "body_pixel": 45,
    "supervisor": 24, "policy_rocket": 18, "runner": 17, "perception_detector": 17,
}
COUNT_KINDS = ("passed", "failed", "error", "skipped", "xfailed", "xpassed", "deselected")


def test_dirs() -> list[str]:
    return sorted(p.name for p in (ROOT / "tests").iterdir() if p.is_dir() and any(p.glob("test_*.py")))


def plan_lanes(dirs: list[str], n: int) -> list[list[str]]:
    """Longest first onto the least loaded lane; OWN_LANE directories each get a lane of their own."""
    own = [[d] for d in dirs if d in OWN_LANE]
    lanes: list[list[str]] = [[] for _ in range(max(1, n))]
    load = [0.0] * len(lanes)
    for d in sorted((d for d in dirs if d not in OWN_LANE), key=lambda d: -WALL_S.get(d, 30)):
        i = load.index(min(load))
        lanes[i].append(d)
        load[i] += WALL_S.get(d, 30)
    return own + [lane for lane in lanes if lane]


def counts(text: str) -> dict[str, int]:
    """The counts of pytest's final summary line (an empty dict when there is none)."""
    tail = [ln for ln in text.splitlines() if re.search(r"\d+ (passed|failed|errors?|skipped|xfailed|xpassed|deselected)", ln)]
    out: dict[str, int] = {}
    for n, k in re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)", tail[-1] if tail else ""):
        key = "error" if k.startswith("error") else k
        out[key] = out.get(key, 0) + int(n)
    return out


class Gate:
    def __init__(self, out: Path, env: dict[str, str]) -> None:
        self.out, self.env = out, env
        self.rows: dict[str, tuple[int, float]] = {}  # name -> (exit code, wall s)
        self.lock = threading.Lock()

    def run(self, name: str, args: list[str]) -> None:
        t0 = time.monotonic()
        with open(self.out / f"{name}.log", "w") as log:
            rc = subprocess.call([sys.executable, "-m", "pytest", *args, "-q", "-rfE", "-p", "no:cacheprovider"], cwd=ROOT, env=self.env, stdout=log, stderr=subprocess.STDOUT)
        with self.lock:
            self.rows[name] = (rc, time.monotonic() - t0)
            print(f"{name}: exit {rc} in {time.monotonic() - t0:.0f}s", flush=True)

    def lane(self, dirs: list[str]) -> None:
        for d in dirs:
            self.run(d, [f"tests/{d}", "-m", f"{DEFAULT_MARKS} and not run_alone"])

    def table(self) -> tuple[str, int]:
        lines = ["| run | passed | failed/error | skipped | xfailed | xpassed | deselected | wall | exit |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        tot = dict.fromkeys(COUNT_KINDS, 0)
        bad = []
        for name in sorted(self.rows, key=lambda k: (k in ("run_alone", "acceptance"), k)):
            rc, wall = self.rows[name]
            text = (self.out / f"{name}.log").read_text(errors="replace")
            c = counts(text)
            fe = c.get("failed", 0) + c.get("error", 0)
            if name != "acceptance":  # rate measurements, recorded apart (docs/CLEANUP_GATE.md)
                for k in COUNT_KINDS:
                    tot[k] += c.get(k, 0)
                if name == "run_alone":  # its deselections ran in the lanes; the lanes deselected the tests it ran
                    tot["deselected"] -= c.get("deselected", 0) + sum(c.get(k, 0) for k in COUNT_KINDS if k != "deselected")
                # pytest exit 5 = nothing collected (a lane whose tests are all run_alone)
                if fe or rc not in (0, 5) or not c:
                    bad.append(name)
            lines.append(f"| {name} | {c.get('passed', 0)} | {fe} | {c.get('skipped', 0)} | {c.get('xfailed', 0)} | {c.get('xpassed', 0)} | {c.get('deselected', 0)} | {wall:.0f}s | {rc} |")
            lines += [f"|   `{ln[:150]}` | | | | | | | | |" for ln in text.splitlines() if ln.startswith(("FAILED", "ERROR"))]
        lines.append(f"| **total** (without acceptance) | **{tot['passed']}** | **{tot['failed'] + tot['error']}** | {tot['skipped']} | {tot['xfailed']} | {tot['xpassed']} | {tot['deselected']} | | |")
        if bad:
            lines.append(f"\nNot green: {', '.join(bad)}")
        return "\n".join(lines), len(bad)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True, help="log directory (created)")
    ap.add_argument("--lanes", type=int, default=3, help="parallel lanes besides skills_nether's own (default 3)")
    ap.add_argument("--jar", default="auto", help="auto (default): the 1.16.1 client jar when present | PATH | none")
    ap.add_argument("--acceptance", action="store_true", help="also run the opt-in acceptance sweeps, alone, at the end")
    ap.add_argument("--only", default="", help="comma-separated test directories (default: all)")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    jar = JAR if a.jar == "auto" else None if a.jar == "none" else Path(a.jar)
    if jar is not None and jar.is_file():
        env["RSG__PATHS__CLIENT_JAR_PATH"] = str(jar)
    elif a.jar not in ("auto", "none"):
        ap.error(f"no client jar at {jar}")
    dirs = [d for d in test_dirs() if not a.only or d in a.only.split(",")]
    gate = Gate(a.out, env)
    print(f"jar: {'set' if 'RSG__PATHS__CLIENT_JAR_PATH' in env else 'not set'}; lanes: {plan_lanes(dirs, a.lanes)}", flush=True)
    threads = [threading.Thread(target=gate.lane, args=(lane,)) for lane in plan_lanes(dirs, a.lanes)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    gate.run("run_alone", [*(f"tests/{d}" for d in dirs), "-m", f"{DEFAULT_MARKS} and run_alone"])
    if a.acceptance:
        gate.run("acceptance", [*(f"tests/{d}" for d in dirs), "-m", "acceptance"])
    text, bad = gate.table()
    (a.out / "summary.md").write_text(text + "\n")
    print(text)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
