"""Practice instances: which game directory, ports, token and settings profile a live process uses.

One setting selects the instance everywhere the live stack reaches the game:

==============================  ==========================================================================
``--instance N``                 instance N: ``minecraft-rsg-practice`` (N = 1) or ``minecraft-rsg-practice-N``
                                 next to it (``~/Library/Application Support``)
``--game-dir PATH``              that game directory (its number from a ``-N`` suffix, else 1)
``RSG_PRACTICE_GAME_DIR``        the same through the environment (what child processes inherit)
==============================  ==========================================================================

Everything else is read from the instance's own files, never configured twice: the oracle and
frame ports and the token from ``config/rsg-practice.json`` (:class:`rsg.practice.config.ModConfigView`),
the settings profile from ``options.txt`` (:func:`detect_profile`), the java process from the
process listening on the oracle port (:func:`listening_pid`). Port convention for new instances
(``scripts/make_instance.py``): oracle ``47615 + 10 (N - 1)``, frames oracle + 1.

The token is never printed or stored outside the instance's config; a game command line (it
carries the launcher's access token) is never printed or stored either: :func:`java_heap_flags`
reads it in memory and keeps only the ``-Xmx`` / ``-Xms`` flags.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .config import GAME_DIR_ENV, MOD_CONFIG_RELPATH, ModConfigView

# the Mac keeps the practice game directories in Application Support; Linux (the 2026-10-21 cloud machine) in the home
# directory. RSG_APP_SUPPORT overrides both
APP_SUPPORT = Path(os.environ["RSG_APP_SUPPORT"]) if os.environ.get("RSG_APP_SUPPORT") else (
    Path.home() / "Library" / "Application Support" if sys.platform == "darwin" else Path.home())
BASE_NAME = "minecraft-rsg-practice"
BASE_ORACLE_PORT = 47615
PORT_STRIDE = 10
MAX_INSTANCES = 8

LEAN_JVM_ARGS = "-Xmx1280M -Xms512M -XX:+UseG1GC -XX:MaxGCPauseMillis=50"
"""Launcher JVM arguments of a ``practice_lean`` instance (heap cap 1.25 GB; the launcher default is
``-Xmx2G`` plus G1 tuning). docs/DECISIONS.md 2026-10-07 16:30 [instances]."""

Runner = Callable[..., subprocess.CompletedProcess[str]]


class InstanceError(ValueError):
    """The instance selection is contradictory or names no usable game directory."""


def game_dir_for(n: int, *, base: Path | None = None) -> Path:
    """Instance ``n``'s game directory (1 is the original practice instance)."""
    if not 1 <= int(n) <= MAX_INSTANCES:
        raise InstanceError(f"instance number must be 1..{MAX_INSTANCES}, not {n}")
    root = base or APP_SUPPORT
    return root / (BASE_NAME if int(n) == 1 else f"{BASE_NAME}-{int(n)}")


def number_of(game_dir: Path | str) -> int:
    """The instance number a game directory stands for (``...-N`` suffix, else 1)."""
    m = re.fullmatch(re.escape(BASE_NAME) + r"-(\d+)", Path(game_dir).name)
    return int(m.group(1)) if m else 1


def ports_for(n: int) -> tuple[int, int]:
    """The (oracle, frame) ports ``make_instance`` gives instance ``n`` (instance 1: 47615 / 47616)."""
    oracle = BASE_ORACLE_PORT + PORT_STRIDE * (int(n) - 1)
    return oracle, oracle + 1


# -- options.txt -> profile ------------------------------------------------------------------------------------


