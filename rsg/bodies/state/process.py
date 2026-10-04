"""Launching the Node bridge and checking that it can run (``rsg doctor`` items).

:class:`BridgeProcess` spawns ``node bridge/mineflayer/bridge.mjs`` and waits for its readiness
line (stdout is drained afterwards, stderr is kept as a tail). It is privileged infrastructure:
constructing it needs the same tokens as the client, plus

* ``allow_full``: a ``MINEFLAYER_STATE_FULL`` token (teacher snapshots);
* ``allow_freeze``: a ``COMMANDS`` or ``RCON`` token, or a pause-tier REHEARSAL, whose pause
  actuator is exactly this freeze (bridge ``--allow-freeze``: the Carpet tick freeze and nothing else);
* ``allow_commands``: a ``COMMANDS`` token (bridge ``--allow-commands``: the Carpet mob-cap query
  for the F3 and the mirror client's ``/spectate``). No run mode gets these for free.

Server commands go over RCON (``bridge.rcon_host``/``rcon_port``); the bridge reads the password
from the environment variable ``bridge.rcon_password_env`` names, which it inherits from this
process. Python never reads the password.

:func:`bridge_doctor` reports node, ``npm install``, the server jar and the sound registry without
starting anything.
"""

import asyncio
import json
import re
import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import ClassVar

from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.config import Settings
from rsg.core.errors import CapabilityError, NotConfigured, Unavailable
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter, RunMode, TimingTier, active_ruleset, verify_token

MIN_NODE_MAJOR = 22
ENTRY = "bridge.mjs"
REGISTRIES_RELATIVE = Path("generated") / "reports" / "registries.json"
ENABLE_DOC = "docs/ENABLING.md#mineflayer-bridge"


def node_major_version(node: str) -> int | None:
    """Major version of ``node`` (None when it is missing or unparsable)."""
    exe = shutil.which(node)
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"v(\d+)\.", out.strip())
    return int(m.group(1)) if m else None


def check_bridge_installed(settings: Settings) -> Path:
    """Return the bridge directory or raise NotConfigured naming what is missing."""
    major = node_major_version(settings.bridge.node_executable)
    if major is None:
        raise NotConfigured(
            "bridge.mineflayer", f"install Node {MIN_NODE_MAJOR}+ ({settings.bridge.node_executable!r} not found)",
            config_key="bridge.node_executable", doc=ENABLE_DOC,
        )
    if major < MIN_NODE_MAJOR:
        raise NotConfigured(
            "bridge.mineflayer", f"Node {major} is too old; mineflayer 4.39 needs Node {MIN_NODE_MAJOR}+",
            config_key="bridge.node_executable", doc=ENABLE_DOC,
        )
    bridge_dir = Path(settings.bridge.bridge_dir)
    if not (bridge_dir / ENTRY).is_file():
        raise NotConfigured("bridge.mineflayer", f"{bridge_dir / ENTRY} is missing", config_key="bridge.bridge_dir", doc=ENABLE_DOC)
    if not (bridge_dir / "node_modules" / "mineflayer").is_dir():
        raise NotConfigured(
            "bridge.mineflayer", f"run `npm install` in {bridge_dir}", config_key="bridge.bridge_dir", doc=ENABLE_DOC
        )
    return bridge_dir


def registries_path(settings: Settings) -> Path | None:
    """The server data generator's registries.json (sound-event ids), when the user generated it."""
    if settings.bridge.server_dir is None:
        return None
    p = Path(settings.bridge.server_dir) / REGISTRIES_RELATIVE
    return p if p.is_file() else None


def bridge_doctor(settings: Settings) -> list[HealthReport]:
    """Health of everything the state body needs, without starting it."""
    reports: list[HealthReport] = []
    try:
        d = check_bridge_installed(settings)
        reports.append(HealthReport(component="bridge.mineflayer", availability=Availability.UNTESTED,
                                    detail=f"installed at {d}; live 1.16.1 play is untested"))
    except NotConfigured as exc:
        reports.append(HealthReport(component="bridge.mineflayer", availability=Availability.NOT_CONFIGURED,
                                    detail=str(exc), enable_hint=exc.what_to_set))
    jar = settings.bridge.server_jar_path
    if jar is None or not Path(jar).is_file():
        reports.append(HealthReport(component="bridge.server", availability=Availability.NOT_CONFIGURED,
                                    detail="no local 1.16.1 server jar", enable_hint="set bridge.server_jar_path (you accept the EULA)"))
    else:
        reports.append(HealthReport(component="bridge.server", availability=Availability.UNTESTED, detail=str(jar)))
    reg = registries_path(settings)
    if reg is None:
        reports.append(HealthReport(
            component="bridge.sound_registry", availability=Availability.DEGRADED,
            detail="numeric sound ids cannot be named, so id-only sounds give no subtitles",
            enable_hint="run `java -cp server.jar net.minecraft.data.Main --reports` in bridge.server_dir",
        ))
    else:
        reports.append(HealthReport(component="bridge.sound_registry", availability=Availability.AVAILABLE, detail=str(reg)))
    return reports


