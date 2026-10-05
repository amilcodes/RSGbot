"""Settings: one typed configuration for every module, loaded from rsg.yaml + environment.

* Secrets (API keys, RCON password) are NEVER stored in rsg.yaml; only the NAME of the
  environment variable is configured (``*_env`` fields). Loading a YAML file containing
  a key-like value raises.
* Anything an integration needs that is unset raises ``NotConfigured`` through
  :meth:`Settings.require` / :meth:`Settings.secret`, naming the config key, the env var
  and docs/ENABLING.md. ``rsg doctor`` (runner) walks :data:`ENABLEMENT`.
* Environment overrides: ``RSG__SECTION__FIELD=value`` (YAML-parsed), e.g.
  ``RSG__PATHS__CLIENT_JAR_PATH=/path/to/1.16.1.jar``. ``RSG_CONFIG`` selects the file.
* Mojang assets are never vendored: the font atlas, item textures, en_us.json and the
  1.16.1 data pack (loot tables, recipes) are read at run time from
  ``paths.client_jar_path`` (rsg.core.assets.JarAssetSource).
"""

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .clock import PauseVariant
from .errors import NotConfigured
from .latency import LatencyBudgets
from .ruleset import CalculatorMode, ResetRegime, TimingTier

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SECRET_MARKERS = ("api_key", "password", "secret", "token")


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_root: Path = PROJECT_ROOT
    data_dir: Path = PROJECT_ROOT / "data"
    runs_dir: Path = PROJECT_ROOT / "runs"
    calibration_dir: Path = PROJECT_ROOT / "calibration"
    lessons_dir: Path = PROJECT_ROOT / "data" / "lessons"
    validation_results_dir: Path = PROJECT_ROOT / "data" / "validation_results"
    eval_sink_dir: Path = PROJECT_ROOT / "runs" / "_eval_sink"
    client_jar_path: Path | None = None  # .minecraft/versions/1.16.1/1.16.1.jar (user's own copy)
    minecraft_dir: Path | None = None  # game directory of the 1.16.1 instance (forbidden to the agent at run time)
    extra_forbidden_dirs: list[Path] = Field(default_factory=list)  # server worlds, MultiMC instance dirs ...
    mc_data_dir: Path | None = None  # PrismarineJS minecraft-data checkout (MIT), optional cross-check
    mcmeta_dir: Path | None = None  # misode mcmeta 1.16.1-data checkout, optional

    def saves_dir(self) -> Path | None:
        return None if self.minecraft_dir is None else self.minecraft_dir / "saves"

    def logs_dir(self) -> Path | None:
        return None if self.minecraft_dir is None else self.minecraft_dir / "logs"

    def forbidden_runtime_roots(self) -> list[Path]:
        roots = [p for p in [self.minecraft_dir, *self.extra_forbidden_dirs, self.eval_sink_dir] if p is not None]
        return roots


