"""Configuration of the practice oracle client.

``rsg.core.config.Settings`` has no section for the practice mod yet (see the core change
request in ``docs/modules/practice_client.md``) and rejects unknown ``RSG__*`` overrides,
so this module reads its own environment variables, which never collide with Settings:

=============================  ==================================================================
``RSG_PRACTICE_TOKEN``          the oracle token (64 hex chars). The mod reads the same variable in
                                the game process, so one export serves both sides
``RSG_PRACTICE_PORT``           oracle port (default: the mod config's ``oracle.port``, else 47615)
``RSG_PRACTICE_GAME_DIR``       the practice instance's game directory (default
                                ``paths.minecraft_dir``); used to read ``config/rsg-practice.json``
=============================  ==================================================================

The token is a secret: it is never stored in ``rsg.yaml``, never part of a repr, and only
read when a session connects. Without ``RSG_PRACTICE_TOKEN`` the client may read
``oracle.token`` from the practice instance's own ``config/rsg-practice.json``
(``read_token_from_game_config``, default on): that file belongs to a dev/practice
instance, never to a ruleset instance, and this client cannot be constructed in a ruleset
process anyway.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured

from .errors import COMPONENT, DOC
from .protocol import DEFAULT_PORT, LOOPBACK_HOST

TOKEN_ENV = "RSG_PRACTICE_TOKEN"
PORT_ENV = "RSG_PRACTICE_PORT"
MIN_PORT = 1024
MAX_PORT = 65535
"""The port range the mod accepts for ``oracle.port`` (PracticeConfig.sanitize)."""
GAME_DIR_ENV = "RSG_PRACTICE_GAME_DIR"

MOD_CONFIG_RELPATH = Path("config") / "rsg-practice.json"
"""The mod's config file, relative to the game directory (``PracticeConfig.FILE_NAME``)."""

TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")


class ModConfigView(BaseModel):
    """What the client needs from ``<gamedir>/config/rsg-practice.json`` (``rsg-practice/config@1``).

    The token is excluded from ``repr`` and from ``model_dump``.
    """

    model_config = ConfigDict(frozen=True)

    path: Path
    dev_mode: bool = False
    oracle_enabled: bool = False
    port: int = DEFAULT_PORT
    token: str | None = Field(default=None, repr=False, exclude=True)
    labels_enabled: bool = False
    tick_enabled: bool = False
    tick_max_step: int | None = None
    max_line_bytes: int | None = None
    output_dir: str = "rsg-practice"
    frame_export_enabled: bool = False
    frame_port: int | None = None  # FrameExport#effectivePort: frame_export.port or oracle.port + 1
    autoload_world: str | None = None

    @classmethod
    def load(cls, path: Path | str) -> "ModConfigView | None":
        """Parse the mod config; ``None`` when the file is missing or not a JSON object."""
        p = Path(path)
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        oracle = raw.get("oracle") if isinstance(raw.get("oracle"), dict) else {}
        labels = raw.get("labels") if isinstance(raw.get("labels"), dict) else {}
        tick = raw.get("tick") if isinstance(raw.get("tick"), dict) else {}
        port = oracle.get("port")
        token = oracle.get("token")
        max_step = tick.get("max_step")
        mlb = oracle.get("max_line_bytes")
        fx = raw.get("frame_export") if isinstance(raw.get("frame_export"), dict) else {}
        oport = int(port) if isinstance(port, int) and not isinstance(port, bool) and MIN_PORT <= port <= MAX_PORT else DEFAULT_PORT
        fport = fx.get("port")
        if not (isinstance(fport, int) and not isinstance(fport, bool) and MIN_PORT <= fport <= MAX_PORT and fport != oport):
            fport = oport + 1 if oport < MAX_PORT else oport - 1
        aw = raw.get("autoload_world")
        return cls(
            path=p,
            dev_mode=raw.get("dev_mode") is True,
            oracle_enabled=oracle.get("enabled") is True,
            # the mod falls back to 47615 for a port outside 1024..65535 (PracticeConfig.sanitize)
            port=int(port) if isinstance(port, int) and not isinstance(port, bool) and MIN_PORT <= port <= MAX_PORT else DEFAULT_PORT,
            token=token if isinstance(token, str) and TOKEN_RE.match(token) else None,
            labels_enabled=labels.get("enabled") is True,
            tick_enabled=tick.get("enabled") is True,
            tick_max_step=int(max_step) if isinstance(max_step, int) and not isinstance(max_step, bool) and max_step > 0 else None,
            max_line_bytes=int(mlb) if isinstance(mlb, int) and not isinstance(mlb, bool) and mlb > 0 else None,
            output_dir=str(raw.get("output_dir") or "rsg-practice"),
            frame_export_enabled=fx.get("enabled") is True,
            frame_port=int(fport),
            autoload_world=aw.strip() if isinstance(aw, str) and aw.strip() else None,
        )

    @property
    def oracle_listening(self) -> bool:
        """Whether the mod would open the oracle at the next game start (both flags set)."""
        return self.dev_mode and self.oracle_enabled

    def output_root(self, game_dir: Path) -> Path:
        """``<gamedir>/<output_dir>`` (labels, scenario records, validation results)."""
        return (game_dir / self.output_dir).resolve()


