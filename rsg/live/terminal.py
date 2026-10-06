"""Run a segment attempt inside Terminal.app, which holds Screen Recording / Accessibility /
Input Monitoring on this machine (the calling process may not).

:func:`run_in_terminal` writes ``<jobs>/<id>/job_<id>.command`` (zsh), opens it with
``open -g -a Terminal`` (no focus steal), waits for the ``rc`` marker and returns the captured
stdout / stderr. The job closes its own Terminal window after writing ``rc``. On timeout the
job's Python is sent SIGTERM (the segment process turns that into: release every key, stop the
body) and then SIGKILL. Only our own job processes are ever signalled.

CLI (the package home of the lost ``ops/term_run.py``; for anything that needs Terminal's TCC grants:
window titles and captures, the launcher, OS-input probes)::

    python -m rsg.live.terminal [--timeout S] [--jobs DIR] [--echo] -- -m rsg.live.window info
    python -m rsg.live.terminal -- /path/to/tool --flag

A first argument ``-m`` runs this interpreter (the repo venv). Prints the job's stdout (stderr to
stderr) and exits with its rc; 124 on timeout. Jobs default to ``<paths.live_dir>/jobs`` (never /tmp).
The job environment carries the ``RSG*`` variables of :func:`rsg.live.profile.live_env`.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping

IN_TERMINAL_ENV = "RSG_LIVE_IN_TERMINAL"


def in_terminal() -> bool:
    return os.environ.get(IN_TERMINAL_ENV) == "1"


def _script(job: Path, jid: str, argv: list[str], env: Mapping[str, str], cwd: Path) -> str:
    q = lambda p: shlex.quote(str(p))  # noqa: E731
    exports = "\n".join(f"export {k}={shlex.quote(v)}" for k, v in env.items())
    cmd = " ".join(shlex.quote(a) for a in argv)
    return f"""#!/bin/zsh
export {IN_TERMINAL_ENV}=1
export PYTHONUNBUFFERED=1
{exports}
cd {q(cwd)}
echo $$ > {q(job / 'pid')}
{cmd} > {q(job / 'stdout')} 2> {q(job / 'stderr')}
rc=$?
echo $rc > {q(job / 'rc.tmp')} && mv {q(job / 'rc.tmp')} {q(job / 'rc')}
(sleep 0.3; osascript -e 'tell application "Terminal" to close (every window whose name contains "job_{jid}")') >/dev/null 2>&1 &!
exit 0
"""


def run_in_terminal(argv: list[str], *, jobs_dir: Path, timeout_s: float, env: Mapping[str, str] | None = None, cwd: Path | None = None, echo: bool = False) -> dict[str, Any]:
    jid = time.strftime("%Y%m%d%H%M%S") + f"{int((time.time() % 1) * 1000):03d}"
    job = jobs_dir / jid
    job.mkdir(parents=True, exist_ok=True)
    path = job / f"job_{jid}.command"
    path.write_text(_script(job, jid, argv, dict(env or {}), cwd or Path.cwd()))
    path.chmod(0o755)
    t0 = time.time()
    subprocess.run(["open", "-g", "-a", "Terminal", str(path)], check=True)
    rc_path = job / "rc"
    timed_out = False
    seen = 0
    from rsg.shell.operator_pause import OperatorPause

    flag = OperatorPause()
    paused_s = 0.0  # operator-paused time does not count against the job timeout (the attempt excludes it too)
    while not rc_path.exists():
        if echo:
            seen = _tail(job / "stderr", seen)
        if flag.is_paused():
            paused_s += 0.2
        if time.time() - t0 - paused_s > timeout_s:
            timed_out = True
            _terminate(job)
            break
        time.sleep(0.2)
    if echo:
        _tail(job / "stderr", seen)
    rc: int | None = None
    if rc_path.exists():
        try:
            rc = int(rc_path.read_text().strip())
        except ValueError:
            rc = None
    read = lambda n: (job / n).read_text(errors="replace") if (job / n).exists() else ""  # noqa: E731
    return {"rc": rc, "stdout": read("stdout"), "stderr": read("stderr"), "job": str(job), "timed_out": timed_out, "secs": round(time.time() - t0, 1)}


def _tail(p: Path, seen: int) -> int:
    try:
        data = p.read_bytes()
    except OSError:
        return seen
    if len(data) > seen:
        sys.stderr.write(data[seen:].decode(errors="replace"))
        sys.stderr.flush()
    return len(data)


def _terminate(job: Path) -> None:
    """SIGTERM, then SIGKILL, the job's own processes (children of the recorded zsh)."""
    try:
        zpid = int((job / "pid").read_text().strip())
    except (OSError, ValueError):
        return
    kids = subprocess.run(["pgrep", "-P", str(zpid)], capture_output=True, text=True).stdout.split()
    for sig, wait in ((signal.SIGTERM, 8.0), (signal.SIGKILL, 1.0)):
        for k in kids:
            try:
                os.kill(int(k), sig)
            except (ProcessLookupError, ValueError):
                pass
        t = time.time()
        while time.time() - t < wait and any(_alive(int(k)) for k in kids):
            time.sleep(0.2)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def job_env() -> dict[str, str]:
    """The ``RSG*`` variables a Terminal job needs (live profile + jar path); nothing else is exported.
    Secret-looking names (token, key, secret, password) are left out: the job script is a file on disk,
    and the oracle client reads its token from the mod's config."""
    from .profile import live_env

    secret = ("TOKEN", "KEY", "SECRET", "PASSWORD")
    return {k: v for k, v in live_env().items() if k.startswith("RSG") and not any(m in k.upper() for m in secret)}


