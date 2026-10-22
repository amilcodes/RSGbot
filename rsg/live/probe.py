"""``python -m rsg.live.probe``: is the Mac / game ready for a live attempt? (pause probes, machine
limits, a readiness wait). Replaces the lost ``ops/pause_probe.py``, ``night/stopcheck.py`` and
``wait_ready.py``.

    state                         operator pause flag + session heartbeat, screen lock, the oracle's
                                  tick / world state (read only), machine limits
    machine                       free memory %, swap free GB, disk free GB and the docs/LIVE_RULES.md
                                  verdicts: torch_ok (>= 25 % free and >= 2 GB swap free), video_ok (>= 5 GB disk)
    wait-ready [--timeout S] [--interval S] [--need oracle,unpaused,unlocked,memory]
                                  poll until every needed condition holds (exit 0) or time out (exit 5)
    freeze-check [--cycles N]     tick.freeze / tick.status / tick.unfreeze round trips with latencies
                                  (TRAINING tick channel; refused while the operator pause is on; always
                                  ends unfrozen). The F3+Esc menu-pause probe of the bring-up is obsolete:
                                  background attempts pause by tick freeze.

Output: one JSON object. Exit 0 ok / ready, 2 refused, 5 not ready / unavailable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

EXIT_OK, EXIT_REFUSED, EXIT_NOT_READY = 0, 2, 5
MIN_FREE_PCT = 25.0
MIN_SWAP_FREE_GB = 2.0
MIN_DISK_FREE_GB = 5.0
NEEDS = ("oracle", "unpaused", "unlocked", "memory")


def parse_memory_pressure(text: str) -> float | None:
    """``System-wide memory free percentage: 41%`` -> 41.0 (the last line of ``memory_pressure``)."""
    m = re.search(r"free percentage:\s*(\d+(?:\.\d+)?)%", text)
    if m is None:
        lines = [l for l in text.strip().splitlines() if l.strip()]
        m = re.search(r"(\d+(?:\.\d+)?)%", lines[-1]) if lines else None
    return float(m.group(1)) if m else None


def parse_swapusage(text: str) -> float | None:
    """``vm.swapusage: total = 4096.00M  used = 1024.00M  free = 3072.00M`` -> free GB."""
    m = re.search(r"free\s*=\s*([\d.]+)([MG])", text)
    if m is None:
        return None
    v = float(m.group(1))
    return round(v if m.group(2) == "G" else v / 1024.0, 2)


def machine_verdict(free_pct: float | None, swap_free_gb: float | None, disk_free_gb: float | None) -> dict[str, Any]:
    torch_ok = free_pct is not None and swap_free_gb is not None and free_pct >= MIN_FREE_PCT and swap_free_gb >= MIN_SWAP_FREE_GB
    video_ok = disk_free_gb is not None and disk_free_gb >= MIN_DISK_FREE_GB
    return {"mem_free_pct": free_pct, "swap_free_gb": swap_free_gb, "disk_free_gb": disk_free_gb, "torch_ok": torch_ok, "video_ok": video_ok}


def machine(run: Callable[..., Any] = subprocess.run, disk_path: Path | None = None) -> dict[str, Any]:
    def out(cmd: list[str]) -> str:
        try:
            return run(cmd, capture_output=True, text=True, timeout=15).stdout or ""
        except Exception:  # noqa: BLE001
            return ""

    disk = None
    try:
        disk = round(shutil.disk_usage(str(disk_path or Path.home())).free / 1e9, 1)
    except OSError:
        pass
    if sys.platform != "darwin":
        free_pct, swap_free = meminfo()
        return machine_verdict(free_pct, swap_free, disk)
    return machine_verdict(parse_memory_pressure(out(["memory_pressure"])), parse_swapusage(out(["sysctl", "vm.swapusage"])), disk)


def meminfo(text: str | None = None) -> tuple[float | None, float | None]:
    """Linux ``/proc/meminfo`` -> (available memory %, swap free GB): the same readings the Mac takes from
    ``memory_pressure`` and ``vm.swapusage``. A machine with no swap and plenty of memory reads swap free as its free
    memory (the guard asks whether memory can grow)."""
    try:
        text = text if text is not None else Path("/proc/meminfo").read_text()
    except OSError:
        return None, None
    kb = {}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        parts = v.split()
        if parts and parts[0].isdigit():
            kb[k.strip()] = int(parts[0])
    total, avail = kb.get("MemTotal"), kb.get("MemAvailable")
    if not total or avail is None:
        return None, None
    swap_free = kb.get("SwapFree", 0) / 1e6 if kb.get("SwapTotal") else avail / 1e6
    return round(100.0 * avail / total, 1), round(swap_free, 2)


def readiness(state: Mapping[str, Any], need: tuple[str, ...]) -> list[str]:
    """What is not ready among ``need`` given a ``state`` record (pure)."""
    missing = []
    if "oracle" in need and not (state.get("oracle") or {}).get("ok"):
        missing.append("oracle unreachable")
    if "unpaused" in need and (state.get("operator") or {}).get("paused"):
        missing.append("operator pause on")
    if "unlocked" in need and state.get("screen_locked") is not False:
        missing.append("screen locked or unknown")
    if "memory" in need and not (state.get("machine") or {}).get("torch_ok"):
        missing.append("memory below the limits")
    return missing


def _operator() -> dict[str, Any]:
    try:
        from rsg.shell.operator_pause import OperatorPause, SessionHeartbeat

        st = OperatorPause().read().as_dict()
        hb = SessionHeartbeat().read()
        return {**st, "heartbeat": hb}
    except Exception as exc:  # noqa: BLE001
        return {"paused": True, "reason": f"unreadable: {type(exc).__name__}: {exc}"}


def _oracle(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Read-only stopcheck through the oracle CLI's client (never unfreezes here)."""
    from rsg.practice import oracle_cli as oc

    args = oc.parser().parse_args(["stopcheck"])
    try:
        out = asyncio.run(oc.run(args, oc.make_client(args, env), lambda: True))
        out["ok"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _locked() -> bool | None:
    from .macos import screen_locked

    return screen_locked()


def snapshot(*, oracle: Callable[[], dict[str, Any]] = _oracle, operator: Callable[[], dict[str, Any]] = _operator,
             locked: Callable[[], bool | None] = _locked, mach: Callable[[], dict[str, Any]] = machine) -> dict[str, Any]:
    return {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "operator": operator(), "screen_locked": locked(), "oracle": oracle(), "machine": mach()}


async def freeze_cycles(client: Any, cycles: int, paused: Callable[[], bool]) -> dict[str, Any]:
    """``cycles`` freeze / status / unfreeze round trips; ends unfrozen; stops when the operator pauses."""
    rows: list[dict[str, Any]] = []
    await client.connect()
    try:
        for i in range(cycles):
            if paused():
                rows.append({"cycle": i, "stopped": "operator pause"})
                break
            t0 = time.perf_counter()
            await client.call("tick.freeze")
            t1 = time.perf_counter()
            st = await client.call("tick.status")
            t2 = time.perf_counter()
            await client.call("tick.unfreeze")
            t3 = time.perf_counter()
            rows.append({"cycle": i, "freeze_ms": round((t1 - t0) * 1000, 1), "status_ms": round((t2 - t1) * 1000, 1), "unfreeze_ms": round((t3 - t2) * 1000, 1), "frozen_seen": bool(isinstance(st, dict) and st.get("frozen"))})
    finally:
        try:
            st = await client.call("tick.status")
            if isinstance(st, dict) and st.get("frozen"):
                await client.call("tick.unfreeze")
        finally:
            await client.close()
    ok = all(r.get("frozen_seen") for r in rows if "stopped" not in r)
    return {"cycles": rows, "all_frozen_when_asked": ok}


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.probe", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("machine")
    w = sub.add_parser("wait-ready")
    w.add_argument("--timeout", type=float, default=1800.0)
    w.add_argument("--interval", type=float, default=30.0)
    w.add_argument("--need", default=",".join(NEEDS), help=f"comma list of {', '.join(NEEDS)}")
    f = sub.add_parser("freeze-check")
    f.add_argument("--cycles", type=int, default=5)
    return ap


def main(argv: list[str] | None = None, *, snap: Callable[[], dict[str, Any]] | None = None, sleep: Callable[[float], Any] = time.sleep,
         client_factory: Callable[[], Any] | None = None, paused: Callable[[], bool] | None = None) -> int:
    a = parser().parse_args(argv)
    snap = snap or snapshot
    if a.cmd == "machine":
        print(json.dumps(machine(), indent=1))
        return EXIT_OK
    if a.cmd == "state":
        print(json.dumps(snap(), indent=1, default=str))
        return EXIT_OK
    if a.cmd == "wait-ready":
        need = tuple(n.strip() for n in a.need.split(",") if n.strip())
        bad = [n for n in need if n not in NEEDS]
        if bad:
            print(json.dumps({"ok": False, "refused": f"unknown needs {bad}"}))
            return EXIT_REFUSED
        t0 = time.monotonic()
        while True:
            st = snap()
            missing = readiness(st, need)
            if not missing or time.monotonic() - t0 >= a.timeout:
                print(json.dumps({"ready": not missing, "missing": missing, "waited_s": round(time.monotonic() - t0, 1), "state": st}, indent=1, default=str))
                return EXIT_OK if not missing else EXIT_NOT_READY
            sleep(a.interval)
    # freeze-check
    from rsg.practice import oracle_cli as oc

    is_paused = paused or oc.operator_paused
    if is_paused():
        print(json.dumps({"ok": False, "refused": "the operator pause is on"}))
        return EXIT_REFUSED
    try:
        client = client_factory() if client_factory else oc.make_client(oc.parser().parse_args(["tick"]), None)
        out = asyncio.run(freeze_cycles(client, a.cycles, is_paused))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return EXIT_NOT_READY
    print(json.dumps({"ok": True, **out}, indent=1))
    return EXIT_OK


__all__ = ["machine", "machine_verdict", "main", "parse_memory_pressure", "parse_swapusage", "readiness", "snapshot"]

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
