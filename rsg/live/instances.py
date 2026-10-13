"""``rsg instances ...`` / ``python -m rsg.live.instances``: practice instances side by side.

    status [--json] [--no-query]       per instance: game dir, ports, profile (options.txt), render
                                       distance, max fps, java pid, RSS, heap flag, fps (frame socket,
                                       read only), plus system memory and the memory-guard verdict
    measure [--json] [--no-query]      status + each running game's PHYSICAL footprint (``footprint -p``:
                                       resident + compressed + swapped) against the per-profile estimate;
                                       appends a row to ``<live>/night/instances_measure.jsonl``
    guard [--instances N,...]          exit 0 when another instance may be started / driven now, 4 if
                                       not (the reason is printed and logged)
    estimate [--profile P] [--xmx M] [--render-distance R]
                                       the expected footprint of one instance (method below)
    set-profile --instance N --profile practice|practice_lean
                                       write the profile into that instance's options.txt; refused
                                       while its game runs (``rsg.core.client_options.apply_profile``)

Memory guard (docs/LIVE_RULES.md "Machine limits"): before a second instance is started or driven,
and between attempts of a parallel A/B, ``memory_pressure`` free must be >= 20 % and swap free
>= 1.5 GB; otherwise the caller refuses with one log line (``operator_log.md``).

Footprint estimate (MB; calibrated 2026-10-07 15:56 on instance 1: x86-64 Java 8 under Rosetta,
``-Xmx2G``, render distance 12, 854x480 pt window; ``footprint -p`` said 3755 MB):

    heap         = Xmx (G1 grows the heap to its cap under Minecraft's allocation rate; measured
                   ~2048 of 2605 MB "untagged" VM)
    jvm_native   = 560 (metaspace, code cache, GC structures, thread stacks: untagged minus heap)
    malloc       = 400 + 0.22 * C       C = (2r + 1)^2 chunk columns around the player
    graphics     = 110 + 0.40 * C       chunk vertex buffers + framebuffers (unified memory)
    rosetta      = 160                  (translation cache; 0 for a native arm64 JVM)
    other        = 85                   (page tables, owned unmapped, dyld data)

r = 12, Xmx 2048: 2048 + 560 + 537 + 360 + 160 + 85 = 3750 (measured 3755). ``practice_lean``
(r = 8, Xmx 1280): about 2775; r = 6: about 2700. The chunk terms are the uncertain part (one
calibration point); ``measure`` reports estimate and measurement side by side so the model can be
refitted once instance 2 runs.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsg.practice.instances import (
    PracticeInstance,
    detect_profile,
    heap_mb,
    java_heap_flags,
    known_instances,
    phys_footprint_mb,
    resolve_instance,
    rss_mb,
)

EXIT_OK, EXIT_USAGE, EXIT_GAME_RUNNING, EXIT_GUARD = 0, 2, 3, 4

GUARD_MIN_FREE_PCT = 20.0
GUARD_MIN_SWAP_FREE_GB = 1.5
# macOS grows swap on demand (new swapfiles on the data volume), so low current swap headroom is only a
# problem when the disk cannot take more swapfiles. The 2026-10-06 out-of-memory dialog happened with the
# disk 97% full (14 GB free). With at least this much disk free, the swap-headroom check is waived and the
# memory-free check (memory_pressure) decides. (DECISIONS 2026-10-07 16:45 [instances])
GUARD_SWAP_GROWTH_DISK_FREE_GB = 15.0

ESTIMATE_JVM_NATIVE_MB = 560.0
ESTIMATE_MALLOC_BASE_MB, ESTIMATE_MALLOC_PER_CHUNK_MB = 400.0, 0.22
ESTIMATE_GRAPHICS_BASE_MB, ESTIMATE_GRAPHICS_PER_CHUNK_MB = 110.0, 0.40
ESTIMATE_ROSETTA_MB = 160.0
ESTIMATE_OTHER_MB = 85.0

PROFILE_DEFAULTS: dict[str, dict[str, float]] = {
    "practice": {"xmx_mb": 2048.0, "render_distance": 12},  # launcher default -Xmx2G
    "practice_lean": {"xmx_mb": 1280.0, "render_distance": 8},  # rsg.practice.instances.LEAN_JVM_ARGS
}

Machine = Callable[[], dict[str, Any]]


# -- the memory guard ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GuardVerdict:
    ok: bool
    reason: str
    mem_free_pct: float | None
    swap_free_gb: float | None

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "reason": self.reason, "mem_free_pct": self.mem_free_pct, "swap_free_gb": self.swap_free_gb,
                "limits": {"mem_free_pct": GUARD_MIN_FREE_PCT, "swap_free_gb": GUARD_MIN_SWAP_FREE_GB}}


def memory_guard(mach: Mapping[str, Any]) -> GuardVerdict:
    """Whether another practice instance may be started / driven (pure; ``mach`` from
    :func:`rsg.live.probe.machine`). Unknown readings refuse (fail closed)."""
    import os

    free, swap = mach.get("mem_free_pct"), mach.get("swap_free_gb")
    # the user may relax the swap-growth rule for a night (2026-10-13: "i bet you can run two just try"):
    # RSG_GUARD_SWAP_GROWTH_DISK_GB is the disk free that lets swap grow (default GUARD_SWAP_GROWTH_DISK_FREE_GB)
    disk_need = float(os.environ.get("RSG_GUARD_SWAP_GROWTH_DISK_GB", GUARD_SWAP_GROWTH_DISK_FREE_GB))
    bad: list[str] = []
    if free is None:
        bad.append("memory_pressure unreadable")
    elif float(free) < GUARD_MIN_FREE_PCT:
        bad.append(f"memory free {float(free):.0f}% < {GUARD_MIN_FREE_PCT:.0f}%")
    if swap is None:
        bad.append("swap usage unreadable")
    elif float(swap) < GUARD_MIN_SWAP_FREE_GB:
        disk = mach.get("disk_free_gb")
        if disk is None or float(disk) < disk_need:
            bad.append(f"swap free {float(swap):.2f} GB < {GUARD_MIN_SWAP_FREE_GB} GB and disk free {disk} GB < {disk_need:g} GB (swap cannot grow)")
    if bad:
        return GuardVerdict(False, "memory guard: " + "; ".join(bad), free, swap)
    return GuardVerdict(True, f"memory guard ok (free {float(free):.0f}%, swap free {float(swap):.2f} GB)", free, swap)


def _machine() -> dict[str, Any]:
    from .probe import machine

    return machine()


def check_memory(*, who: str, operator_log: Path | None = None, mach: Machine = _machine) -> GuardVerdict:
    """Run the guard; a refusal is logged as one plain line (operator log when given, stderr always)."""
    v = memory_guard(mach())
    if not v.ok:
        line = f"{who}: refused to start or drive another Minecraft instance: {v.reason}"
        print(line, file=sys.stderr)
        if operator_log is not None:
            from .evidence import operator_log as oplog

            oplog(operator_log, "instances", f"{who} refused", v.reason)
    return v


def running_instances(instances: Sequence[PracticeInstance] | None = None, *, pid_of: Callable[[PracticeInstance], int | None] | None = None) -> list[PracticeInstance]:
    insts = list(instances) if instances is not None else known_instances()
    pid_of = pid_of or (lambda i: i.java_pid())
    return [i for i in insts if pid_of(i) is not None]


def guard_needed(target: PracticeInstance, running: Sequence[PracticeInstance]) -> bool:
    """The guard applies to a second instance: the target is not instance 1, or another one runs."""
    return target.n != 1 or any(r.n != target.n for r in running)


# -- the estimate ----------------------------------------------------------------------------------------------


def estimate_footprint_mb(*, xmx_mb: float, render_distance: int, rosetta: bool = True) -> dict[str, float]:
    """Expected physical footprint of one practice client (module docstring: method and calibration)."""
    c = (2 * int(render_distance) + 1) ** 2
    parts = {
        "heap": float(xmx_mb),
        "jvm_native": ESTIMATE_JVM_NATIVE_MB,
        "malloc": ESTIMATE_MALLOC_BASE_MB + ESTIMATE_MALLOC_PER_CHUNK_MB * c,
        "graphics": ESTIMATE_GRAPHICS_BASE_MB + ESTIMATE_GRAPHICS_PER_CHUNK_MB * c,
        "rosetta": ESTIMATE_ROSETTA_MB if rosetta else 0.0,
        "other": ESTIMATE_OTHER_MB,
    }
    parts = {k: round(v, 0) for k, v in parts.items()}
    parts["total"] = round(sum(parts.values()), 0)
    parts["chunk_columns"] = float(c)
    return parts


def profile_estimates() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, d in PROFILE_DEFAULTS.items():
        out[name] = estimate_footprint_mb(xmx_mb=d["xmx_mb"], render_distance=int(d["render_distance"]))
    out["practice_lean_rd6"] = estimate_footprint_mb(xmx_mb=1280.0, render_distance=6)
    return out


# -- status / measure ---------------------------------------------------------------------------------------------


def _fps(inst: PracticeInstance, timeout_s: float = 3.0) -> dict[str, Any]:
    """``frame.status`` over the instance's frame socket (authentication only; read only, no capture)."""
    try:
        from rsg.shell.mod_frames import ModFrameClient

        cl = ModFrameClient(inst.frame_endpoint(), client_name="rsg.live.instances/0.1", connect_timeout_s=timeout_s, io_timeout_s=timeout_s)
        try:
            hello = cl.connect()
            st = cl.status()
        finally:
            cl.close()
        res = (st.get("result") if isinstance(st, dict) and "result" in st else st) or {}
        return {"fps": res.get("fps"), "fb": hello.get("fb"), "render_cost_us": (res.get("render_cost_us") or {}).get("total_ema")}
    except Exception as exc:  # noqa: BLE001 - informational
        return {"fps": None, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}