class PracticeClientConfig(BaseModel):
    """Where the practice oracle listens and how the client behaves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: Literal["127.0.0.1"] = LOOPBACK_HOST  # the mod binds IPv4 loopback only
    port: int = Field(default=DEFAULT_PORT, ge=MIN_PORT, le=MAX_PORT)
    token_env: str = TOKEN_ENV
    game_dir: Path | None = None
    read_token_from_game_config: bool = True
    client_name: str = "rsg.practice/0.1"
    connect_timeout_s: float = Field(default=5.0, gt=0)
    hello_timeout_s: float = Field(default=7.0, gt=0)  # the mod's own hello deadline is 5 s
    request_timeout_s: float = Field(default=15.0, gt=0)  # the mod's default op timeout is 5 s
    max_line_bytes: int = Field(default=64 << 20, ge=1 << 16)  # longest line accepted FROM the mod
    mod_max_line_bytes: int = Field(default=1 << 20, ge=4096)  # longest request line the mod accepts
    event_queue_size: int = Field(default=65536, ge=16)  # per non-label channel, for next_push consumers
    label_queue_size: int = Field(default=512, ge=1)  # labels drop oldest beyond this (counted)
    history_size: int = Field(default=512, ge=0)  # recent pushes per channel kept for wait_push
    auto_connect: bool = True

    # -- construction ------------------------------------------------------------------------------------
    @classmethod
    def from_settings(cls, settings: Settings | None = None, env: Mapping[str, str] | None = None, **overrides: Any) -> "PracticeClientConfig":
        """Config from the environment, ``paths.minecraft_dir`` and the mod's own config file."""
        env = os.environ if env is None else env
        data: dict[str, Any] = {}
        game_dir: Path | None = None
        if overrides.get("game_dir") is not None:
            # an explicit game directory (``--instance`` / ``--game-dir``) also decides the port: before
            # 2026-10-07 the port came only from the env / settings directory, so a client built for a
            # second instance (oracle 47625) silently dialled instance 1's default 47615 with the same token
            game_dir = Path(overrides["game_dir"])
        elif env.get(GAME_DIR_ENV):
            game_dir = Path(env[GAME_DIR_ENV])
        elif settings is not None and settings.paths.minecraft_dir is not None:
            game_dir = Path(settings.paths.minecraft_dir)
        if game_dir is not None:
            data["game_dir"] = game_dir
        if env.get(PORT_ENV):
            try:
                data["port"] = int(env[PORT_ENV])
            except ValueError as exc:
                raise NotConfigured(COMPONENT, f"{PORT_ENV} must be an integer port, got {env[PORT_ENV]!r}", env_var=PORT_ENV, doc=DOC) from exc
            if not MIN_PORT <= data["port"] <= MAX_PORT:
                raise NotConfigured(COMPONENT, f"{PORT_ENV} must be a port in {MIN_PORT}..{MAX_PORT} (the mod's oracle.port range), got {data['port']}", env_var=PORT_ENV, doc=DOC)
        elif game_dir is not None:
            mc = ModConfigView.load(game_dir / MOD_CONFIG_RELPATH)
            if mc is not None:
                data["port"] = mc.port
        data.update(overrides)
        return cls.model_validate(data)

    # -- the mod's config file --------------------------------------------------------------------------
    def mod_config_path(self) -> Path | None:
        return None if self.game_dir is None else self.game_dir / MOD_CONFIG_RELPATH

    def mod_config(self) -> ModConfigView | None:
        p = self.mod_config_path()
        return None if p is None else ModConfigView.load(p)

    def resolve_token(self, env: Mapping[str, str] | None = None) -> str:
        """The oracle token, or ``NotConfigured`` naming exactly what to set. Never logged."""
        env = os.environ if env is None else env
        raw = env.get(self.token_env)
        if raw:
            tok = raw.strip()
            if not TOKEN_RE.match(tok):
                raise NotConfigured(COMPONENT, f"{self.token_env} must be the 64 lower-case hex chars of oracle.token in config/rsg-practice.json", env_var=self.token_env, doc=DOC)
            return tok
        if self.read_token_from_game_config:
            mc = self.mod_config()
            if mc is not None and mc.token is not None:
                return mc.token
        where = f" (or set {GAME_DIR_ENV} / paths.minecraft_dir to the practice instance so the client reads its config/rsg-practice.json)" if self.game_dir is None else ""
        raise NotConfigured(COMPONENT, f"export {self.token_env} with the practice instance's oracle.token{where}", env_var=self.token_env, doc=DOC)

    def not_running_hint(self) -> str:
        """Why nothing answered: uses the mod config file when the game directory is known."""
        mc = self.mod_config()
        if mc is None:
            if self.game_dir is not None:
                return f"no {MOD_CONFIG_RELPATH} under {self.game_dir}: the rsg-practice mod has never started in that instance"
            return f"nothing listens on {self.host}:{self.port}; start the practice instance with dev_mode and oracle.enabled"
        if not mc.dev_mode:
            return f"{mc.path} has dev_mode=false: set it true and restart the game"
        if not mc.oracle_enabled:
            return f"{mc.path} has oracle.enabled=false: set it true and restart the game"
        if mc.port != self.port:
            return f"{mc.path} configures port {mc.port}, the client uses {self.port}"
        return f"the practice instance is not running, or was started before {mc.path} enabled the oracle (the file is read at startup)"
