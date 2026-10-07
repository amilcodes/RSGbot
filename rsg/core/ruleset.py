"""Run modes, process roles, the declared ruleset and capability tokens.

This module is the single source of truth for the privileged boundary.

* A process has exactly one :class:`Ruleset`, installed at start with
  :func:`install_ruleset` and immutable afterwards (frozen model; a second install with
  different values raises).
* Channels (:class:`Channel`) are granted per ``(RunMode, ProcessRole)`` pair by
  :data:`GRANTS`. In a ruleset run the AGENT role is granted only human-analogous
  channels: rendered frames, optional game audio, OS keyboard/mouse input, the client's
  own static assets, version-pinned static game data, plus its own infrastructure (LLM
  API, model weights, calibration, lessons, its run log). F3+C clipboard is granted only
  when the declared calculator mode is F3C_CLIPBOARD.
* Every privileged adapter (Mineflayer bridge, world-file/NBT reader, RCON, State Output
  reader, SpeedRunIGT record reader, synchronous stepping, teacher labels ...) subclasses
  :class:`PrivilegedAdapter` and must be constructed with a :class:`CapabilityToken`
  minted by :meth:`Ruleset.require`, which raises ``PrivilegedChannelForbidden`` outside
  the grant. Tokens minted from a ruleset other than the installed one are rejected.
* Data-level enforcement: :func:`provenance_allowed` tells the WorldView which reading
  provenances are legal in the mode; :func:`evidence_allowed` tells the outcome / ledger /
  milestone code which provenances count as observational evidence.
* Process-level enforcement (import and filesystem guards) lives in rsg.core.guards.

Run-mode vocabulary (two reviewers proposed overlapping enums; this is the merge):

    RULESET_PAUSE      declared ruleset run, pause tier (IGT, legal pauses to think)
    RULESET_REALTIME   declared ruleset run, realtime tier (no thinking pauses)
    REHEARSAL          upper stack over StateBody/HybridBody (LOS-filtered) on fresh seeds
    TEACHER            privileged teacher generating labelled data
    TRAINING           learning; the only mode where synchronous stepping is granted
    VALIDATION         validation world, commands allowed (fact scenarios, set pieces, drills)
    EVAL_POSTRUN       evaluator after the run terminated: world files, seed, verify-run
    OFFLINE_SIM        SimBody runs, unit tests, calculators, offline lesson review
"""

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import CapabilityError, PrivilegedChannelForbidden, RulesetViolation
from .provenance import DERIVED_PROVENANCES, PIXEL_PROVENANCES, Provenance
from .version import GAME_VERSION, RETIME_THRESHOLD_MINUTES


class RunMode(StrEnum):
    RULESET_PAUSE = "ruleset_pause"
    RULESET_REALTIME = "ruleset_realtime"
    REHEARSAL = "rehearsal"
    TEACHER = "teacher"
    TRAINING = "training"
    VALIDATION = "validation"
    EVAL_POSTRUN = "eval_postrun"
    OFFLINE_SIM = "offline_sim"

    @property
    def is_ruleset(self) -> bool:
        return self in (RunMode.RULESET_PAUSE, RunMode.RULESET_REALTIME)


class ProcessRole(StrEnum):
    AGENT = "agent"  # the acting agent (perception -> decisions -> input)
    EVALUATOR = "evaluator"  # scoring process; never a handle into agent memory during a run
    TEACHER = "teacher"  # privileged teacher (state-based agent with full information)
    VALIDATOR = "validator"  # validation-world harness (commands allowed)
    TRAINER = "trainer"  # training jobs
    REVIEWER = "reviewer"  # offline log review, lesson promotion, fact import
    TEST = "test"  # unit tests


class TimingTier(StrEnum):
    PAUSE = "pause"  # default: in-game time, legal pauses (Esc / F3+Esc) while thinking
    REALTIME = "realtime"  # no thinking pauses: the Manifold / sub-10 comparison tier


class ResetRegime(StrEnum):
    NO_RESET = "no_reset"  # headline: first world played to the credits, unfiltered seeds
    PIXEL_SEED_SELECTION = "pixel_seed_selection"  # resets only from the agent's own pixels; all discards reported


