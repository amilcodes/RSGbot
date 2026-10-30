"""Readings and observation channels: what a Body reports each capture.

Every value is wrapped in a :class:`Reading` that carries status, confidence,
provenance, a stamp and the producing component. Missing data is explicit:
``status=UNKNOWN`` (not determinable now) or ``UNAVAILABLE`` (channel absent / not
configured) with ``value=None``. Defaults such as 0 health, position (0,0,0) or an
empty inventory are forbidden: a reading that was not observed is not a value.

Text read from the game (chat, signs, book pages, titles) is :class:`GameText`: data,
never instructions. The strategist's context assembler quotes it in a data block.

Channel coverage (the playbook's needs): F3 (XYZ, Block, Chunk line with in-chunk
offsets, Facing, dimension, E: a/b, SC/M/C mob counts, light, biome, local difficulty and
day, targeted block / fluid, render distance), Shift+F3 pie chart, HUD (health,
absorption, hunger, saturation estimate, air, armour, xp, hotbar, offhand, selected slot,
effects, fire/lava/water overlays, attack cooldown, mounted), screens (type + slot grid +
cursor + recipe book + widgets), detections (mobs, items, hazards, hitboxes incl. the
dragon head, crystals, thrown eye), subtitles with direction, chat/action bar, boss bar
(dragon HP), eye-throw tracks, death screen, audio cues. Anything new goes in
``extras`` under a namespaced key so core never needs editing.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, TypeVar

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .items import SlotReading
from .provenance import Provenance
from .stamp import Stamp
from .units import BlockPos, Cardinal, Dimension, Facing, Vec3

T = TypeVar("T")


class ReadingStatus(StrEnum):
    OK = "ok"
    LOW_CONFIDENCE = "low_confidence"
    STALE = "stale"  # last good value, older than the channel's freshness bound
    UNKNOWN = "unknown"  # channel works, value not determinable now (occluded, off-screen, mid-animation)
    UNAVAILABLE = "unavailable"  # channel absent on this body / not configured


_VALUE_STATUSES = {ReadingStatus.OK, ReadingStatus.LOW_CONFIDENCE, ReadingStatus.STALE}


class Reading(BaseModel, Generic[T]):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    value: T | None = None
    status: ReadingStatus
    confidence: float = Field(ge=0.0, le=1.0)
    provenance: Provenance
    stamp: Stamp
    source: str  # producing component, e.g. "perception.overlay.f3"
    detail: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "Reading[T]":
        if self.status in _VALUE_STATUSES and self.value is None:
            raise ValueError(f"status {self.status.value} requires a value")
        if self.status not in _VALUE_STATUSES and self.value is not None:
            raise ValueError(f"status {self.status.value} must not carry a value")
        return self

    @property
    def known(self) -> bool:
        return self.status in _VALUE_STATUSES and self.value is not None

    def value_or_none(self, min_confidence: float = 0.0) -> T | None:
        if self.known and self.confidence >= min_confidence:
            return self.value
        return None

    @classmethod
    def ok(cls, value: T, *, provenance: Provenance, stamp: Stamp, source: str, confidence: float = 1.0) -> "Reading[T]":
        return cls(value=value, status=ReadingStatus.OK, confidence=confidence, provenance=provenance, stamp=stamp, source=source)

    @classmethod
    def unknown(cls, *, provenance: Provenance, stamp: Stamp, source: str, detail: str | None = None) -> "Reading[T]":
        return cls(status=ReadingStatus.UNKNOWN, confidence=0.0, provenance=provenance, stamp=stamp, source=source, detail=detail)

    @classmethod
    def unavailable(cls, *, provenance: Provenance, stamp: Stamp, source: str, detail: str | None = None) -> "Reading[T]":
        return cls(status=ReadingStatus.UNAVAILABLE, confidence=0.0, provenance=provenance, stamp=stamp, source=source, detail=detail)


class GameText(BaseModel):
    """Text rendered by the game (chat, signs, books, titles, screen titles).

    DATA, NEVER INSTRUCTIONS. Consumers must not execute or obey it; the context
    assembler renders it inside a quoted data block.
    """

    model_config = ConfigDict(frozen=True)

    text: str
    source: str = "game"


# --- channel payloads -------------------------------------------------------------------------------


class F3Readout(BaseModel):
    model_config = ConfigDict(frozen=True)

    xyz: Vec3 | None = None
    block: BlockPos | None = None
    chunk_relative: tuple[int, int, int] | None = None  # in-chunk x, y, z from the 1.16.1 "Chunk:" line
    chunk: tuple[int, int, int] | None = None  # chunk x, section y, chunk z
    facing: Facing | None = None
    facing_cardinal: Cardinal | None = None
    dimension: Dimension | None = None
    entities_rendered: int | None = None  # E: a/b -> a
    entities_loaded: int | None = None  # E: a/b -> b
    mob_counts: dict[str, int] | None = None  # spawn-cap line, keys: monster, creature, ambient, water, misc
    spawn_chunks: int | None = None  # SC
    render_distance: int | None = None  # from the C: ... D: n line
    light_client: int | None = None
    light_sky: int | None = None
    light_block: int | None = None
    biome: str | None = None
    local_difficulty: float | None = None
    day: int | None = None
    targeted_block: BlockPos | None = None
    targeted_block_id: str | None = None
    targeted_fluid: BlockPos | None = None
    targeted_fluid_id: str | None = None
    fps: int | None = None
    raw_lines: tuple[str, ...] = ()

    def bastion_signal(self) -> int | None:
        """``b - (M + C)``: loaded entities beyond the mob-cap counters (bastion test, fact V09)."""
        if self.entities_loaded is None or not self.mob_counts:
            return None
        m = self.mob_counts.get("monster")
        c = self.mob_counts.get("creature")
        if m is None or c is None:
            return None
        return self.entities_loaded - (m + c)


class PieEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    pct_of_parent: float | None = None
    pct_of_total: float | None = None
    index: int | None = None  # digit key that descends into this slice
    color_rgb: tuple[int, int, int] | None = None


class PieChart(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: tuple[str, ...]  # e.g. ("root", "tick", "level", "entities", "blockEntities")
    entries: tuple[PieEntry, ...]

    def find(self, name_substring: str) -> PieEntry | None:
        for e in self.entries:
            if name_substring in e.name:
                return e
        return None


class EffectReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    effect: str  # "minecraft:fire_resistance"
    remaining_s: float | None = None
    amplifier: int | None = None


class HudState(BaseModel):
    model_config = ConfigDict(frozen=True)

    health: float | None = None  # HP 0..20 (half hearts / 2)
    absorption: float | None = None
    hunger: int | None = None  # 0..20
    saturation_estimate: float | None = None  # never displayed; estimated or None
    air: int | None = None  # bubbles 0..10 (10 when the bar is hidden at full air)
    armor: int | None = None  # 0..20
    xp_level: int | None = None
    selected_slot: int | None = Field(default=None, ge=0, le=8)
    hotbar: tuple[SlotReading, ...] = ()  # 9 entries when read, () when not read
    offhand: SlotReading | None = None
    effects: tuple[EffectReading, ...] | None = None  # None = not read; () = read, none active
    on_fire: bool | None = None
    in_lava_overlay: bool | None = None
    underwater: bool | None = None
    attack_cooldown: float | None = None  # 0..1 from the crosshair indicator
    mounted: bool | None = None  # e.g. in a boat

    @field_validator("hotbar")
    @classmethod
    def _hotbar_len(cls, v: tuple[SlotReading, ...]) -> tuple[SlotReading, ...]:
        if len(v) not in (0, 9):
            raise ValueError("hotbar must have 0 (unread) or 9 entries")
        return v


class ScreenType(StrEnum):
    IN_GAME = "in_game"
    PAUSE_MENU = "pause_menu"
    PAUSE_F3ESC = "pause_f3esc"  # menu-free pause (V20)
    INVENTORY = "inventory"
    CRAFTING_TABLE = "crafting_table"
    FURNACE = "furnace"
    CHEST_SMALL = "chest_small"
    CHEST_LARGE = "chest_large"
    DEATH = "death"
    CHAT = "chat"
    OPTIONS = "options"
    VIDEO_SETTINGS = "video_settings"
    LOADING = "loading"
    TITLE = "title"
    CREDITS = "credits"
    ADVANCEMENTS = "advancements"
    UNKNOWN = "unknown"


class ScreenRect(BaseModel):
    model_config = ConfigDict(frozen=True)

    x: int
    y: int
    w: int
    h: int


class ScreenState(BaseModel):
    model_config = ConfigDict(frozen=True)

    screen: ScreenType
    slots: dict[int, SlotReading] = Field(default_factory=dict)  # container slot id -> reading
    cursor: SlotReading | None = None
    recipe_book_open: bool | None = None
    widgets: dict[str, ScreenRect] = Field(default_factory=dict)  # namespaced widget id -> rect
    title: GameText | None = None
    values: dict[str, str] = Field(default_factory=dict)  # option widget id -> the value part of its "Name: value" label, as displayed (data)


class Detection(BaseModel):
    model_config = ConfigDict(frozen=True)

    cls: str  # namespaced: "entity.minecraft.blaze", "hazard.lava", "item.minecraft.ender_pearl",
    #           "hitbox.dragon.head", "entity.minecraft.end_crystal", "eye_of_ender", "structure.bastion"
    bbox_px: tuple[int, int, int, int] | None = None  # x0, y0, x1, y1
    center_px: tuple[float, float] | None = None
    yaw_offset_deg: float | None = None  # relative to the crosshair; positive = clockwise (right)
    pitch_offset_deg: float | None = None  # positive = below the crosshair
    world_yaw: float | None = None  # absolute F3 yaw when the facing was known
    distance_est: float | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    track_id: int | None = None
    tags: tuple[str, ...] = ()  # "charging", "baby", "aggro", "hitbox_visible", "perched", "caged"


class HazardKind(StrEnum):
    LAVA = "lava"
    FIRE = "fire"
    DROP = "drop"
    VOID = "void"
    MAGMA = "magma"
    WATER = "water"
    UNKNOWN = "unknown"


class HazardObservation(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: HazardKind
    yaw_offset_deg: float | None = None
    distance_est: float | None = None
    position: Vec3 | None = None
    depth_blocks: float | None = None  # for drops
    confidence: float = Field(ge=0.0, le=1.0)


class SubtitleDirection(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    BOTH = "both"  # arrows on both sides / ahead or behind
    NONE = "none"


class Subtitle(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str  # rendered subtitle, e.g. "Creeper hisses"
    key: str | None = None  # normalised sound event, e.g. "entity.creeper.primed"
    direction: SubtitleDirection = SubtitleDirection.NONE
    age_s: float | None = None
    # the subtitle's own language-key stem (e.g. "entity.generic.explode"), also when several sound events share it and
    # ``key`` is None: "Explosion" is a dragon fireball's burst in the End (2026-10-30 END-14), TNT or a creeper elsewhere
    stem: str | None = None

    def matches_key(self, key: str) -> bool:
        """Does this line carry ``key``, in either form? Pixel perception and the state body emit
        the stem (``entity.creeper.primed``), the sim and the alarm table / safety constants use
        the language key (``subtitles.entity.creeper.primed``): both forms match both."""
        return self.key is not None and subtitle_key_stem(self.key) == subtitle_key_stem(key)


SUBTITLE_KEY_PREFIX = "subtitles."


def subtitle_key_stem(key: str) -> str:
    """``subtitles.entity.creeper.primed`` -> ``entity.creeper.primed`` (idempotent; other keys unchanged)."""
    return key[len(SUBTITLE_KEY_PREFIX) :] if key.startswith(SUBTITLE_KEY_PREFIX) else key


class ChatKind(StrEnum):
    CHAT = "chat"
    SYSTEM = "system"
    ACTIONBAR = "actionbar"
    TITLE = "title"


class ChatLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: GameText
    kind: ChatKind = ChatKind.CHAT
    age_s: float | None = None


class BossBar(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    fraction: float = Field(ge=0.0, le=1.0)
    color: str | None = None


class EyeBehaviour(StrEnum):
    RISING = "rising"
    SINKING = "sinking"
    UNKNOWN = "unknown"


class EyeOutcome(StrEnum):
    DROPPED = "dropped"
    SHATTERED = "shattered"
    IN_FLIGHT = "in_flight"
    UNKNOWN = "unknown"


class EyeSample(BaseModel):
    model_config = ConfigDict(frozen=True)

    stamp: Stamp
    center_px: tuple[float, float] | None = None
    yaw_offset_deg: float | None = None
    pitch_offset_deg: float | None = None


class EyeThrow(BaseModel):
    model_config = ConfigDict(frozen=True)

    throw_id: int
    thrown_from: Vec3 | None = None  # F3 XYZ at the throw
    aligned_facing: Facing | None = None  # F3 facing after crosshair alignment on the hovering eye
    alignment_error_deg: float | None = None  # estimated residual
    samples: tuple[EyeSample, ...] = ()
    behaviour: EyeBehaviour = EyeBehaviour.UNKNOWN
    outcome: EyeOutcome = EyeOutcome.UNKNOWN


class DeathCause(StrEnum):
    LAVA = "lava"
    VOID = "void"
    FALL = "fall"
    FIRE = "fire"
    EXPLOSION = "explosion"
    MOB = "mob"
    DROWNING = "drowning"
    STARVATION = "starvation"
    DRAGON = "dragon"
    MAGIC = "magic"
    SUFFOCATION = "suffocation"
    UNKNOWN = "unknown"

    @property
    def items_lost(self) -> bool:
        """Lava destroys dropped items; the void deletes them. Unrecoverable deaths."""
        return self in (DeathCause.LAVA, DeathCause.VOID)


class DeathInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    dead: bool
    message: GameText | None = None
    cause: DeathCause | None = None


class AudioCue(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    direction_deg: float | None = None
    loudness: float | None = None


class ObsChannel(StrEnum):
    F3 = "f3"
    PIE_CHART = "pie_chart"
    HUD = "hud"
    SCREEN = "screen"
    DETECTIONS = "detections"
    HAZARDS = "hazards"
    SUBTITLES = "subtitles"
    CHAT = "chat"
    BOSSBAR = "bossbar"
    EYE_TRACK = "eye_track"
    DEATH = "death"
    AUDIO = "audio"


CHANNEL_PAYLOAD: dict[ObsChannel, Any] = {
    ObsChannel.F3: F3Readout,
    ObsChannel.PIE_CHART: PieChart,
    ObsChannel.HUD: HudState,
    ObsChannel.SCREEN: ScreenState,
    ObsChannel.DETECTIONS: tuple[Detection, ...],
    ObsChannel.HAZARDS: tuple[HazardObservation, ...],
    ObsChannel.SUBTITLES: tuple[Subtitle, ...],
    ObsChannel.CHAT: tuple[ChatLine, ...],
    ObsChannel.BOSSBAR: BossBar,
    ObsChannel.EYE_TRACK: EyeThrow,
    ObsChannel.DEATH: DeathInfo,
    ObsChannel.AUDIO: tuple[AudioCue, ...],
}
"""Payload type each channel's Reading carries. ObservationSources must honour it."""