def read_options(game_dir: Path | str) -> dict[str, str]:
    from rsg.core.client_options import parse_options

    p = Path(game_dir) / "options.txt"
    try:
        return parse_options(p.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def detect_profile(game_dir: Path | str, options: Mapping[str, str] | None = None) -> str | None:
    """The practice preset whose render-cost options ``options.txt`` holds (``practice`` or
    ``practice_lean``), or None when it matches neither. Only the options the presets differ in are
    compared (``rsg settings verify`` checks the whole profile)."""
    from rsg.core.client_options import PARTICLES
    from rsg.core.config import CLIENT_PROFILE_PRESETS

    o = dict(options) if options is not None else read_options(game_dir)
    if not o:
        return None

    def matches(name: str) -> bool:
        p = CLIENT_PROFILE_PRESETS[name]
        try:
            if p.render_distance is not None and int(o.get("renderDistance", "-1")) != p.render_distance:
                return False
            if p.max_fps is not None and int(o.get("maxFps", "-1")) != p.max_fps:
                return False
            if abs(float(o.get("entityDistanceScaling", "nan")) - p.entity_distance_scaling) > 1e-6:
                return False
            return int(o.get("particles", "-1")) == PARTICLES[p.particles]
        except ValueError:
            return False

    for name in ("practice_lean", "practice"):
        if matches(name):
            return name
    return None


# -- processes ---------------------------------------------------------------------------------------------


def _out(run: Runner, cmd: list[str], timeout: float = 10.0) -> str:
    try:
        return run(cmd, capture_output=True, text=True, timeout=timeout, check=False).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def listening_pid(port: int, *, run: Runner = subprocess.run) -> int | None:
    """The pid listening on ``127.0.0.1:port`` (``lsof``), or None."""
    for line in _out(run, ["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"]).split():
        if line.strip().isdigit():
            return int(line.strip())
    return None


def rss_mb(pid: int, *, run: Runner = subprocess.run) -> float | None:
    v = _out(run, ["ps", "-o", "rss=", "-p", str(int(pid))]).strip()
    return round(int(v) / 1024.0, 1) if v.isdigit() else None


_HEAP_RE = re.compile(r"(?<!\S)-Xm([sx])(\d+)([kKmMgG]?)(?!\S)")


def heap_flags(command_line: str) -> dict[str, str]:
    """``{"xmx": "-Xmx2G", "xms": ...}`` from a java command line (nothing else is kept)."""
    out: dict[str, str] = {}
    for m in _HEAP_RE.finditer(command_line):
        out["xmx" if m.group(1) == "x" else "xms"] = f"-Xm{m.group(1)}{m.group(2)}{m.group(3)}"
    return out


def heap_mb(flag: str | None) -> float | None:
    """``-Xmx1280M`` -> 1280.0, ``-Xmx2G`` -> 2048.0."""
    if not flag:
        return None
    m = re.fullmatch(r"-Xm[sx](\d+)([kKmMgG]?)", flag)
    if m is None:
        return None
    v, u = float(m.group(1)), m.group(2).lower()
    return {"k": v / 1024.0, "m": v, "g": v * 1024.0, "": v / (1024.0 * 1024.0)}[u]


def java_heap_flags(pid: int, *, run: Runner = subprocess.run) -> dict[str, str]:
    """The heap flags of process ``pid``. Its command line holds the launcher's access token: it is
    read in memory only and dropped here; only ``-Xmx`` / ``-Xms`` leave this function."""
    line = _out(run, ["ps", "-ww", "-o", "command=", "-p", str(int(pid))])
    flags = heap_flags(line)
    del line
    return flags


def phys_footprint_mb(pid: int, *, run: Runner = subprocess.run) -> float | None:
    """macOS ``footprint -p PID``: the process's physical footprint (resident + compressed +
    swapped; what memory pressure sees). RSS undercounts a process whose pages were compressed."""
    text = _out(run, ["footprint", "-p", str(int(pid))], timeout=90.0)
    m = re.search(r"Footprint:\s*([\d.]+)\s*([KMG])B", text)
    if m is None:
        return None
    v, u = float(m.group(1)), m.group(2)
    return round({"K": v / 1024.0, "M": v, "G": v * 1024.0}[u], 1)


# -- the instance ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PracticeInstance:
    """One practice game directory and what its files say."""

    n: int
    game_dir: Path

    @property
    def label(self) -> str:
        return f"i{self.n}"

    def mod_config(self) -> ModConfigView | None:
        return ModConfigView.load(self.game_dir / MOD_CONFIG_RELPATH)

    @property
    def oracle_port(self) -> int:
        mc = self.mod_config()
        return mc.port if mc is not None else ports_for(self.n)[0]

    @property
    def frame_port(self) -> int:
        mc = self.mod_config()
        if mc is not None and mc.frame_port is not None:
            return int(mc.frame_port)
        return self.oracle_port + 1

    def exists(self) -> bool:
        return self.game_dir.is_dir()

    def options(self) -> dict[str, str]:
        return read_options(self.game_dir)

    def profile(self) -> str | None:
        return detect_profile(self.game_dir)

    def java_pid(self, *, run: Runner = subprocess.run) -> int | None:
        """The game process of this instance: the one listening on its oracle port."""
        return listening_pid(self.oracle_port, run=run)

    def client_config(self, env: Mapping[str, str] | None = None, **overrides: Any) -> Any:
        """A :class:`rsg.practice.config.PracticeClientConfig` for this instance: port and token from
        its mod config. A process-wide ``RSG_PRACTICE_PORT`` is ignored here (it would point every
        instance at one port); ``RSG_PRACTICE_TOKEN`` still overrides the file's token."""
        from .config import PORT_ENV, PracticeClientConfig

        e = {k: v for k, v in (os.environ if env is None else env).items() if k != PORT_ENV}
        return PracticeClientConfig.from_settings(None, env=e, game_dir=self.game_dir, **overrides)

    def frame_endpoint(self, env: Mapping[str, str] | None = None) -> Any:
        """The instance's frame socket (port from its mod config; a process-wide
        ``RSG_PRACTICE_FRAME_PORT`` is ignored for the same reason as above)."""
        from rsg.shell.mod_frames import FRAME_PORT_ENV, endpoint_from_env

        e = {k: v for k, v in (os.environ if env is None else env).items() if k != FRAME_PORT_ENV}
        return endpoint_from_env(e, game_dir=self.game_dir)

    def env(self) -> dict[str, str]:
        """What a child process needs to resolve the same instance."""
        return {GAME_DIR_ENV: str(self.game_dir)}

    def describe(self) -> dict[str, Any]:
        mc = self.mod_config()
        return {
            "instance": self.n,
            "game_dir": str(self.game_dir),
            "exists": self.exists(),
            "oracle_port": self.oracle_port,
            "frame_port": self.frame_port,
            "mod_config": None if mc is None else {"dev_mode": mc.dev_mode, "oracle_enabled": mc.oracle_enabled, "frame_export": mc.frame_export_enabled, "autoload_world": mc.autoload_world, "token_set": mc.token is not None},
            "profile": self.profile(),
        }


def resolve_instance(instance: int | None = None, game_dir: Path | str | None = None, env: Mapping[str, str] | None = None, *, base: Path | None = None) -> PracticeInstance:
    """The instance a live process works on. ``instance`` and ``game_dir`` must agree when both
    are given; without either, ``RSG_PRACTICE_GAME_DIR``; without that, instance 1."""
    env = os.environ if env is None else env
    if game_dir is not None:
        gd = Path(game_dir).expanduser()
        n = number_of(gd)
        if instance is not None and int(instance) != n:
            raise InstanceError(f"--instance {instance} and --game-dir {gd} (instance {n}) disagree")
        return PracticeInstance(n, gd)
    if instance is not None:
        return PracticeInstance(int(instance), game_dir_for(int(instance), base=base))
    if env.get(GAME_DIR_ENV):
        gd = Path(env[GAME_DIR_ENV]).expanduser()
        return PracticeInstance(number_of(gd), gd)
    return PracticeInstance(1, game_dir_for(1, base=base))


def known_instances(*, base: Path | None = None) -> list[PracticeInstance]:
    """Instance 1 and every ``minecraft-rsg-practice-N`` directory that exists."""
    out = [PracticeInstance(1, game_dir_for(1, base=base))]
    for n in range(2, MAX_INSTANCES + 1):
        gd = game_dir_for(n, base=base)
        if gd.is_dir():
            out.append(PracticeInstance(n, gd))
    return out


__all__ = [
    "APP_SUPPORT",
    "BASE_NAME",
    "InstanceError",
    "LEAN_JVM_ARGS",
    "PracticeInstance",
    "detect_profile",
    "game_dir_for",
    "heap_flags",
    "heap_mb",
    "java_heap_flags",
    "known_instances",
    "listening_pid",
    "number_of",
    "phys_footprint_mb",
    "ports_for",
    "read_options",
    "resolve_instance",
    "rss_mb",
]
