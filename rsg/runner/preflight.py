"""Ruleset preflight: practice-mod refusal, the ruleset sentinel, process guards, pause self-test.

Order for a ``RULESET_*`` run (docs/PRACTICE_MOD.md, docs/modules/practice_client.md requests
2 and 3, ARCHITECTURE.md section 4):

1. :func:`require_game_dir` - ``paths.minecraft_dir`` must be set: it becomes the agent's
   forbidden filesystem root (``NotConfigured("guards.game_dir")`` otherwise).
2. :func:`practice_preflight` - a **child process** runs ``python -m rsg.practice.detect
   --game-dir DIR --json`` (plus ``--title`` for any client window title already known). The
   agent process never imports ``rsg.practice`` (a privileged client) and never lists the
   game directory itself. Exit 0 clean, 3 the mod or its markers were found, 2 a bad game
   directory; anything but 0 refuses the run (``RulesetViolation``).
3. :class:`RulesetSentinel` - a child process creates ``<gamedir>/rsg-ruleset-run.lock``
   (``python -m rsg.practice sentinel create``); with the lock present the mod refuses to
   start. Removal after the run is again a child process (the agent's filesystem guard
   forbids the game directory).
4. :func:`install_guards` - ``install_ruleset`` then ``install_process_guards`` with the game
   directory (and ``extra_forbidden_dirs`` and the evaluator sink) as forbidden roots and the
   client jar allow-listed.
5. During the run, :class:`PracticeAnnouncementWatch` screens every captured F3 column for
   the mod's ``RSG PRACTICE`` tag line and stops the run the moment one is seen.
6. After the run, :func:`certify_world` (child process, ``--world``) refuses a world that
   carries ``data/rsg_practice.json``; the post-run evaluator checks the same marker.

What core still has to add (recorded in docs/modules/runner.md, "Core change requests"):
``rsg.practice`` on ``AGENT_FORBIDDEN_MODULES`` / ``EVALUATOR_FORBIDDEN_MODULES``, a window
title default that excludes ``RSG PRACTICE``, a ``practice`` Settings section with its
ENABLEMENT row, and optionally a vendored ``practice_preflight`` in ``rsg.core.guards``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.events import EventBus, RulesetViolationAttempt
from rsg.core.guards import install_process_guards
from rsg.core.observation import Observation
from rsg.core.ruleset import Ruleset, active_ruleset, install_ruleset

__all__ = [
    "PRACTICE_ANNOUNCE_TAG",
    "PracticeAnnouncementWatch",
    "PracticeScanResult",
    "RulesetSentinel",
    "certify_world",
    "forbidden_roots",
    "install_guards",
    "practice_preflight",
    "require_game_dir",
]

EXIT_CLEAN = 0
EXIT_USAGE = 2
EXIT_PRACTICE_FOUND = 3
DETECT_MODULE = "rsg.practice.detect"
PRACTICE_MODULE = "rsg.practice"


def _announce_tag() -> str:
    from rsg.shell.window import PRACTICE_TITLE_MARKER

    return PRACTICE_TITLE_MARKER


PRACTICE_ANNOUNCE_TAG = _announce_tag()
"""The mod's announcement (window-title suffix and F3 tag line); same value as
``rsg.practice.protocol.ANNOUNCE_TAG``, read from the agent-side shell module."""

Runner = Callable[..., subprocess.CompletedProcess[str]]


def require_game_dir(settings: Settings) -> Path:
    """The configured game directory (the agent's forbidden root) or ``NotConfigured``."""
    return Path(settings.require("paths.minecraft_dir", component="guards.game_dir", what="set paths.minecraft_dir to the 1.16.1 instance's game directory"))


@dataclass(frozen=True)
class PracticeScanResult:
    """What the child scan reported."""

    clean: bool
    exit_code: int
    report: Mapping[str, Any] = field(default_factory=dict)
    stderr: str = ""

    @property
    def blocking(self) -> list[str]:
        out: list[str] = []
        for scan in self.report.get("scans", ()):
            for f in scan.get("findings", ()):
                if f.get("severity") == "blocking":
                    out.append(f"{f.get('kind')}: {f.get('path') or f.get('detail') or ''}".strip())
        return out


def _detect_command(*, game_dir: Path | None = None, worlds: Sequence[Path] = (), titles: Sequence[str] = (), python: str = sys.executable) -> list[str]:
    cmd = [python, "-m", DETECT_MODULE, "--json"]
    if game_dir is not None:
        cmd += ["--game-dir", str(game_dir)]
    for w in worlds:
        cmd += ["--world", str(w)]
    for t in titles:
        cmd += ["--title", t]
    return cmd


def _scan(cmd: list[str], run: Runner, timeout_s: float) -> PracticeScanResult:
    try:
        r = run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RulesetViolation(f"rsg-practice preflight could not run ({exc!r}); a ruleset run needs a clean scan") from exc
    report: dict[str, Any] = {}
    try:
        report = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        report = {"unparsed_stdout": r.stdout[-2000:]}
    return PracticeScanResult(clean=r.returncode == EXIT_CLEAN, exit_code=r.returncode, report=report, stderr=r.stderr[-2000:])


def practice_preflight(
    settings: Settings,
    *,
    window_titles: Sequence[str] = (),
    run: Runner = subprocess.run,
    timeout_s: float = 120.0,
    bus: EventBus | None = None,
) -> PracticeScanResult:
    """Scan the game directory for the practice mod in a child process; refuse unless clean."""
    game_dir = require_game_dir(settings)
    res = _scan(_detect_command(game_dir=game_dir, titles=window_titles), run, timeout_s)
    if res.clean:
        return res
    if res.exit_code == EXIT_PRACTICE_FOUND:
        why = "; ".join(res.blocking) or "practice-mod traces found"
        msg = f"rsg-practice preflight refused the run: {why}"
    elif res.exit_code == EXIT_USAGE:
        msg = f"rsg-practice preflight: bad game directory {game_dir} ({res.stderr.strip()})"
    else:
        msg = f"rsg-practice preflight failed with exit code {res.exit_code}: {res.stderr.strip()}"
    if bus is not None:
        bus.publish(RulesetViolationAttempt(detail=msg[:500]))
    raise RulesetViolation(msg)


def certify_world(world_dir: Path | str, *, run: Runner = subprocess.run, timeout_s: float = 120.0) -> PracticeScanResult:
    """Post-run (EVAL_POSTRUN side): a world opened with the practice mod is never certifiable."""
    res = _scan(_detect_command(worlds=[Path(world_dir)]), run, timeout_s)
    if not res.clean:
        raise RulesetViolation(f"world {world_dir} is not certifiable: {'; '.join(res.blocking) or res.stderr.strip()}")
    return res


class RulesetSentinel:
    """``<gamedir>/rsg-ruleset-run.lock`` for the duration of a ruleset run (child processes)."""

    def __init__(self, game_dir: Path | str, run_id: str, *, run: Runner = subprocess.run, python: str = sys.executable, timeout_s: float = 30.0) -> None:
        self.game_dir = Path(game_dir)
        self.run_id = run_id
        self._run = run
        self._python = python
        self._timeout = timeout_s
        self.created = False

    def _cmd(self, action: str) -> list[str]:
        return [self._python, "-m", PRACTICE_MODULE, "sentinel", action, "--game-dir", str(self.game_dir), "--run-id", self.run_id]

    def create(self) -> None:
        """Create the lock in a child process; any failure (exit code, hang, missing python)
        refuses the ruleset start."""
        try:
            r = self._run(self._cmd("create"), capture_output=True, text=True, timeout=self._timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RulesetViolation(f"ruleset sentinel could not be created: {exc!r}") from exc
        if r.returncode != 0:
            raise RulesetViolation(f"ruleset sentinel could not be created: {r.stderr.strip() or r.stdout.strip()}")
        self.created = True

    def remove(self) -> bool:
        if not self.created:
            return False
        try:
            r = self._run(self._cmd("remove"), capture_output=True, text=True, timeout=self._timeout)
        except (OSError, subprocess.SubprocessError):
            return False
        self.created = r.returncode != 0
        return r.returncode == 0


def forbidden_roots(settings: Settings) -> list[Path]:
    """The game directory, extra forbidden directories and the evaluator's sink."""
    return [Path(p) for p in settings.paths.forbidden_runtime_roots()]


def install_guards(ruleset: Ruleset, settings: Settings) -> dict[str, Any]:
    """``install_ruleset`` + ``install_process_guards`` (the jar allow-listed); returns what was installed."""
    if active_ruleset() is None:
        install_ruleset(ruleset)
    roots: list[Path] = []
    allowed: list[Path] = []
    if ruleset.mode.is_ruleset:
        require_game_dir(settings)
        roots = forbidden_roots(settings)
        if settings.paths.client_jar_path is not None:
            allowed.append(Path(settings.paths.client_jar_path))
    return install_process_guards(ruleset, forbidden_roots=roots, allowed_files=allowed)


class PracticeAnnouncementWatch:
    """Observation check: stop a ruleset run when the F3 column carries the mod's tag line.

    ``on_violation(detail)`` is called once (the runner ends the run); a
    ``RulesetViolationAttempt`` is published. Only the rendered F3 text is read.
    """

    def __init__(self, bus: EventBus, on_violation: Callable[[str], Any], tag: str = PRACTICE_ANNOUNCE_TAG) -> None:
        self.bus = bus
        self.on_violation = on_violation
        self.tag = tag.upper()
        self.tripped: str | None = None

    def __call__(self, obs: Observation) -> None:
        if self.tripped is not None:
            return
        f3 = obs.f3.value_or_none()
        if f3 is None:
            return
        for line in f3.raw_lines:
            if isinstance(line, str) and line.strip().upper().startswith(self.tag):
                self.tripped = f"practice mod announced on the F3 screen: {line.strip()[:120]!r}"
                self.bus.publish(RulesetViolationAttempt(detail=self.tripped))
                self.on_violation(self.tripped)
                return