class CalculatorMode(StrEnum):
    STRICT_PIXEL = "strict_pixel"  # default: yaw/position read off the F3 overlay, triangulation in our code
    F3C_CLIPBOARD = "f3c_clipboard"  # declared human-parity option: F3+C clipboard into our calculator


class Difficulty(StrEnum):
    PEACEFUL = "peaceful"
    EASY = "easy"
    NORMAL = "normal"
    HARD = "hard"


class Channel(StrEnum):
    # ---- human-analogous (AGENT may hold these in a ruleset run) ----
    FRAME = "frame"  # rendered frames of the real client (incl. F3, pie chart, hitboxes, HUD, GUIs)
    AUDIO = "audio"  # game audio
    INPUT_OS = "input_os"  # OS-level keyboard/mouse events into the real client window
    CLIPBOARD_F3C = "clipboard_f3c"  # F3+C clipboard text (only with CalculatorMode.F3C_CLIPBOARD)
    CLIENT_ASSETS = "client_assets"  # the user's own 1.16.1 client jar (font atlas, item textures)
    STATIC_GAME_DATA = "static_game_data"  # version-pinned facts / loot tables / recipes (no world state)
    CALIBRATION = "calibration"  # per-machine perception calibration store
    LLM_API = "llm_api"  # strategist / arbiter model endpoints
    MODEL_WEIGHTS = "model_weights"  # detector / policy weights
    LESSONS_READ = "lessons_read"  # offline-reviewed lessons (confirmed/promoted only)
    LESSON_CANDIDATE_WRITE = "lesson_candidate_write"  # run loop may only write candidates (expire at run end)
    RUN_LOG_WRITE = "run_log_write"  # the agent's own event log / recordings
    # ---- privileged (never AGENT in a ruleset run) ----
    INPUT_PROTOCOL = "input_protocol"  # Mineflayer / protocol-level actions
    MINEFLAYER_STATE_LOS = "mineflayer_state_los"  # line-of-sight-filtered state (rehearsal student)
    MINEFLAYER_STATE_FULL = "mineflayer_state_full"  # unfiltered state (teacher, trackers, validation)
    SIM_STATE = "sim_state"  # SimBody internals
    WORLD_FILES = "world_files"  # saves/, level.dat, region files
    LOG_FILES = "log_files"  # latest.log etc.
    RCON = "rcon"
    COMMANDS = "commands"
    STATE_OUTPUT = "state_output"  # State Output mod file (evaluator)
    SPEEDRUN_IGT_RECORD = "speedrun_igt_record"  # SpeedRunIGT record.json (evaluator)
    SEED = "seed"
    SYNC_STEPPING = "sync_stepping"  # MCio-style tick stepping: TRAINING only
    INPUT_MOD = "input_mod"  # keyboard/mouse delivered through the practice mod (background input): TRAINING / VALIDATION only
    FRAME_MOD = "frame_mod"  # rendered frames read inside the client by the practice mod (background capture): TRAINING / VALIDATION only
    TEACHER_LABELS = "teacher_labels"
    VIDEO_RECORD = "video_record"  # screen recording for verification (evaluator)
    RUN_LOG_READ = "run_log_read"  # reading an agent's logs (post-run evaluator, reviewer, trainer)
    RESULT_SINK_WRITE = "result_sink_write"  # evaluator's write-only result sink
    LESSON_PROMOTE = "lesson_promote"  # offline reviewer only
    FACT_WRITE = "fact_write"  # data importer / validation results only


HUMAN_ANALOGOUS: frozenset[Channel] = frozenset(
    {
        Channel.FRAME,
        Channel.AUDIO,
        Channel.INPUT_OS,
        Channel.CLIENT_ASSETS,
        Channel.STATIC_GAME_DATA,
        Channel.CALIBRATION,
        Channel.LLM_API,
        Channel.MODEL_WEIGHTS,
        Channel.LESSONS_READ,
        Channel.LESSON_CANDIDATE_WRITE,
        Channel.RUN_LOG_WRITE,
    }
)