def needs_relay(need: tuple[str, ...], perms: Mapping[str, bool | None] | None = None) -> bool:
    """True when this process lacks one of the ``need``ed TCC grants and is not already a Terminal job."""
    if in_terminal():
        return False
    if perms is None:
        from .macos import permissions

        perms = permissions()
    return not all(perms.get(n) for n in need)


def relay(module: str, argv: list[str], *, timeout_s: float = 120.0, runner: Any = None, jobs_dir: Path | None = None) -> int:
    """Re-run ``python -m module argv`` inside Terminal (which holds the TCC grants); print its output."""
    if jobs_dir is None:
        from .paths import live_paths

        jobs_dir = live_paths().jobs
    r = (runner or run_in_terminal)([sys.executable, "-m", module, *argv], jobs_dir=jobs_dir, timeout_s=timeout_s, env=job_env(), cwd=Path.cwd(), echo=False)
    sys.stdout.write(r.get("stdout") or "")
    if r.get("stderr"):
        sys.stderr.write(r["stderr"][-4000:])
    if r.get("timed_out"):
        sys.stderr.write(f"[rsg.live.terminal] {module} timed out after {timeout_s}s (job {r.get('job')})\n")
        return 124
    return r["rc"] if r.get("rc") is not None else 125


def main(argv: list[str] | None = None, *, runner: Any = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m rsg.live.terminal", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--jobs", type=Path, default=None, help="job folders (default <paths.live_dir>/jobs)")
    ap.add_argument("--echo", action="store_true", help="stream the job's stderr while it runs")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="after --: '-m module ...' (this interpreter) or a program and its args")
    a = ap.parse_args(argv)
    cmd = list(a.command)
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    if not cmd:
        ap.print_usage(sys.stderr)
        return 2
    if cmd[0] == "-m" or cmd[0].endswith(".py"):
        cmd = [sys.executable, *cmd]
    if a.jobs is not None:
        jobs = a.jobs
    else:
        from .paths import live_paths

        jobs = live_paths().jobs
    r = (runner or run_in_terminal)(cmd, jobs_dir=jobs, timeout_s=a.timeout, env=job_env(), cwd=Path.cwd(), echo=a.echo)
    sys.stdout.write(r.get("stdout") or "")
    if r.get("stderr") and not a.echo:
        sys.stderr.write(r["stderr"])
    if r.get("timed_out"):
        sys.stderr.write(f"[rsg.live.terminal] timed out after {a.timeout}s (job {r.get('job')})\n")
        return 124
    return r["rc"] if r.get("rc") is not None else 125


__all__ = ["IN_TERMINAL_ENV", "in_terminal", "job_env", "main", "needs_relay", "relay", "run_in_terminal"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