def instance_row(inst: PracticeInstance, *, query: bool = True, footprint: bool = False, pid_of: Callable[[PracticeInstance], int | None] | None = None) -> dict[str, Any]:
    o = inst.options()
    row: dict[str, Any] = {
        "instance": inst.n,
        "game_dir": str(inst.game_dir),
        "exists": inst.exists(),
        "oracle_port": inst.oracle_port,
        "frame_port": inst.frame_port,
        "profile": detect_profile(inst.game_dir, o),
        "render_distance": int(o["renderDistance"]) if o.get("renderDistance", "").isdigit() else None,
        "max_fps": int(o["maxFps"]) if o.get("maxFps", "").isdigit() else None,
        "entity_distance": o.get("entityDistanceScaling"),
        "particles": o.get("particles"),
    }
    pid = (pid_of or (lambda i: i.java_pid()))(inst)
    row["java_pid"] = pid
    row["running"] = pid is not None
    if pid is not None:
        row["rss_mb"] = rss_mb(pid)
        flags = java_heap_flags(pid)
        row["heap"] = flags.get("xmx")
        row["heap_min"] = flags.get("xms")
        if footprint:
            row["footprint_mb"] = phys_footprint_mb(pid)
        if query:
            row.update(_fps(inst))
    return row


def status(*, query: bool = True, footprint: bool = False, instances: Sequence[PracticeInstance] | None = None, mach: Machine = _machine) -> dict[str, Any]:
    m = mach()
    insts = list(instances) if instances is not None else known_instances()
    rows = [instance_row(i, query=query, footprint=footprint) for i in insts]
    return {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "instances": rows, "machine": m, "guard": memory_guard(m).as_dict()}