_EVALUATOR_DURING_RUN = frozenset(
    {
        Channel.STATE_OUTPUT,
        Channel.SPEEDRUN_IGT_RECORD,
        Channel.VIDEO_RECORD,
        Channel.RESULT_SINK_WRITE,
        Channel.STATIC_GAME_DATA,
    }
)

_ALL = frozenset(Channel)

GRANTS: dict[tuple[RunMode, ProcessRole], frozenset[Channel]] = {
    # Ruleset runs ------------------------------------------------------------------
    (RunMode.RULESET_PAUSE, ProcessRole.AGENT): HUMAN_ANALOGOUS,
    (RunMode.RULESET_REALTIME, ProcessRole.AGENT): HUMAN_ANALOGOUS,
    # The evaluator runs in a separate OS process, writes to a write-only sink and has
    # no handle into agent memory, prompts or logs until the run has terminated.
    (RunMode.RULESET_PAUSE, ProcessRole.EVALUATOR): _EVALUATOR_DURING_RUN,
    (RunMode.RULESET_REALTIME, ProcessRole.EVALUATOR): _EVALUATOR_DURING_RUN,
    (RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR): frozenset(
        {
            Channel.WORLD_FILES,
            Channel.LOG_FILES,
            Channel.STATE_OUTPUT,
            Channel.SPEEDRUN_IGT_RECORD,
            Channel.SEED,
            Channel.VIDEO_RECORD,
            Channel.RUN_LOG_READ,
            Channel.RESULT_SINK_WRITE,
            Channel.STATIC_GAME_DATA,
            Channel.CLIENT_ASSETS,
        }
    ),
    # Rehearsal (stage one / stage two of the build plan) ---------------------------
    (RunMode.REHEARSAL, ProcessRole.AGENT): frozenset(
        {
            Channel.MINEFLAYER_STATE_LOS,
            Channel.INPUT_PROTOCOL,
            Channel.FRAME,  # hybrid ladder: pixel channels from a mirror client
            Channel.CLIENT_ASSETS,
            Channel.STATIC_GAME_DATA,
            Channel.CALIBRATION,
            Channel.LLM_API,
            Channel.MODEL_WEIGHTS,
            Channel.LESSONS_READ,
            Channel.LESSON_CANDIDATE_WRITE,
            Channel.RUN_LOG_WRITE,
        }
    ),
    (RunMode.REHEARSAL, ProcessRole.EVALUATOR): _EVALUATOR_DURING_RUN
    | frozenset({Channel.MINEFLAYER_STATE_FULL, Channel.RCON}),
    # Teacher / training / validation ------------------------------------------------
    (RunMode.TEACHER, ProcessRole.TEACHER): frozenset(
        {
            Channel.MINEFLAYER_STATE_FULL,
            Channel.MINEFLAYER_STATE_LOS,
            Channel.INPUT_PROTOCOL,
            Channel.FRAME,
            Channel.TEACHER_LABELS,
            Channel.RCON,
            Channel.COMMANDS,
            Channel.WORLD_FILES,
            Channel.STATIC_GAME_DATA,
            Channel.CLIENT_ASSETS,
            Channel.CALIBRATION,
            Channel.MODEL_WEIGHTS,
            Channel.LLM_API,
            Channel.RUN_LOG_WRITE,
            Channel.RUN_LOG_READ,
            Channel.VIDEO_RECORD,
        }
    ),
    (RunMode.TRAINING, ProcessRole.TRAINER): _ALL
    - {Channel.LESSON_PROMOTE, Channel.FACT_WRITE, Channel.CLIPBOARD_F3C},
    (RunMode.VALIDATION, ProcessRole.VALIDATOR): frozenset(
        {
            Channel.COMMANDS,
            Channel.RCON,
            Channel.WORLD_FILES,
            Channel.LOG_FILES,
            Channel.MINEFLAYER_STATE_FULL,
            Channel.MINEFLAYER_STATE_LOS,
            Channel.INPUT_PROTOCOL,
            Channel.INPUT_OS,
            # Background input through the practice mod (rsg.shell.mod_input): live practice segments
            # keep playing while the operator uses the Mac. Attempts record input_path "mod".
            Channel.INPUT_MOD,
            # ... and the frames the mod reads inside the client (rsg.shell.mod_frames): a fully covered
            # window's own image goes stale, the mod's copy of its framebuffer does not. capture_path "mod".
            Channel.FRAME_MOD,
            Channel.FRAME,
            Channel.AUDIO,
            Channel.CLIENT_ASSETS,
            Channel.STATIC_GAME_DATA,
            Channel.CALIBRATION,
            Channel.MODEL_WEIGHTS,
            # Live practice segments (rsg.live) run the agent's full stack in this role: Claude is
            # the default strategist, skill picker and vision spotter, so the model endpoint must be
            # granted here too (it is human-analogous; the pixel-only audit still guards what the
            # agent, and so the model, ever sees). Without it every model role was silently coded.
            Channel.LLM_API,
            Channel.FACT_WRITE,
            Channel.RUN_LOG_WRITE,
            Channel.RUN_LOG_READ,
            Channel.SEED,
            Channel.VIDEO_RECORD,
        }
    ),
    # Offline ------------------------------------------------------------------------
    (RunMode.OFFLINE_SIM, ProcessRole.AGENT): frozenset(
        {
            Channel.SIM_STATE,
            Channel.STATIC_GAME_DATA,
            Channel.CLIENT_ASSETS,
            Channel.CALIBRATION,
            Channel.LLM_API,
            Channel.MODEL_WEIGHTS,
            Channel.LESSONS_READ,
            Channel.LESSON_CANDIDATE_WRITE,
            Channel.RUN_LOG_WRITE,
        }
    ),
    (RunMode.OFFLINE_SIM, ProcessRole.EVALUATOR): frozenset(
        {
            Channel.SIM_STATE,
            Channel.RUN_LOG_READ,
            Channel.RESULT_SINK_WRITE,
            Channel.STATIC_GAME_DATA,
        }
    ),
    (RunMode.OFFLINE_SIM, ProcessRole.REVIEWER): frozenset(
        {
            Channel.RUN_LOG_READ,
            Channel.LESSONS_READ,
            Channel.LESSON_PROMOTE,
            Channel.FACT_WRITE,
            Channel.STATIC_GAME_DATA,
            Channel.CLIENT_ASSETS,
            Channel.LLM_API,
        }
    ),
    (RunMode.OFFLINE_SIM, ProcessRole.TEST): frozenset(
        {
            Channel.SIM_STATE,
            Channel.STATIC_GAME_DATA,
            Channel.CLIENT_ASSETS,
            Channel.CALIBRATION,
            Channel.LLM_API,
            Channel.MODEL_WEIGHTS,
            Channel.LESSONS_READ,
            Channel.LESSON_CANDIDATE_WRITE,
            Channel.RUN_LOG_WRITE,
            Channel.RUN_LOG_READ,
        }
    ),
}