@untested("only --world fake is exercised here; a bot on a live offline-mode 1.16.1 server is untested_integration")
class BridgeProcess(PrivilegedAdapter):
    """The Node bridge as a child process."""

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = (Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL)

    def __init__(
        self,
        *tokens: CapabilityToken,
        settings: Settings,
        world: str = "mineflayer",
        allow_full: bool = False,
        allow_freeze: bool = False,
        allow_commands: bool = False,
        port: int | None = None,
        startup_timeout_s: float = 30.0,
    ) -> None:
        super().__init__(*tokens)
        by_channel = {t.channel: t for t in tokens if isinstance(t, CapabilityToken)}
        if allow_full:
            if Channel.MINEFLAYER_STATE_FULL not in by_channel:
                raise CapabilityError("allow_full needs a MINEFLAYER_STATE_FULL token")
            verify_token(by_channel[Channel.MINEFLAYER_STATE_FULL], Channel.MINEFLAYER_STATE_FULL)
        if allow_commands:
            if Channel.COMMANDS not in by_channel:
                raise CapabilityError("allow_commands (mob caps, mirror spectate) needs a COMMANDS token")
            verify_token(by_channel[Channel.COMMANDS], Channel.COMMANDS)
        if allow_freeze:
            granted = [c for c in (Channel.COMMANDS, Channel.RCON) if c in by_channel]
            if granted:
                verify_token(by_channel[granted[0]], granted[0])
            else:
                active = active_ruleset()
                if not (active is not None and active.mode is RunMode.REHEARSAL and active.timing_tier is TimingTier.PAUSE):
                    raise CapabilityError("allow_freeze needs a COMMANDS or RCON token, or a pause-tier REHEARSAL")
        if world not in ("mineflayer", "fake"):
            raise ValueError("world must be 'mineflayer' or 'fake'")
        self.settings = settings
        self.world = world
        self.allow_full = allow_full
        self.allow_freeze = allow_freeze
        self.allow_commands = allow_commands
        self.port = settings.bridge.bridge_port if port is None else port
        self.startup_timeout_s = startup_timeout_s
        self.proc: asyncio.subprocess.Process | None = None
        self.url: str | None = None
        self.stderr_tail: deque[str] = deque(maxlen=200)
        self._drain: asyncio.Task[None] | None = None
        self._drain_out: asyncio.Task[None] | None = None
        self.stdout_tail: deque[str] = deque(maxlen=200)

    def argv(self) -> list[str]:
        b = self.settings.bridge
        args = [
            b.node_executable, ENTRY, "--host", b.bridge_host, "--port", str(self.port),
            "--server-host", b.server_host, "--server-port", str(b.server_port), "--username", b.bot_username,
            "--world", self.world,
        ]
        if self.settings.client.render_distance is not None:
            args += ["--render-distance", str(self.settings.client.render_distance)]
        reg = registries_path(self.settings)
        if reg is not None:
            args += ["--registries", str(reg)]
        if self.allow_full:
            args.append("--allow-full")
        if self.allow_freeze:
            args.append("--allow-freeze")
        if self.allow_commands:
            args.append("--allow-commands")
        if self.allow_freeze or self.allow_commands:
            args += ["--rcon-host", b.rcon_host, "--rcon-port", str(b.rcon_port), "--rcon-password-env", b.rcon_password_env]
        return args

    async def start(self) -> str:
        bridge_dir = check_bridge_installed(self.settings)
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv(), cwd=str(bridge_dir), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        assert self.proc.stdout is not None
        self._drain = asyncio.create_task(self._drain_stderr(self.proc), name="bridge-stderr")
        try:
            line = await asyncio.wait_for(self.proc.stdout.readline(), self.startup_timeout_s)
        except asyncio.TimeoutError as exc:
            await self.stop()
            raise Unavailable("the bridge did not report readiness in time") from exc
        if not line:
            await asyncio.sleep(0.05)
            tail = " | ".join(list(self.stderr_tail)[-5:])
            await self.stop()
            raise Unavailable(f"the bridge exited during startup: {tail}")
        info = json.loads(line)
        # Anything a dependency prints later must not fill the pipe and stall the bridge's loop.
        self._drain_out = asyncio.create_task(self._drain_stream(self.proc.stdout, self.stdout_tail), name="bridge-stdout")
        self.url = f"ws://{self.settings.bridge.bridge_host}:{info['port']}"
        return self.url

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        await self._drain_stream(proc.stderr, self.stderr_tail)

    @staticmethod
    async def _drain_stream(stream: asyncio.StreamReader | None, tail: deque[str]) -> None:
        if stream is None:
            return
        while True:
            line = await stream.readline()
            if not line:
                return
            tail.append(line.decode(errors="replace").rstrip())

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        drain, self._drain = self._drain, None
        drain_out, self._drain_out = self._drain_out, None
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        for task in (drain, drain_out):
            if task is None:
                continue
            try:
                await asyncio.wait_for(task, 2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
