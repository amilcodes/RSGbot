"""The evaluator as a separate OS process (``python -m rsg.eval during|postrun``).

The agent process of a ruleset run may not import ``rsg.eval`` (the import guard refuses
it), so the command lines are built here; they mirror ``rsg.eval.process.evaluator_command``
and ``postrun_command`` (a test compares them). Runner order (docs/modules/eval.md, "Process
model"):

1. spawn ``during`` before the agent's first tick (EVALUATOR role, its own ruleset, its own
   guards: the agent's run directory is unreadable to it);
2. at ``run_ended`` create the stop file and wait for ``during`` to exit;
3. run ``postrun`` (EVAL_POSTRUN) with the run id, the run directory, the config hash and the
   RULESET.md declaration; its exit code is the verification verdict (0 verified, 1 rejected,
   2 unverifiable, 3 sink tampered, 4 evaluator error).

The stop file lives beside the run directory (``<runs_dir>/<run_id>.evaluator.stop``), not
inside it, because the during-run evaluator may not read the agent's run directory. The
child's stderr goes to ``<runs_dir>/<run_id>.evaluator.stderr`` (a file, never a pipe: a
child that runs for the whole attempt would otherwise block once the pipe buffer filled);
:meth:`EvaluatorProcess.stop` reads its tail.

A ruleset run needs this child: the runner refuses the start when it cannot be spawned or
exits at once (:meth:`EvaluatorProcess.exited`), and maps an early ``NotConfigured`` exit to
NOT_CONFIGURED (:meth:`EvaluatorProcess.early_exit_error`).
"""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from rsg.core.availability import untested
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.ruleset import ResetRegime, TimingTier

__all__ = [
    "EvaluatorProcess",
    "POSTRUN_VERDICTS",
    "during_command",
    "postrun_command",
    "run_postrun",
]

POSTRUN_VERDICTS: dict[int, str] = {0: "verified", 1: "rejected", 2: "unverifiable", 3: "sink_tampered", 4: "evaluator_error"}


def during_command(run_id: str, tier: TimingTier, stop_file: Path | str, *, agent_run_log_dir: Path | str, poll_s: float = 0.5, regime: ResetRegime = ResetRegime.NO_RESET, python: str = sys.executable) -> list[str]:
    """``python -m rsg.eval during ...`` (mirrors ``rsg.eval.process.evaluator_command``)."""
    if not str(agent_run_log_dir):
        raise ValueError("the during-run evaluator needs the agent's run-log directory to guard")
    return [
        python, "-m", "rsg.eval", "during",
        "--run-id", run_id, "--tier", tier.value, "--regime", regime.value,
        "--stop-file", str(stop_file), "--poll-s", str(poll_s),
        "--agent-run-log-dir", str(agent_run_log_dir),
    ]


def postrun_command(
    run_id: str,
    run_dir: Path | str,
    world_dir: Path | str | None,
    *,
    source_root: Path | str | None = None,
    previous_seeds_file: Path | str | None = None,
    config_hash: str | None = None,
    declaration: Path | str | None = None,
    python: str = sys.executable,
) -> list[str]:
    """``python -m rsg.eval postrun ...`` (mirrors ``rsg.eval.process.postrun_command``; the
    world directory is optional here because the agent cannot resolve it)."""
    cmd = [python, "-m", "rsg.eval", "postrun", "--run-id", run_id, "--run-dir", str(run_dir)]
    if world_dir is not None:
        cmd += ["--world-dir", str(world_dir)]
    if source_root is not None:
        cmd += ["--source-root", str(source_root)]
    if previous_seeds_file is not None:
        cmd += ["--previous-seeds", str(previous_seeds_file)]
    if config_hash is not None:
        cmd += ["--config-hash", config_hash]
    if declaration is not None:
        cmd += ["--declaration", str(declaration)]
    return cmd


Popen = Callable[..., Any]