def granted_channels(
    mode: RunMode, role: ProcessRole, calculator_mode: "CalculatorMode" = CalculatorMode.STRICT_PIXEL
) -> frozenset[Channel]:
    """Channels granted to ``role`` in ``mode``. Unknown pairs are not allowed at all."""
    try:
        base = GRANTS[(mode, role)]
    except KeyError as exc:
        raise RulesetViolation(f"role {role.value!r} may not run in mode {mode.value!r}") from exc
    if mode.is_ruleset and role is ProcessRole.AGENT and calculator_mode is CalculatorMode.F3C_CLIPBOARD:
        base = base | {Channel.CLIPBOARD_F3C}
    return base


# --- provenance acceptance -------------------------------------------------------------------

_WORLDVIEW_PROVENANCE: dict[RunMode, frozenset[Provenance]] = {
    RunMode.RULESET_PAUSE: PIXEL_PROVENANCES | DERIVED_PROVENANCES,
    RunMode.RULESET_REALTIME: PIXEL_PROVENANCES | DERIVED_PROVENANCES,
    RunMode.REHEARSAL: PIXEL_PROVENANCES | DERIVED_PROVENANCES | {Provenance.STATE_LOS},
    RunMode.OFFLINE_SIM: PIXEL_PROVENANCES | DERIVED_PROVENANCES | {Provenance.SIM},
    RunMode.TEACHER: frozenset(Provenance),
    RunMode.TRAINING: frozenset(Provenance),
    RunMode.VALIDATION: frozenset(Provenance),
    RunMode.EVAL_POSTRUN: frozenset(Provenance),
}