def measure(*, query: bool = True, out_dir: Path | None = None, mach: Machine = _machine, instances: Sequence[PracticeInstance] | None = None) -> dict[str, Any]:
    st = status(query=query, footprint=True, instances=instances, mach=mach)
    for row in st["instances"]:
        if not row.get("running"):
            continue
        xmx = heap_mb(row.get("heap")) or PROFILE_DEFAULTS.get(row.get("profile") or "practice", PROFILE_DEFAULTS["practice"])["xmx_mb"]
        rd = row.get("render_distance") or 12
        est = estimate_footprint_mb(xmx_mb=xmx, render_distance=int(rd))
        row["estimate_mb"] = est["total"]
        fp = row.get("footprint_mb")
        row["estimate_error_mb"] = None if fp is None else round(fp - est["total"], 0)
    st["estimates"] = profile_estimates()
    running = [r for r in st["instances"] if r.get("running")]
    st["games_footprint_mb"] = round(sum(r.get("footprint_mb") or 0.0 for r in running), 0)
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        with open(out_dir / "instances_measure.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(st, default=str) + "\n")
        st["written"] = str(out_dir / "instances_measure.jsonl")
    return st


# -- set-profile ---------------------------------------------------------------------------------------------------


def set_profile(inst: PracticeInstance, profile: str, *, dry_run: bool = False, processes: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Write ``profile`` into the instance's options.txt (refused while its game runs)."""
    from rsg.core.client_options import GameRunning, apply_profile
    from rsg.core.config import ClientSettingsProfile

    prof = ClientSettingsProfile.preset(profile)
    try:
        res = apply_profile(inst.game_dir, prof, dry_run=dry_run, processes=processes)
    except GameRunning as exc:
        return {"ok": False, "refused": str(exc), "exit": EXIT_GAME_RUNNING}
    return {"ok": True, "instance": inst.n, "profile": profile, "calibration_key": prof.calibration_key(), **res.as_dict(), "exit": EXIT_OK}


# -- CLI ----------------------------------------------------------------------------------------------------------


def _live_night() -> Path:
    from .paths import live_paths

    return live_paths().night


def _print(obj: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, indent=1, default=str))
        return
    if "instances" in obj:
        m = obj.get("machine") or {}
        print(f"machine: memory free {m.get('mem_free_pct')}%, swap free {m.get('swap_free_gb')} GB, disk free {m.get('disk_free_gb')} GB; {obj['guard']['reason']}")
        for r in obj["instances"]:
            state = f"pid {r['java_pid']} rss {r.get('rss_mb')} MB heap {r.get('heap')}" if r.get("running") else "not running"
            extra = f" footprint {r.get('footprint_mb')} MB (estimate {r.get('estimate_mb')})" if "footprint_mb" in r else ""
            fps = f" fps {r.get('fps')}" if "fps" in r else ""
            print(f"i{r['instance']}: {r['game_dir']} oracle {r['oracle_port']} frames {r['frame_port']} profile {r['profile']} rd {r['render_distance']} maxFps {r['max_fps']} | {state}{fps}{extra}")
        if "estimates" in obj:
            print("estimates (MB): " + ", ".join(f"{k} {v['total']:.0f}" for k, v in obj["estimates"].items()))
        if obj.get("written"):
            print(f"appended to {obj['written']}")
        return
    print(json.dumps(obj, indent=1, default=str))


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rsg instances", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("status", "measure"):
        p = sub.add_parser(name)
        p.add_argument("--json", action="store_true")
        p.add_argument("--no-query", action="store_true", help="do not open the frame sockets (no fps)")
    g = sub.add_parser("guard")
    g.add_argument("--operator-log", default=None)
    e = sub.add_parser("estimate")
    e.add_argument("--profile", default=None, choices=sorted(PROFILE_DEFAULTS))
    e.add_argument("--xmx", type=float, default=None, help="heap cap in MB")
    e.add_argument("--render-distance", type=int, default=None)
    sp = sub.add_parser("set-profile")
    sp.add_argument("--instance", type=int, default=None)
    sp.add_argument("--game-dir", default=None)
    sp.add_argument("--profile", required=True, choices=["practice", "practice_lean"])
    sp.add_argument("--dry-run", action="store_true")
    return ap


def main(argv: Sequence[str] | None = None, *, mach: Machine = _machine) -> int:
    a = parser().parse_args(list(argv) if argv is not None else None)
    if a.cmd == "status":
        _print(status(query=not a.no_query, mach=mach), a.json)
        return EXIT_OK
    if a.cmd == "measure":
        _print(measure(query=not a.no_query, out_dir=_live_night(), mach=mach), a.json)
        return EXIT_OK
    if a.cmd == "guard":
        v = check_memory(who="rsg instances guard", operator_log=Path(a.operator_log) if a.operator_log else None, mach=mach)
        print(json.dumps(v.as_dict()))
        return EXIT_OK if v.ok else EXIT_GUARD
    if a.cmd == "estimate":
        if a.profile:
            d = PROFILE_DEFAULTS[a.profile]
            xmx, rd = a.xmx or d["xmx_mb"], a.render_distance or int(d["render_distance"])
        else:
            xmx, rd = a.xmx or 2048.0, a.render_distance or 12
        print(json.dumps({"xmx_mb": xmx, "render_distance": rd, **estimate_footprint_mb(xmx_mb=xmx, render_distance=rd)}))
        return EXIT_OK
    # set-profile
    inst = resolve_instance(a.instance, a.game_dir)
    res = set_profile(inst, a.profile, dry_run=a.dry_run)
    print(json.dumps({k: v for k, v in res.items() if k != "exit"}, indent=1))
    return int(res["exit"])


__all__ = [
    "GUARD_MIN_FREE_PCT",
    "GUARD_MIN_SWAP_FREE_GB",
    "GuardVerdict",
    "check_memory",
    "estimate_footprint_mb",
    "guard_needed",
    "instance_row",
    "main",
    "measure",
    "memory_guard",
    "profile_estimates",
    "running_instances",
    "set_profile",
    "status",
]

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