@dataclass
class EvaluatorProcess:
    """The during-run evaluator child; never shares memory with the agent."""

    run_id: str
    tier: TimingTier
    run_dir: Path
    stop_file: Path
    regime: ResetRegime = ResetRegime.NO_RESET
    poll_s: float = 0.5
    popen: Popen = subprocess.Popen
    process: Any = None
    exit_code: int | None = None
    error: str | None = None
    stderr_file: Path | None = None
    _stderr_handle: Any = None

    @classmethod
    def for_run(cls, run_id: str, tier: TimingTier, run_dir: Path, *, regime: ResetRegime = ResetRegime.NO_RESET, popen: Popen = subprocess.Popen) -> "EvaluatorProcess":
        return cls(
            run_id=run_id,
            tier=tier,
            run_dir=run_dir,
            stop_file=run_dir.parent / f"{run_id}.evaluator.stop",
            stderr_file=run_dir.parent / f"{run_id}.evaluator.stderr",
            regime=regime,
            popen=popen,
        )

    @property
    def command(self) -> list[str]:
        return during_command(self.run_id, self.tier, self.stop_file, agent_run_log_dir=self.run_dir, poll_s=self.poll_s, regime=self.regime)

    def start(self) -> bool:
        """Spawn the child; False (with ``error``) when it cannot be started."""
        try:
            if self.stop_file.exists():
                self.stop_file.unlink()
            stderr: Any = subprocess.DEVNULL
            if self.stderr_file is not None:
                self.stderr_file.parent.mkdir(parents=True, exist_ok=True)
                self._stderr_handle = stderr = open(self.stderr_file, "w", encoding="utf-8")  # noqa: SIM115 - closed in stop()
            self.process = self.popen(self.command, stdout=subprocess.DEVNULL, stderr=stderr, text=True)
        except (OSError, ValueError) as exc:
            self._close_stderr()
            self.error = repr(exc)
            return False
        return True

    def exited(self) -> int | None:
        """The child's exit code if it has already ended (``None`` while it runs)."""
        if self.process is None:
            return None
        poll = getattr(self.process, "poll", None)
        if not callable(poll):
            return None
        code = poll()
        if code is not None:
            self.exit_code = code
        return code

    def stderr_tail(self, limit: int = 500) -> str:
        """The last ``limit`` characters the child wrote to stderr."""
        if self.stderr_file is None or not self.stderr_file.is_file():
            return ""
        try:
            return self.stderr_file.read_text(encoding="utf-8", errors="replace").strip()[-limit:]
        except OSError:
            return ""

    def early_exit_error(self) -> Exception | None:
        """``None`` while the child runs; otherwise the refusal for a ruleset run: ``NotConfigured``
        when the child reported a missing dependency, else ``RulesetViolation``."""
        code = self.exited()
        if code is None:
            return None
        tail = self.stderr_tail()
        if "NotConfigured" in tail:
            return NotConfigured("eval.during", f"the during-run evaluator is not configured (exit {code}): {tail}", doc="docs/ENABLING.md#evaluator-mods")
        return RulesetViolation(f"the during-run evaluator exited at once (exit {code}): {tail or 'no stderr'}; a ruleset run needs it")

    def _close_stderr(self) -> None:
        h = self._stderr_handle
        self._stderr_handle = None
        if h is not None:
            try:
                h.close()
            except OSError:
                pass

    def stop(self, timeout_s: float = 30.0) -> int | None:
        """Create the stop file and wait for the child (killed after ``timeout_s``)."""
        if self.process is None:
            return None
        try:
            self.stop_file.parent.mkdir(parents=True, exist_ok=True)
            self.stop_file.write_text(f"{self.run_id}\n", encoding="utf-8")
        except OSError as exc:
            self.error = repr(exc)
        try:
            self.exit_code = self.process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.exit_code = self.process.wait(timeout=5.0)
            self.error = f"evaluator did not stop within {timeout_s:g} s; killed"
        self._close_stderr()
        if self.exit_code not in (0, None):
            tail = self.stderr_tail()
            if tail:
                self.error = (self.error + "; " if self.error else "") + tail
        return self.exit_code

    def status_note(self) -> str:
        """One line for the attempt notes: empty when the child ran and stopped cleanly."""
        if self.process is None:
            return f"evaluator not started: {self.error or 'unknown error'}"
        if self.error or self.exit_code not in (0, None):
            return f"evaluator exit {self.exit_code}: {self.error or 'no detail'}"
        return ""


@untested("the evaluator verdict needs the evaluation mods (SpeedRunIGT, State Output), OBS and world files of a real game")
def run_postrun(command: Sequence[str], *, timeout_s: float = 600.0, run: Callable[..., Any] = subprocess.run) -> tuple[int | None, str]:
    """Run the post-run evaluator; returns (exit code, verdict name)."""
    t0 = time.monotonic()
    try:
        r = run(list(command), capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"evaluator_not_run: {exc!r} after {time.monotonic() - t0:.1f} s"
    return r.returncode, POSTRUN_VERDICTS.get(r.returncode, f"exit_{r.returncode}")