class ClientSettingsProfile(BaseModel):
    """Client settings the shell verifies THROUGH PIXELS (options screens) before world load.

    They change perception thresholds (calibration is keyed by them). Runner practice:
    F3 open, subtitles on, gamma 5.0, entity distance 500%, auto-jump off; FOV 30 for
    eye alignment and entity-counter sweeps.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    game_version: str = "1.16.1"
    language: str = "en_us"  # perception reads English text
    difficulty: Literal["easy"] = "easy"
    f3_open: bool = True
    subtitles: bool = True
    gamma: float = 5.0
    entity_distance_scaling: float = 5.0  # "Entity Distance 500%"
    auto_jump: bool = False
    fov_normal: int = 70
    fov_alignment: int = 30
    gui_scale: int = 2
    window_width: int = 1280
    window_height: int = 720
    fullscreen: bool = False
    raw_input: bool = True
    render_distance: int | None = None  # must be declared by the user (calibration key)
    mouse_sensitivity: float | None = None  # options value; aim gain is calibrated per machine
    pause_on_lost_focus: bool = True
    key_bindings: dict[str, str] = Field(default_factory=dict)  # logical action -> physical key, if non-default

    def calibration_key(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategist_provider: Literal["anthropic", "openai", "none"] = "anthropic"
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    anthropic_api_key_env: str = "ANTHROPIC_API_KEY"
    openai_model: str | None = None  # GPT-6 Astra model id: set by the user once available
    openai_api_key_env: str = "OPENAI_API_KEY"
    openai_base_url: str | None = None
    arbiter: Literal["coded", "jev", "openjev", "random"] = "coded"
    jev_endpoint: str | None = None  # TypeSafe hosted Jev
    jev_model: str | None = None
    jev_api_key_env: str = "TYPESAFE_API_KEY"
    openjev_base_url: str | None = None  # self-hosted DiffusionGemma-as-Jev server
    openjev_model: str | None = None
    vpt_weights_path: Path | None = None  # OpenAI VPT foundation weights (MIT) for Track B
    policy_weights_path: Path | None = None  # our fine-tuned realtime policy (Track B)
    idm_weights_path: Path | None = None  # inverse dynamics model (Track B)
    detector_weights_path: Path | None = None  # trained detector (Track A and B)
    detector_class_map_path: Path | None = None
    detector_runtime: Literal["onnx", "torch"] = "onnx"


class BridgeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_executable: str = "node"
    bridge_dir: Path = PROJECT_ROOT / "bridge" / "mineflayer"
    bridge_host: str = "127.0.0.1"
    bridge_port: int = 8765
    server_host: str = "127.0.0.1"
    server_port: int = 25565
    server_jar_path: Path | None = None  # local 1.16.1 server jar (user-supplied; EULA accepted by the user)
    server_dir: Path | None = None
    rcon_host: str = "127.0.0.1"
    rcon_port: int = 25575
    rcon_password_env: str = "RSG_RCON_PASSWORD"  # VALIDATION / TEACHER / EVALUATOR only
    bot_username: str = "rsg_agent"
    mirror_client: bool = False  # hybrid ladder: a real client spectating/mirroring the bot


class EvalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speedrunigt_records_dir: Path | None = None
    state_output_path: Path | None = None
    atum_enabled: bool = False
    video_dir: Path | None = None
    obs_websocket_url: str | None = None
    campaign_size: int = 100


class AudioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    device: str | None = None


class InputConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_title_regex: str = r"^Minecraft\*? 1\.16\.1"
    kill_switch_hotkey: str = "<ctrl>+<alt>+<shift>+k"
    require_focus: bool = True
    max_key_hold_s: float = 10.0


class RunConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timing_tier: TimingTier = TimingTier.PAUSE
    reset_regime: ResetRegime = ResetRegime.NO_RESET
    calculator_mode: CalculatorMode = CalculatorMode.STRICT_PIXEL
    igt_cap_minutes_pause: float = 90.0
    igt_cap_minutes_realtime: float = 60.0
    preferred_pause_variant: PauseVariant = PauseVariant.ESC_MENU


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: PathsConfig = Field(default_factory=PathsConfig)
    client: ClientSettingsProfile = Field(default_factory=ClientSettingsProfile)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    bridge: BridgeConfig = Field(default_factory=BridgeConfig)
    eval: EvalConfig = Field(default_factory=EvalConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    input: InputConfig = Field(default_factory=InputConfig)
    run: RunConfig = Field(default_factory=RunConfig)
    latency: LatencyBudgets = Field(default_factory=LatencyBudgets)

    # -- loading --------------------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path | str | None = None, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        data: dict[str, Any] = {}
        cfg = Path(path) if path else (Path(env["RSG_CONFIG"]) if env.get("RSG_CONFIG") else PROJECT_ROOT / "rsg.yaml")
        if cfg.exists():
            data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
            _refuse_secrets(data)
        for k, v in env.items():
            if not k.startswith("RSG__"):
                continue
            parts = [p.lower() for p in k[len("RSG__") :].split("__")]
            cur = data
            for p in parts[:-1]:
                cur = cur.setdefault(p, {})
            cur[parts[-1]] = yaml.safe_load(v)
        return cls.model_validate(data)

    def config_hash(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()

    # -- enablement -----------------------------------------------------------------------------
    def get(self, dotted: str) -> Any:
        cur: Any = self
        for part in dotted.split("."):
            cur = getattr(cur, part)
        return cur

    def require(self, dotted: str, *, component: str, what: str | None = None) -> Any:
        v = self.get(dotted)
        if v is None or (isinstance(v, str) and not v):
            env = "RSG__" + "__".join(p.upper() for p in dotted.split("."))
            raise NotConfigured(component, what or f"set {dotted}", env_var=env, config_key=dotted)
        if isinstance(v, Path) and not v.exists():
            raise NotConfigured(component, f"{dotted} points to a missing path: {v}", config_key=dotted)
        return v

    def secret(self, env_name: str, *, component: str, env: Mapping[str, str] | None = None) -> str:
        env = os.environ if env is None else env
        val = env.get(env_name)
        if not val:
            raise NotConfigured(component, f"export {env_name}", env_var=env_name)
        return val


def _refuse_secrets(data: Any, path: str = "") -> None:
    if isinstance(data, dict):
        for k, v in data.items():
            key = str(k).lower()
            here = f"{path}.{key}" if path else key
            if any(m in key for m in SECRET_MARKERS) and not key.endswith("_env") and v not in (None, ""):
                raise ValueError(f"rsg.yaml must not contain secrets ({here}); configure the env var name instead")
            _refuse_secrets(v, here)


class EnableItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    component: str
    config_key: str | None
    env_var: str | None
    check: str  # what `rsg doctor` verifies
    blocks: str  # what raises NotConfigured until it is set
    anchor: str  # docs/ENABLING.md section


ENABLEMENT: tuple[EnableItem, ...] = (
    EnableItem(
        component="assets.client_jar",
        config_key="paths.client_jar_path",
        env_var="RSG__PATHS__CLIENT_JAR_PATH",
        check="jar exists, contains version.json with id 1.16.1, font/ascii.png, lang/en_us.json",
        blocks="all pixel perception (font atlas, item icons, subtitle strings), loot-table calculators from jar data",
        anchor="client-jar",
    ),
    EnableItem(
        component="guards.game_dir",
        config_key="paths.minecraft_dir",
        env_var="RSG__PATHS__MINECRAFT_DIR",
        check="directory exists (it becomes a forbidden root for the agent process)",
        blocks="any ruleset run (process guards refuse to start without it)",
        anchor="game-directory",
    ),
    EnableItem(
        component="shell.os_permissions",
        config_key=None,
        env_var=None,
        check="macOS Screen Recording + Accessibility granted to the terminal/python; a test capture and a no-op key event succeed",
        blocks="PixelBody capture and input",
        anchor="os-permissions",
    ),
    EnableItem(
        component="strategist.anthropic",
        config_key="models.anthropic_model",
        env_var="ANTHROPIC_API_KEY",
        check="key present; a 1-token count_tokens call succeeds",
        blocks="Anthropic strategist (supervisor runs scripted fallbacks only)",
        anchor="anthropic",
    ),
    EnableItem(
        component="strategist.openai",
        config_key="models.openai_model",
        env_var="OPENAI_API_KEY",
        check="model id set (GPT-6 Astra) and key present",
        blocks="OpenAI/Astra strategist",
        anchor="openai-astra",
    ),
    EnableItem(
        component="arbiter.jev",
        config_key="models.jev_endpoint",
        env_var="TYPESAFE_API_KEY",
        check="endpoint + key; one typed-question request round-trips under 500 ms",
        blocks="JevArbiter (CodedScheduler stays default)",
        anchor="typesafe-jev",
    ),
    EnableItem(
        component="arbiter.openjev",
        config_key="models.openjev_base_url",
        env_var=None,
        check="server health endpoint answers; one decision under 250 ms",
        blocks="OpenJevArbiter",
        anchor="openjev",
    ),
    EnableItem(
        component="perception.detector",
        config_key="models.detector_weights_path",
        env_var="RSG__MODELS__DETECTOR_WEIGHTS_PATH",
        check="weights + class map load in onnxruntime/torch (installed separately); a dummy frame infers",
        blocks="learned detections (classical CV detectors still run)",
        anchor="detector",
    ),
    EnableItem(
        component="motor.policy",
        config_key="models.policy_weights_path",
        env_var="RSG__MODELS__POLICY_WEIGHTS_PATH",
        check="torch installed; weights load; one forward pass under 40 ms",
        blocks="realtime-tier learned motor policy (Track B)",
        anchor="vpt-policy",
    ),
    EnableItem(
        component="bridge.mineflayer",
        config_key="bridge.bridge_dir",
        env_var=None,
        check="node >= 18, npm install done in bridge/mineflayer, bridge handshake succeeds",
        blocks="StateBody, HybridBody, teacher, validation harness",
        anchor="mineflayer-bridge",
    ),
    EnableItem(
        component="bridge.server",
        config_key="bridge.server_jar_path",
        env_var="RSG_RCON_PASSWORD",
        check="local 1.16.1 server jar present, eula accepted by the user, online-mode=false, RCON reachable",
        blocks="rehearsal, teacher data, validation world",
        anchor="local-server",
    ),
    EnableItem(
        component="eval.mods",
        config_key="eval.speedrunigt_records_dir",
        env_var=None,
        check="SpeedRunIGT record dir and State Output file configured (read by the evaluator only)",
        blocks="official IGT and live world-state in the evaluator (agent IGT estimate still reported)",
        anchor="evaluator-mods",
    ),
    EnableItem(
        component="audio.capture",
        config_key="audio.device",
        env_var=None,
        check="audio device opens and yields samples",
        blocks="optional audio channel",
        anchor="audio",
    ),
)