_EVIDENCE_PROVENANCE: dict[RunMode, frozenset[Provenance]] = {
    RunMode.RULESET_PAUSE: PIXEL_PROVENANCES,
    RunMode.RULESET_REALTIME: PIXEL_PROVENANCES,
    RunMode.REHEARSAL: PIXEL_PROVENANCES | {Provenance.STATE_LOS},
    RunMode.OFFLINE_SIM: PIXEL_PROVENANCES | {Provenance.SIM},
    RunMode.TEACHER: frozenset(Provenance) - DERIVED_PROVENANCES,
    RunMode.TRAINING: frozenset(Provenance) - DERIVED_PROVENANCES,
    RunMode.VALIDATION: frozenset(Provenance) - DERIVED_PROVENANCES,
    RunMode.EVAL_POSTRUN: frozenset(Provenance) - DERIVED_PROVENANCES,
}


def provenance_allowed(mode: RunMode, provenance: Provenance) -> bool:
    """May a WorldView field with this provenance exist in this mode?"""
    return provenance in _WORLDVIEW_PROVENANCE[mode]


def evidence_allowed(mode: RunMode, provenance: Provenance) -> bool:
    """Does a reading with this provenance count as observational evidence in this mode?"""
    return provenance in _EVIDENCE_PROVENANCE[mode]


# --- capability tokens -----------------------------------------------------------------------

_TOKEN_KEY = object()


@dataclass(frozen=True)
class CapabilityToken:
    """Proof that the installed ruleset granted ``channel`` to this process.

    Minted only by :meth:`Ruleset.require`. Constructing one directly raises.
    """

    channel: Channel
    ruleset_hash: str
    mode: RunMode
    role: ProcessRole
    _key: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._key is not _TOKEN_KEY:
            raise CapabilityError("capability tokens are minted only by Ruleset.require()")


def verify_token(token: object, channel: Channel) -> CapabilityToken:
    """Check a token for ``channel`` against the installed ruleset (if any)."""
    if not isinstance(token, CapabilityToken):
        raise CapabilityError(f"a CapabilityToken for {channel.value!r} is required")
    if token.channel is not channel:
        raise CapabilityError(f"token is for {token.channel.value!r}, not {channel.value!r}")
    active = active_ruleset()
    if active is not None:
        if token.ruleset_hash != active.ruleset_hash():
            raise CapabilityError("token was minted for a ruleset other than the installed one")
        if not active.allows(channel):
            raise PrivilegedChannelForbidden(
                f"channel {channel.value!r} is not granted to {active.role.value} in {active.mode.value}"
            )
    return token


class PrivilegedAdapter:
    """Base class for every adapter that touches a privileged (non-human) channel.

    Subclasses declare ``REQUIRED_CHANNELS`` and call ``super().__init__(*tokens)`` first
    thing in their constructor. Example::

        class StateBridgeClient(PrivilegedAdapter):
            REQUIRED_CHANNELS = (Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL)

            def __init__(self, *tokens, url):
                super().__init__(*tokens)
                ...

    Constructed in a ruleset run, ``Ruleset.require`` already raises before a token
    exists; a token from another ruleset fails :func:`verify_token`.
    """

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = ()

    def __init__(self, *tokens: CapabilityToken) -> None:
        if not self.REQUIRED_CHANNELS:
            raise CapabilityError(f"{type(self).__name__} must declare REQUIRED_CHANNELS")
        by_channel = {t.channel: t for t in tokens if isinstance(t, CapabilityToken)}
        for ch in self.REQUIRED_CHANNELS:
            if ch not in by_channel:
                raise CapabilityError(f"{type(self).__name__} requires a token for {ch.value!r}")
            verify_token(by_channel[ch], ch)
        self._capability_tokens = tuple(by_channel[ch] for ch in self.REQUIRED_CHANNELS)


