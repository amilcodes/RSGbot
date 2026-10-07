"""Where live output goes: the persistent live workspace (``paths.live_dir``, default ``../live``
next to the repo; ``RSG__PATHS__LIVE_DIR`` overrides it).

    <live>/attempts/<segment>/<attempt>/   segment evidence (``rsg.live run`` / ``rsg segment run`` default --out)
    <live>/attempts/i<N>/<segment>/<attempt>/  the same for practice instance N (``--instance N``)
    <live>/attempts/results.json           every attempt row (all instances)
    <live>/attempts/ab/                    parallel A/B round records (``rsg segment ab``)
    <live>/bench/                          micro-bench evidence (``rsg.live.bench`` default --out)
    <live>/night/SCOREBOARD.md             the stage scoreboard (``python -m rsg.live.scoreboard``)
    <live>/jobs/                           Terminal job folders (``python -m rsg.live.terminal``)
    <live>/checks/                         window / launcher captures of the tools
    <live>/operator_log.md                 plain-English progress lines
    <live>/notes.md                        coordination notes between workflows

The 2026-10-07 13:03 reboot wiped ``/private/tmp`` and every live file kept there, so a live root
under a temporary directory (``/tmp``, ``/private/tmp``, ``/var/folders``, the process temp dir,
which also holds Claude scratchpads) is refused with :class:`NotConfigured` (docs/LIVE_RULES.md).
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rsg.core.errors import NotConfigured

COMPONENT = "live.paths"
TEMP_ROOTS: tuple[str, ...] = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders", "/var/tmp", "/private/var/tmp")


def _under(p: Path, root: Path) -> bool:
    try:
        p.relative_to(root)
        return True
    except ValueError:
        return False


def is_temporary(path: Path | str) -> bool:
    """Whether ``path`` lies under a directory macOS clears on restart (or the process temp dir)."""
    p = Path(path).expanduser()
    cands = {p, p.resolve()} if p.is_absolute() else {p.resolve()}
    roots = {Path(r) for r in TEMP_ROOTS}
    try:
        roots.add(Path(tempfile.gettempdir()).resolve())
    except OSError:  # pragma: no cover
        pass
    return any(_under(c, r) for c in cands for r in roots)


@dataclass(frozen=True)
class LivePaths:
    root: Path

    @property
    def attempts(self) -> Path:
        return self.root / "attempts"

    @property
    def results(self) -> Path:
        return self.attempts / "results.json"

    def attempts_for(self, instance: int | None) -> Path:
        """Evidence root of one practice instance: ``attempts/i<N>`` (``attempts`` when None). The
        rows of every instance still go to the one ``attempts/results.json`` (file-locked)."""
        return self.attempts if instance is None else self.attempts / f"i{int(instance)}"

    @property
    def ab(self) -> Path:
        """Parallel A/B round records (``rsg segment ab``)."""
        return self.attempts / "ab"

    @property
    def bench(self) -> Path:
        return self.root / "bench"

    @property
    def night(self) -> Path:
        return self.root / "night"

    @property
    def scoreboard(self) -> Path:
        return self.night / "SCOREBOARD.md"

    @property
    def scoreboard_notes(self) -> Path:
        return self.night / "scoreboard_notes.json"

    @property
    def jobs(self) -> Path:
        return self.root / "jobs"

    @property
    def checks(self) -> Path:
        return self.root / "checks"

    @property
    def operator_log(self) -> Path:
        return self.root / "operator_log.md"

    @property
    def notes(self) -> Path:
        return self.root / "notes.md"


def live_root(settings: Any = None) -> Path:
    """The live workspace root from ``settings.paths.live_dir`` (the live settings when None)."""
    if settings is None:
        from .profile import live_settings

        settings = live_settings()
    root = Path(settings.paths.live_dir).expanduser()
    if not root.is_absolute():
        root = Path(settings.paths.project_root) / root
    if is_temporary(root):
        raise NotConfigured(
            COMPONENT,
            f"paths.live_dir is {root}, a temporary directory that is wiped on restart; point it at a persistent folder",
            env_var="RSG__PATHS__LIVE_DIR",
            config_key="paths.live_dir",
        )
    return root


def live_paths(settings: Any = None) -> LivePaths:
    return LivePaths(live_root(settings))


__all__ = ["LivePaths", "TEMP_ROOTS", "is_temporary", "live_paths", "live_root"]
