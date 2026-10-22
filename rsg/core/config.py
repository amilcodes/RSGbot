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
    # live practice workspace (attempts/, night/, jobs/, operator_log.md, notes.md); persists across reboots,
    # never under /tmp (rsg.live.paths refuses temporary roots). RSG__PATHS__LIVE_DIR overrides it.
    live_dir: Path = PROJECT_ROOT.parent / "live"
    calibration_dir: Path = PROJECT_ROOT / "calibration"
    lessons_dir: Path = PROJECT_ROOT / "data" / "lessons"
    validation_results_dir: Path = PROJECT_ROOT / "data" / "validation_results"
    eval_sink_dir: Path = PROJECT_ROOT / "runs" / "_eval_sink"
    client_jar_path: Path | None = None  # .minecraft/versions/1.16.1/1.16.1.jar (user's own copy)
    launcher_assets_dir: Path | None = None  # launcher assets/ (indexes/, objects/) for sounds.json; None: <jar>/../../../assets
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
    gamma: float = 5.0  # options.txt only: the Brightness slider stops at 1.0 ("Bright")
    entity_distance_scaling: float = 5.0  # "Entity Distance 500%"
    auto_jump: bool = False
    fov_normal: int = 110  # Quake Pro (options.txt ``fov:1.0``); vertical FOV
    fov_alignment: int = 30  # eye alignment / entity-counter sweeps (slider minimum)
    fov_precise: int = 70  # optional: precise aiming and distant-structure scans ("Normal")
    # -- rendering / readability (rsg.core.client_options writes them; settings_check reads them) --
    view_bobbing: bool = False
    graphics: Literal["fast", "fancy", "fabulous"] = "fast"  # fast: no vignette, opaque leaves
    clouds: Literal["off", "fast", "fancy"] = "off"
    mipmap_levels: int = Field(0, ge=0, le=4)
    biome_blend_radius: int = Field(0, ge=0, le=7)
    entity_shadows: bool = False
    particles: Literal["all", "decreased", "minimal"] = "all"  # all: eye trail and portal particles kept
    text_background_opacity: float = Field(1.0, ge=0.0, le=1.0)  # solid box behind chat, subtitles, action bar
    background_for_chat_only: bool = False  # "Text Background: Everywhere"
    chat_opacity: float = Field(1.0, ge=0.0, le=1.0)
    chat_scale: float = Field(1.0, ge=0.0, le=1.0)
    chat_width: float = Field(1.0, ge=0.0, le=1.0)
    chat_line_spacing: float = Field(0.0, ge=0.0, le=1.0)
    attack_indicator: Literal["off", "crosshair", "hotbar"] = "hotbar"  # F3's axis crosshair hides the crosshair indicator
    advanced_tooltips: bool = True  # F3+H (options.txt advancedItemTooltips)
    held_item_tooltips: bool = True
    force_unicode_font: bool = False  # on: an odd GUI scale is bumped to the next even one
    reduced_debug_info: bool = False  # on: F3 hides coordinates
    smooth_camera_unbound: bool = True  # key.smoothCamera unbound (smooth camera makes aiming nonlinear)
    tutorial_step: Literal["none"] = "none"
    gui_scale: int = 2
    window_width: int = 1280
    window_height: int = 720
    fullscreen: bool = False
    raw_input: bool = True
    render_distance: int | None = None  # must be declared by the user (calibration key)
    mouse_sensitivity: float | None = None  # options value; aim gain is calibrated per machine
    max_fps: int | None = Field(None, ge=10, le=260)  # options.txt maxFps; None: not owned (the file's value is kept). Not in the key while None
    pause_on_lost_focus: bool = True
    key_bindings: dict[str, str] = Field(default_factory=dict)  # logical action -> physical key, if non-default

    def calibration_key(self) -> str:
        d = self.model_dump(mode="json")
        for k in KEY_NEUTRAL_WHEN_NONE:
            if d.get(k) is None:
                d.pop(k, None)  # fields added later: a profile that does not declare them keeps its old key
        payload = json.dumps(d, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def render_cost(self) -> dict[str, Any]:
        """The fields that only change rendering cost, not the HUD / GUI geometry or the aim gain
        (:data:`RENDER_COST_FIELDS`)."""
        return {k: getattr(self, k) for k in RENDER_COST_FIELDS}

    def render_sibling(self, **render_cost: Any) -> "ClientSettingsProfile":
        """This profile with other render-cost values (everything perception is keyed by kept)."""
        bad = set(render_cost) - set(RENDER_COST_FIELDS)
        if bad:
            raise ValueError(f"not render-cost fields: {sorted(bad)}")
        return self.model_copy(update=render_cost)

    @classmethod
    def preset(cls, name: str, **overrides: Any) -> "ClientSettingsProfile":
        """A named profile from :data:`CLIENT_PROFILE_PRESETS` (``practice``, ``practice_lean`` or ``ruleset``)."""
        try:
            base = CLIENT_PROFILE_PRESETS[name]
        except KeyError:
            raise ValueError(f"unknown client profile {name!r} (one of {sorted(CLIENT_PROFILE_PRESETS)})") from None
        return base.model_copy(update=overrides) if overrides else base


_MACHINE_WINDOW: dict[str, Any] = {"gui_scale": 3, "window_width": 2880, "window_height": 1744}
"""The 1440x900 pt Retina window (2880x1744 px of game image): GUI scale 3 gives a 960x582 GUI,
15x21 px glyphs with 3 px strokes (about 0.8 px in the 768 px vision frame); scale 2 would leave
the vision model sub-pixel strokes."""

KEY_NEUTRAL_WHEN_NONE: tuple[str, ...] = ("max_fps",)
"""Fields added to :class:`ClientSettingsProfile` after calibration records existed: left out of
:meth:`ClientSettingsProfile.calibration_key` while None, so every older profile keeps its key."""

RENDER_COST_FIELDS: tuple[str, ...] = ("render_distance", "max_fps", "entity_distance_scaling", "particles")
"""Options that change what the client spends on rendering (chunks loaded and meshed, frames per
second, entities and particles drawn) but not the GUI scale, window size, FOV, gamma, fonts or text
backgrounds. Aim gain (counts per degree: mouse sensitivity, OS) and the overlay / HUD-GUI layout
records do not depend on them, so :func:`rsg.runner.calibration_gate.derive_render_variant` copies
a render sibling's records instead of measuring again."""

PRACTICE_LEAN_RENDER: dict[str, Any] = {"render_distance": 8, "max_fps": 60, "entity_distance_scaling": 1.0, "particles": "minimal"}
"""``practice_lean`` (2026-10-07, two practice instances on a 16 GB Mac): what it changes against
``practice`` and why (docs/DECISIONS.md 2026-10-07 16:30 [instances]). Same look otherwise."""

CLIENT_PROFILE_PRESETS: dict[str, ClientSettingsProfile] = {
    # practice / training instance (minecraft-rsg-practice): keeps running when the window loses
    # focus (operator at the Mac), F3+Esc pauses are allowed there
    "practice": ClientSettingsProfile(**_MACHINE_WINDOW, render_distance=12, mouse_sensitivity=0.5, pause_on_lost_focus=False),
    # practice at a lower rendering cost (second instance, parallel A/B): render distance 8, 30 fps,
    # entity distance 100 %, minimal particles; FOV, gamma, GUI scale, text backgrounds, graphics, F3 unchanged
    "practice_lean": ClientSettingsProfile(**_MACHINE_WINDOW, mouse_sensitivity=0.5, pause_on_lost_focus=False, **PRACTICE_LEAN_RENDER),
    # ruleset runs: identical rendering, and the game pauses itself (500 ms) when focus is lost
    "ruleset": ClientSettingsProfile(**_MACHINE_WINDOW, render_distance=12, mouse_sensitivity=0.5, pause_on_lost_focus=True),
}
"""The verified client profiles (options.txt encodings and the writer in
:mod:`rsg.core.client_options`; ``rsg settings apply --profile practice|practice_lean|ruleset``).
``practice`` and ``ruleset`` differ only in ``pause_on_lost_focus``; ``practice_lean`` differs from
``practice`` only in :data:`RENDER_COST_FIELDS`. Each has its own calibration key (aim gain and
HUD/GUI records are stored per key); :mod:`rsg.runner.calibration_gate` copies a render sibling's
records or measures a missing one."""


class LlmArbiterSettings(BaseModel):
    """``models.llm_arbiter``: the LLM skill-picker arbiter (``models.arbiter: llm``, the DEFAULT; rsg.arbiter.llm_arbiter).

    Claude picks the skill at every decision (``consult_on: [every]``) from the text state, the
    current frame (downscaled, ``vision.frame_width``) and the vision spotter's latest targets.
    Pause tier only unless ``allow_realtime`` is set. Every answer is validated against the
    gated OptionSet; an invalid, unparseable, refused or late answer, a provider error and a
    plan usage limit fall back to the coded scheduler (after a usage limit, for the rest of the
    attempt). See docs/ENABLING.md#llm-arbiter.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None  # None: models.strategist_provider (claude_code); anthropic | openai | a provider registered with rsg.arbiter.register_llm_provider
    model: str | None = "claude-sonnet-5-5"  # fast picker; claude-opus-5-5 for the strongest picks; None: the provider's model setting. A claude-* id is ignored for a non-Claude provider
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = "low"  # providers without an effort knob ignore it
    timeout_s: float = Field(30.0, gt=0.0)  # whole model call; the world is paused meanwhile (pause tier)
    consult_on: list[Literal["every", "ambiguous", "after_failure", "alarm"]] = Field(default_factory=lambda: ["every"])
    ambiguity_margin: float = Field(0.5, ge=0.0)  # "ambiguous": runner-up score within this of the coded phase-default pick
    allow_realtime: bool = False  # refuse to build in the realtime tier unless explicitly enabled
    include_frame: bool = True  # attach the current frame (vision.frame_width wide) and the spotter's targets to every pick


class StrategistCadenceSettings(BaseModel):
    """``models.strategist_cadence``: when the strategist thinks (pause tier: with the world paused, between decision cycles).

    Besides the scheduler's events (phase change, deadline, fallback, death, invariant, stall)
    the strategist is asked at every alarm (once per ``alarm_cooldown_s`` per alarm id), after
    every failed skill and every ``every_n_decisions`` arbiter decisions; in the pause tier those
    calls run before the next decision cycle, so the next pick follows the fresh directive. The
    10-30 s period timer runs in the realtime tier, and in the pause tier only with
    ``periodic_in_pause_tier``.
    """

    model_config = ConfigDict(extra="forbid")

    every_n_decisions: int = Field(10, ge=0)  # 0: off (live S1 2026-10-06: 5 plus a 20 s timer made 13 Opus thinks in 14 min)
    on_alarm: bool = True
    on_failure: bool = True  # a skill ended FAILED / UNVERIFIED / UNAVAILABLE
    period_s: float = Field(20.0, ge=10.0, le=30.0)
    periodic_in_pause_tier: bool = False  # the period_s timer also runs in the pause tier (off: events, failures, alarms, deadlines and every_n_decisions only)
    alarm_cooldown_s: float = Field(60.0, ge=0.0, le=600.0)  # one think per alarm episode: the same alarm id within this window asks for no new call
    pause_budget_s: float = Field(100.0, ge=3.0, le=120.0)  # per call inside a think pause (Opus at high effort needs tens of seconds)


class VisionConfig(BaseModel):
    """``vision``: Claude looking at the actual frame (pause tier: the world is frozen while it looks).

    The vision spotter selects targets on the frame (trees, ores, structures, mobs, hazards)
    for the skills to aim at; the LLM skill picker gets the same downscaled frame and the
    spotter's latest targets. Code still executes, gates and verifies every action. On a model
    error, timeout or plan usage limit the skills fall back to their coded scans.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    provider: str | None = None  # None: models.strategist_provider (claude_code)
    model: str = "claude-sonnet-5-5"  # or claude-opus-5-5
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = "low"
    max_calls_per_decision: int = Field(2, ge=0, le=16)
    frame_width: int = Field(768, ge=128, le=2048)  # downscaled width of every frame sent to a model (aspect kept)
    image_format: Literal["jpeg", "png"] = "jpeg"
    jpeg_quality: int = Field(80, ge=30, le=95)
    timeout_s: float = Field(30.0, gt=0.0)
    allow_realtime: bool = False  # the spotter looks while the world keeps running (realtime-tier comparison runs only)


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Claude is the top level by default: the Opus strategist through the user's Claude Code
    # login (Max plan, no API key), the Claude skill picker at every decision and the Claude
    # vision spotter. "coded" / "none" stay available as fallbacks and comparison arms.
    strategist_provider: Literal["anthropic", "openai", "claude_code", "none"] = "claude_code"
    knowledge_mode: Literal["none", "phase_cards"] = "phase_cards"  # none: no strategist (comparison arm)
    strategist_cadence: StrategistCadenceSettings = Field(default_factory=StrategistCadenceSettings)
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    anthropic_api_key_env: str = "ANTHROPIC_API_KEY"
    # claude_code: Claude through the user's Claude Code login (subscription; no API key)
    claude_code_model: str = "claude-opus-5-5"  # or claude-fable-5-1, claude-sonnet-5-5
    claude_code_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    claude_code_cli_path: Path | None = None  # None: `claude` on PATH, else the CLI bundled with claude-agent-sdk
    claude_code_timeout_s: float = Field(90.0, gt=0, le=600)  # per attempt (CLI start-up included)
    claude_code_max_retries: int = Field(1, ge=0, le=5)  # retryable failures before any round was billed
    openai_model: str | None = None  # GPT-6 Astra model id: set by the user once available
    openai_api_key_env: str = "OPENAI_API_KEY"
    openai_base_url: str | None = None
    arbiter: Literal["coded", "jev", "openjev", "random", "llm"] = "llm"  # coded: the fallback and the comparison arm
    llm_arbiter: LlmArbiterSettings = Field(default_factory=LlmArbiterSettings)  # used only with arbiter: llm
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
    vision: VisionConfig = Field(default_factory=VisionConfig)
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
            # RSG__COMMANDER__* belongs to the commander's own loader (rsg.commander.config.load_config); read here it
            # was an unknown section and every live run refused to start (2026-10-22)
            if not k.startswith("RSG__") or k.startswith("RSG__COMMANDER__"):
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
        component="strategist.claude_code",
        config_key="models.claude_code_model",
        env_var=None,
        check="claude-agent-sdk importable, `claude` CLI found, `claude auth status` reports loggedIn (no model call)",
        blocks="the DEFAULT Claude top level (Claude Code subscription strategist, skill picker and vision spotter); without it the coded scheduler and scripted fallbacks run alone",
        anchor="claude-code",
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
        component="arbiter.llm",
        config_key="models.arbiter",
        env_var=None,
        check="models.arbiter: llm (default); the provider (models.llm_arbiter.provider, default models.strategist_provider) builds; pause tier (or allow_realtime)",
        blocks="LlmArbiter, the default skill picker (the CodedScheduler is its fallback and the comparison arm)",
        anchor="llm-arbiter",
    ),
    EnableItem(
        component="vision.spotter",
        config_key="vision.model",
        env_var=None,
        check="vision.enabled; the provider (vision.provider, default models.strategist_provider) builds and accepts images",
        blocks="Claude looking at the frame: spotter targets for the skills and the frame in every skill pick (skills fall back to coded scans)",
        anchor="vision",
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