# --- the ruleset -----------------------------------------------------------------------------

DECLARED_BANS: tuple[str, ...] = (
    "No console commands or cheats; no Open to LAN.",
    "No save-and-quit; no file-driven or automatic resets.",
    "No tick-rate changes or game-time manipulation; the pause menu is the only stop (pause tier only).",
    "No reading of world, save, log or mod-state files by the agent at run time; no mods that expose game state to the agent.",
    "No seed knowledge, seed display or seed inference; blank seed box and default world generation.",
    "One key or button event per game input; no in-run macros that trigger several game inputs.",
    "Easy difficulty; Peaceful and keepInventory are not used.",
    "The agent perceives only rendered frames (F3 overlay, Shift+F3 pie chart, F3+B hitboxes, subtitles, chat and action bar, boss bar, HUD, GUIs) and optionally game audio.",
    "No x-ray, no loaded-chunk scans, no server-side sensors, no human help during the run.",
)


class Ruleset(BaseModel):
    """The declared ruleset of one process. Frozen; hashed into every run manifest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: RunMode
    role: ProcessRole
    timing_tier: TimingTier
    reset_regime: ResetRegime = ResetRegime.NO_RESET
    calculator_mode: CalculatorMode = CalculatorMode.STRICT_PIXEL
    difficulty: Difficulty = Difficulty.EASY
    game_version: str = GAME_VERSION
    igt_cap_minutes: float = Field(gt=0)
    retime_threshold_minutes: float = RETIME_THRESHOLD_MINUTES
    run_id: str = "unassigned"

    @model_validator(mode="after")
    def _check(self) -> "Ruleset":
        if self.game_version != GAME_VERSION:
            raise ValueError(f"only Minecraft {GAME_VERSION} is supported, got {self.game_version}")
        if self.mode is RunMode.RULESET_PAUSE and self.timing_tier is not TimingTier.PAUSE:
            raise ValueError("RULESET_PAUSE requires timing_tier=pause")
        if self.mode is RunMode.RULESET_REALTIME and self.timing_tier is not TimingTier.REALTIME:
            raise ValueError("RULESET_REALTIME requires timing_tier=realtime")
        if self.mode.is_ruleset and self.difficulty is not Difficulty.EASY:
            raise ValueError("the declared ruleset is played on Easy")
        if (self.mode, self.role) not in GRANTS:
            raise ValueError(f"role {self.role.value!r} may not run in mode {self.mode.value!r}")
        if self.reset_regime is ResetRegime.PIXEL_SEED_SELECTION and not (
            self.mode.is_ruleset or self.mode is RunMode.REHEARSAL
        ):
            raise ValueError("seed selection only exists for ruleset or rehearsal runs")
        if self.calculator_mode is CalculatorMode.F3C_CLIPBOARD and not self.mode.is_ruleset:
            raise ValueError("calculator_mode is a ruleset-run declaration")
        return self

    # -- channels ------------------------------------------------------------------------
    @property
    def allowed_channels(self) -> frozenset[Channel]:
        return granted_channels(self.mode, self.role, self.calculator_mode)

    def allows(self, channel: Channel) -> bool:
        return channel in self.allowed_channels

    def require(self, channel: Channel) -> CapabilityToken:
        """Mint a capability token for ``channel`` or raise ``PrivilegedChannelForbidden``."""
        if not self.allows(channel):
            raise PrivilegedChannelForbidden(
                f"channel {channel.value!r} is not granted to role {self.role.value!r} in mode {self.mode.value!r}"
            )
        return CapabilityToken(
            channel=channel,
            ruleset_hash=self.ruleset_hash(),
            mode=self.mode,
            role=self.role,
            _key=_TOKEN_KEY,
        )

    def accepts_provenance(self, provenance: Provenance) -> bool:
        return provenance_allowed(self.mode, provenance)

    def accepts_evidence(self, provenance: Provenance) -> bool:
        return evidence_allowed(self.mode, provenance)

    @property
    def pauses_allowed(self) -> bool:
        """Thinking pauses are legal only in the pause tier (and in non-ruleset pause-tier runs)."""
        return self.timing_tier is TimingTier.PAUSE

    # -- hashing / declaration -------------------------------------------------------------
    def ruleset_hash(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()

    def declaration_markdown(
        self,
        *,
        source_hash: str | None = None,
        config_hash: str | None = None,
        model_ids: dict[str, str] | None = None,
    ) -> str:
        """Render the RULESET.md declaration that ships with every result."""
        tier_text = {
            TimingTier.PAUSE: (
                "Pause tier: timed in in-game time (IGT); the agent may pause legally (Esc menu, or "
                "F3+Esc once validation fact V20 is validated) to think. Real time (RTA), pause count "
                "and total paused time are reported beside IGT. If IGT is under "
                f"{self.retime_threshold_minutes:g} minutes the MCSR top-level retime applies and "
                "pauses are counted; both figures are reported."
            ),
            TimingTier.REALTIME: (
                "Realtime tier: no thinking pauses. The agent never opens the pause menu to think; "
                "alarms trigger scripted reflexes instead. Comparable with sub-10 and the Manifold market."
            ),
        }[self.timing_tier]
        reset_text = {
            ResetRegime.NO_RESET: (
                "No resets: the first world created (blank seed box, unfiltered) is played to the credits "
                "or to a declared terminal failure; every attempt is published."
            ),
            ResetRegime.PIXEL_SEED_SELECTION: (
                "Seed selection: the agent may reset, but only on what it perceives through its own pixels; "
                "every discarded world and all wall-clock time are reported. Never mixed with no-reset results."
            ),
        }[self.reset_regime]
        calc_text = {
            CalculatorMode.STRICT_PIXEL: (
                "Strict pixel: eye-throw yaw and position are read off the rendered F3 overlay; "
                "triangulation runs in our own code (clean-room Bayesian solver). F3+C is never pressed."
            ),
            CalculatorMode.F3C_CLIPBOARD: (
                "Human parity: F3+C copies position and angle to the clipboard, which feeds our "
                "calculator (declared non-pixel channel, off by default)."
            ),
        }[self.calculator_mode]
        lines = [
            "# RSG-AI ruleset declaration",
            "",
            f"- Game: Minecraft Java Edition {self.game_version}, Random Seed Glitchless (Any%), default world generation",
            f"- Difficulty: {self.difficulty.value.capitalize()}",
            f"- Run mode / role: {self.mode.value} / {self.role.value}",
            f"- Timing tier: {self.timing_tier.value}",
            f"- Reset regime: {self.reset_regime.value}",
            f"- Stronghold calculator: {self.calculator_mode.value}",
            f"- IGT cap: {self.igt_cap_minutes:g} minutes",
            f"- Run id: {self.run_id}",
            f"- Ruleset hash: {self.ruleset_hash()}",
        ]
        if source_hash:
            lines.append(f"- Source hash (frozen build): {source_hash}")
        if config_hash:
            lines.append(f"- Config hash: {config_hash}")
        for k, v in sorted((model_ids or {}).items()):
            lines.append(f"- Model {k}: {v}")
        if self.role is ProcessRole.AGENT:
            channel_lines = [f"- {c.value}" for c in sorted(self.allowed_channels, key=lambda c: c.value)]
        else:
            channel_lines = ["- (not an agent process)"]
        lines += [
            "",
            "## Timing",
            "",
            tier_text,
            "",
            "## Resets",
            "",
            reset_text,
            "",
            "## Stronghold calculator",
            "",
            calc_text,
            "",
            "## Banned at run time",
            "",
            *[f"- {b}" for b in DECLARED_BANS],
            "",
            "## Agent channels",
            "",
            *channel_lines,
            "",
            "## Evaluation",
            "",
            "World creation (Atum-style), rule-conformant timing (SpeedRunIGT-style record) and world-state "
            "output (State Output-style) are read only by the separate evaluator process, never by the agent. "
            "World files and the seed are read only after the run terminates (EVAL_POSTRUN). Each attempt "
            "records IGT, RTA, pause count, total paused time, the retimed IGT when applicable, deaths by phase "
            "and cause, milestone splits, and resets/discarded worlds.",
            "",
        ]
        return "\n".join(lines)

    # -- constructors --------------------------------------------------------------------------
    @classmethod
    def ruleset_run(
        cls,
        tier: TimingTier = TimingTier.PAUSE,
        *,
        run_id: str = "unassigned",
        reset_regime: ResetRegime = ResetRegime.NO_RESET,
        calculator_mode: CalculatorMode = CalculatorMode.STRICT_PIXEL,
        igt_cap_minutes: float | None = None,
        role: ProcessRole = ProcessRole.AGENT,
    ) -> "Ruleset":
        mode = RunMode.RULESET_PAUSE if tier is TimingTier.PAUSE else RunMode.RULESET_REALTIME
        cap = igt_cap_minutes if igt_cap_minutes is not None else default_igt_cap_minutes(tier)
        return cls(
            mode=mode,
            role=role,
            timing_tier=tier,
            reset_regime=reset_regime,
            calculator_mode=calculator_mode if role is ProcessRole.AGENT else CalculatorMode.STRICT_PIXEL,
            igt_cap_minutes=cap,
            run_id=run_id,
        )

    @classmethod
    def for_mode(
        cls,
        mode: RunMode,
        role: ProcessRole,
        *,
        tier: TimingTier = TimingTier.PAUSE,
        run_id: str = "unassigned",
        igt_cap_minutes: float | None = None,
    ) -> "Ruleset":
        if mode is RunMode.RULESET_REALTIME:
            tier = TimingTier.REALTIME
        elif mode is RunMode.RULESET_PAUSE:
            tier = TimingTier.PAUSE
        cap = igt_cap_minutes if igt_cap_minutes is not None else default_igt_cap_minutes(tier)
        return cls(mode=mode, role=role, timing_tier=tier, igt_cap_minutes=cap, run_id=run_id)


def default_igt_cap_minutes(tier: TimingTier) -> float:
    """Declared IGT caps (see docs/ARCHITECTURE.md, Authority and precedence).

    Pause tier: 90 minutes, the top of the safe-completion playbook's 45-90 minute budget.
    Realtime tier: 60 minutes, the design report's cap for the 20-40 minute band.
    """
    return 90.0 if tier is TimingTier.PAUSE else 60.0


# --- process-global installed ruleset ------------------------------------------------------------

_ACTIVE: Ruleset | None = None
_LOCKED: bool = False


def install_ruleset(ruleset: Ruleset) -> Ruleset:
    """Install the process ruleset. Idempotent for an equal ruleset; otherwise raises."""
    global _ACTIVE
    if _ACTIVE is not None and _ACTIVE != ruleset:
        raise RulesetViolation("a different ruleset is already installed in this process")
    _ACTIVE = ruleset
    return ruleset


def active_ruleset() -> Ruleset | None:
    return _ACTIVE


def require_active_ruleset() -> Ruleset:
    if _ACTIVE is None:
        raise RulesetViolation("no ruleset installed in this process (call install_ruleset first)")
    return _ACTIVE


def _lock_active_ruleset() -> None:
    """Called by rsg.core.guards.install_process_guards; afterwards the ruleset can never be reset."""
    global _LOCKED
    _LOCKED = True


def _unsafe_reset_active_ruleset_for_tests() -> None:
    """Test-only reset. Refuses once process guards have locked the ruleset."""
    global _ACTIVE
    if _LOCKED:
        raise RulesetViolation("the installed ruleset is locked by process guards")
    _ACTIVE = None


def retimed_igt_seconds(
    igt_seconds: float, paused_seconds: float, threshold_minutes: float = RETIME_THRESHOLD_MINUTES
) -> tuple[bool, float]:
    """MCSR top-level retime: under ``threshold_minutes`` of IGT, pauses count.

    Returns ``(applies, retimed_igt_seconds)``; when it does not apply the IGT is returned.
    """
    applies = igt_seconds < threshold_minutes * 60.0
    return applies, (igt_seconds + paused_seconds) if applies else igt_seconds