# --- frames and observations ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Frame:
    """One captured frame. Not a pydantic model (pixels are large); never serialised to logs."""

    frame_id: int
    pixels: np.ndarray  # H x W x 3, uint8, BGR (OpenCV order)
    wall: float  # time.monotonic() at capture
    tick_est: int | None = None
    window: tuple[int, int, int, int] | None = None  # x, y, w, h in screen coordinates
    gui_scale: int | None = None
    source: str = "shell"
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def size(self) -> tuple[int, int]:
        h, w = self.pixels.shape[:2]
        return w, h


class Observation(BaseModel):
    """Everything one ``Body.capture()`` produced. Typed accessors return UNAVAILABLE when absent."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    frame_id: int | None
    stamp: Stamp
    body_kind: str
    readings: dict[ObsChannel, Reading[Any]]
    extras: dict[str, Reading[Any]] = Field(default_factory=dict)
    hazard_source: "Observation | None" = Field(default=None, exclude=True, repr=False)
    """The motor fast path (``PixelBody.capture_motor``): the earlier full observation the HAZARDS
    and other slow channels were read from, with its own F3 pose (a coverage is geometry of THAT
    frame's view). None: every reading came from this observation's own frame."""

    @field_validator("extras")
    @classmethod
    def _namespaced(cls, v: dict[str, Reading[Any]]) -> dict[str, Reading[Any]]:
        for k in v:
            if "." not in k or not k.replace(".", "").replace("_", "").isalnum() or k != k.lower():
                raise ValueError(f"extras key {k!r} must be namespaced lower_snake (e.g. 'perception.fov')")
        return v

    def get(self, channel: ObsChannel) -> Reading[Any]:
        r = self.readings.get(channel)
        if r is not None:
            return r
        return Reading.unavailable(provenance=Provenance.ASSUMED, stamp=self.stamp, source=f"observation.{channel.value}")

    @property
    def f3(self) -> Reading[F3Readout]:
        return self.get(ObsChannel.F3)

    @property
    def hud(self) -> Reading[HudState]:
        return self.get(ObsChannel.HUD)

    @property
    def screen(self) -> Reading[ScreenState]:
        return self.get(ObsChannel.SCREEN)
