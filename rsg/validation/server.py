"""Local 1.16.1 dedicated-server control for world rotation (V09, V16, V19 need many worlds).

:class:`ServerController` edits ``server.properties`` (level name, level seed, difficulty) in the
user's server directory, starts ``java -jar <server jar> nogui`` and waits until the server and
its RCON listener are up, and stops it with the ``stop`` console command.

What it never does:

* accept the Minecraft EULA -- ``eula.txt`` must already say ``eula=true`` (the user accepts
  it); otherwise construction raises ``NotConfigured``;
* write the RCON password -- ``server.properties`` must already have ``enable-rcon=true`` and an
  ``rcon.password``; the harness reads the same password from ``bridge.rcon_password_env``;
* touch any world other than the ``rsgv_*`` levels it creates.

Game version: every run is stamped with the version of the server that produced it.
:func:`server_jar_version` reads the configured jar's ``version.json`` (the check the core
``JarAssetSource`` applies to the client jar) and its SHA-1 for the record; the controller
also parses the ``Starting minecraft server version X`` line of each start
(:func:`parse_server_version_line`) and keeps it as :attr:`ServerController.version`.

Pure helpers (:func:`read_properties`, :func:`render_properties`, :func:`rotation_updates`,
:func:`server_jar_version`, :func:`parse_server_version_line`) are tested offline; the process
control is ``@untested`` until a server jar is configured.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from rsg.core.availability import untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, Unavailable

LEVEL_PREFIX = "rsgv_"

_VERSION_LINE = re.compile(r"Starting minecraft server version (?P<v>\S+)")


def parse_server_version_line(line: str) -> str | None:
    """The version in a server log line ``... Starting minecraft server version 1.16.1`` (else None)."""
    m = _VERSION_LINE.search(line)
    return m.group("v") if m else None


@dataclass(frozen=True)
class JarVersion:
    """What a server jar says about itself."""

    version: str
    sha1: str
    path: Path

    @property
    def source(self) -> str:
        return f"server jar version.json ({self.path.name}, sha1 {self.sha1})"


def server_jar_version(path: Path | str) -> JarVersion:
    """Read ``version.json`` from a server jar (``NotConfigured`` when absent or unreadable).

    1.14+ server jars carry ``version.json`` with ``id``/``name``; the SHA-1 of the whole jar is
    recorded with every run so the exact binary can be audited later.
    """
    p = Path(path).expanduser()
    if not p.is_file():
        raise NotConfigured("validation.server", f"server jar not found at {p}", config_key="bridge.server_jar_path")
    digest = hashlib.sha1(p.read_bytes()).hexdigest()  # noqa: S324 - an identifier, not a security hash
    try:
        with zipfile.ZipFile(p) as z:
            meta = json.loads(z.read("version.json"))
    except (zipfile.BadZipFile, KeyError, json.JSONDecodeError, OSError) as exc:
        raise NotConfigured(
            "validation.server",
            f"{p} is not a server jar with a readable version.json ({exc!r}); use the official 1.16.1 server jar",
            config_key="bridge.server_jar_path",
        ) from exc
    version = meta.get("id") or meta.get("name")
    if not isinstance(version, str) or not version:
        raise NotConfigured("validation.server", f"{p}: version.json has no id", config_key="bridge.server_jar_path")
    return JarVersion(version=version, sha1=digest, path=p)


def read_properties(text: str) -> dict[str, str]:
    """Parse ``server.properties`` (``key=value`` lines; ``#`` comments ignored)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def render_properties(original: str, updates: Mapping[str, str]) -> str:
    """Apply ``updates`` to the file text, keeping comments, order and unknown keys."""
    seen: set[str] = set()
    lines: list[str] = []
    for line in original.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in updates:
                lines.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        lines.append(line)
    for k, v in updates.items():
        if k not in seen:
            lines.append(f"{k}={v}")
    return "\n".join(lines) + "\n"


def rotation_updates(seed: int, *, difficulty: str = "easy") -> dict[str, str]:
    """Properties for a fresh validation world on ``seed`` (never the RCON password or the EULA)."""
    return {"level-name": f"{LEVEL_PREFIX}{seed}", "level-seed": str(seed), "difficulty": difficulty}


def check_server_dir(server_dir: Path, rcon_port: int) -> list[str]:
    """Problems that block a validation server (EULA, RCON settings, online mode)."""
    problems: list[str] = []
    eula = server_dir / "eula.txt"
    if not eula.exists() or "eula=true" not in eula.read_text(encoding="utf-8", errors="replace").replace(" ", "").lower():
        problems.append(f"accept the Minecraft EULA yourself in {eula} (the harness never does)")
    props_path = server_dir / "server.properties"
    if not props_path.exists():
        problems.append(f"{props_path} is missing: start the server once to create it")
        return problems
    props = read_properties(props_path.read_text(encoding="utf-8", errors="replace"))
    if props.get("enable-rcon", "false").lower() != "true":
        problems.append("set enable-rcon=true in server.properties")
    if not props.get("rcon.password"):
        problems.append("set rcon.password in server.properties (and export the same value in the env var bridge.rcon_password_env)")
    if props.get("rcon.port") not in (None, str(rcon_port)):
        problems.append(f"rcon.port is {props.get('rcon.port')}, settings say {rcon_port}")
    if props.get("online-mode", "true").lower() != "false":
        problems.append("set online-mode=false so the offline Mineflayer bot can join")
    return problems


class ServerController:
    """Start, stop and rotate the user's local dedicated 1.16.1 server."""

    def __init__(self, settings: Settings, *, java: str = "java", memory: str = "2G", start_timeout_s: float = 180.0) -> None:
        self.jar = Path(settings.require("bridge.server_jar_path", component="validation.server", what="set bridge.server_jar_path to your own 1.16.1 server jar"))
        self.dir = Path(settings.require("bridge.server_dir", component="validation.server", what="set bridge.server_dir to the server's working directory"))
        problems = check_server_dir(self.dir, settings.bridge.rcon_port)
        if problems:
            raise NotConfigured("validation.server", "; ".join(problems), config_key="bridge.server_dir", doc="docs/ENABLING.md#local-server")
        self.java = java
        self.memory = memory
        self.start_timeout_s = start_timeout_s
        self.level_name: str | None = read_properties((self.dir / "server.properties").read_text(encoding="utf-8")).get("level-name")
        self.version: str | None = None  # from the last start's "Starting minecraft server version" line
        self._proc: asyncio.subprocess.Process | None = None

    def set_world(self, seed: int | None) -> int:
        """Point ``server.properties`` at a fresh ``rsgv_<seed>`` level; returns the seed."""
        s = seed if seed is not None else random.SystemRandom().randrange(-(2**63), 2**63)
        path = self.dir / "server.properties"
        path.write_text(render_properties(path.read_text(encoding="utf-8"), rotation_updates(s)), encoding="utf-8")
        self.level_name = f"{LEVEL_PREFIX}{s}"
        return s

    @untested("needs a user-supplied 1.16.1 server jar with the EULA accepted")
    async def start(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        self.version = None
        self._proc = await asyncio.create_subprocess_exec(
            self.java, f"-Xmx{self.memory}", "-jar", str(self.jar), "nogui",
            cwd=str(self.dir), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        assert self._proc.stdout is not None
        done = rcon_up = False

        async def wait_ready() -> None:
            nonlocal done, rcon_up
            assert self._proc is not None and self._proc.stdout is not None
            while not (done and rcon_up):
                line = await self._proc.stdout.readline()
                if not line:
                    raise Unavailable("the server exited during start-up")
                text = line.decode("utf-8", errors="replace")
                self.version = parse_server_version_line(text) or self.version
                done = done or "Done (" in text
                rcon_up = rcon_up or "RCON running on" in text

        try:
            await asyncio.wait_for(wait_ready(), self.start_timeout_s)
        except asyncio.TimeoutError as exc:
            await self.stop()
            raise Unavailable(f"server not ready within {self.start_timeout_s:g} s") from exc

    @untested("needs a user-supplied 1.16.1 server jar with the EULA accepted")
    async def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.returncode is not None:
            return
        if proc.stdin is not None:
            proc.stdin.write(b"stop\n")
            await proc.stdin.drain()
        try:
            await asyncio.wait_for(proc.wait(), 60)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    @untested("needs a user-supplied 1.16.1 server jar with the EULA accepted")
    async def rotate(self, seed: int | None) -> int:
        await self.stop()
        s = self.set_world(seed)
        await self.start()
        return s
