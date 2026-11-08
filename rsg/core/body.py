"""The Body protocol shared by PixelBody, StateBody, SimBody and hybrids.

The upper stack (supervisor, strategist, arbiter, skills, motor primitives) runs
unchanged over every body. A body is a COMPOSITION (:class:`ComposedBody`):

    ObservationSource per channel (F3, HUD, screen, detections, subtitles, ...)
      + optional FrameSource (screen capture)
      + one Actuator (OS input into the real client | Mineflayer protocol | simulator)

so a HybridBody (stage two of the build plan) mixes, e.g., the Mineflayer actuator and
LOS-filtered state sources with pixel perception sources from a mirror client, swapping
one channel at a time.

Contract (fixed here so bodies cannot diverge):
* every action is ``async``, cancellable and returns a :class:`PrimitiveResult`;
* angles are F3-convention degrees (rsg.core.units); ``aim_at_screen`` takes frame pixels;
* ``ticks`` arguments are game ticks;
* while the clock is paused only ``capture``, ``release_all``, ``pause``/``resume``
  and ``confirm_paused``/``confirm_running`` are legal; everything else raises
  ``WorldPausedError``;
* every chord and widget click passes the ruleset :class:`InputPolicy`;
* skills branch on :class:`BodyCapabilities`, never on ``isinstance``;
* skills only ever see a lease-checked view of the body (rsg.core.bodylock.LeasedBody),
  which does not expose pause/resume.
"""

import asyncio
import logging
from enum import StrEnum
from typing import Any, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from .clock import GameClock, PauseVariant
from .errors import ContractViolation, NotConfigured, WorldPausedError
from .input_policy import Chord, InputPolicy
from .observation import Frame, ObsChannel, Observation, Reading, ScreenType
from .provenance import Provenance
from .stamp import Stamp

log = logging.getLogger(__name__)


class BodyKind(StrEnum):
    PIXEL = "pixel"
    STATE = "state"
    SIM = "sim"
    HYBRID = "hybrid"


class LookMode(StrEnum):
    ABS = "abs"
    REL = "rel"


class MouseButton(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    MIDDLE = "middle"


class KeyState(BaseModel):
    """Held movement/action keys for the 20 Hz policy path and ``move``."""

    model_config = ConfigDict(frozen=True)

    forward: bool = False
    back: bool = False
    left: bool = False
    right: bool = False
    jump: bool = False
    sneak: bool = False
    sprint: bool = False
    attack: bool = False
    use: bool = False

    @property
    def any_held(self) -> bool:
        return any(self.model_dump().values())


class PrimitiveResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    reason: str | None = None  # registered reason code when not ok
    ticks_elapsed: int | None = None
    frame_id_after: int | None = None
    detail: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def success(cls, **kw: Any) -> "PrimitiveResult":
        return cls(ok=True, **kw)

    @classmethod
    def failure(cls, reason: str, **kw: Any) -> "PrimitiveResult":
        return cls(ok=False, reason=reason, **kw)


class BodyCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: BodyKind
    channels: frozenset[ObsChannel]
    has_frames: bool
    has_audio: bool = False
    aim_at_screen: bool = False
    can_pause: bool = False
    pause_variants: frozenset[PauseVariant] = frozenset()
    exact_ticks: bool = False
    sync_stepping: bool = False  # granted only in TRAINING mode
    real_cursor_gui: bool = False  # GUI clicks move a real cursor (pixel bodies, teacher cursor paths)
    recipe_book: bool = True
    chords: frozenset[Chord] = frozenset()
    max_actions_per_tick: int = 1

    def has(self, flag: str) -> bool:
        v = getattr(self, flag, None)
        if isinstance(v, bool):
            return v
        raise KeyError(f"unknown capability flag {flag!r}")


# --- composition protocols -------------------------------------------------------------------------------


@runtime_checkable
class FrameSource(Protocol):
    async def grab(self) -> Frame: ...


@runtime_checkable
class ObservationSource(Protocol):
    """One perception (or state) channel. Must honour CHANNEL_PAYLOAD[channel] and never invent values."""

    channel: ObsChannel
    provenance: Provenance
    source_id: str

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]: ...


@runtime_checkable
class Actuator(Protocol):
    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult: ...

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult: ...

    async def set_keys(self, keys: KeyState) -> PrimitiveResult: ...

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult: ...

    async def attack(self, hold_ticks: int) -> PrimitiveResult: ...

    async def use(self, hold_ticks: int) -> PrimitiveResult: ...

    async def select_slot(self, slot: int) -> PrimitiveResult: ...

    async def drop(self, stack: bool) -> PrimitiveResult: ...

    async def swap_offhand(self) -> PrimitiveResult: ...

    async def open_inventory(self) -> PrimitiveResult: ...

    async def close_screen(self) -> PrimitiveResult: ...

    async def gui_click(self, slot_id: int, button: MouseButton, shift: bool) -> PrimitiveResult: ...

    async def click_widget(self, widget_id: str) -> PrimitiveResult: ...

    async def recipe_book_craft(self, item_id: str, count: int) -> PrimitiveResult: ...

    async def press_chord(self, chord: Chord) -> PrimitiveResult: ...

    async def release_all(self) -> PrimitiveResult: ...

    async def pause(self, variant: PauseVariant) -> PrimitiveResult: ...

    async def resume(self) -> PrimitiveResult: ...

    async def wait_ticks(self, ticks: int) -> PrimitiveResult: ...

    async def query_paused(self) -> bool | None:
        """Exact paused state if the actuator knows it (sim/state); None for pixel bodies."""
        ...


@runtime_checkable
class Body(Protocol):
    @property
    def kind(self) -> BodyKind: ...

    @property
    def capabilities(self) -> BodyCapabilities: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def capture(self) -> Observation: ...

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode = LookMode.ABS) -> PrimitiveResult: ...

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult: ...

    async def set_keys(self, keys: KeyState) -> PrimitiveResult: ...

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult: ...

    async def attack(self, hold_ticks: int = 1) -> PrimitiveResult: ...

    async def use(self, hold_ticks: int = 1) -> PrimitiveResult: ...

    async def select_slot(self, slot: int) -> PrimitiveResult: ...

    async def drop(self, stack: bool = False) -> PrimitiveResult: ...

    async def swap_offhand(self) -> PrimitiveResult: ...

    async def open_inventory(self) -> PrimitiveResult: ...

    async def close_screen(self) -> PrimitiveResult: ...

    async def gui_click(self, slot_id: int, button: MouseButton = MouseButton.LEFT, shift: bool = False) -> PrimitiveResult: ...

    async def click_widget(self, widget_id: str) -> PrimitiveResult: ...

    async def recipe_book_craft(self, item_id: str, count: int = 1) -> PrimitiveResult: ...

    async def press_chord(self, chord: Chord) -> PrimitiveResult: ...

    async def release_all(self) -> PrimitiveResult: ...

    async def pause(self, variant: PauseVariant) -> PrimitiveResult: ...

    async def resume(self) -> PrimitiveResult: ...

    async def confirm_paused(self) -> bool: ...

    async def confirm_running(self) -> bool: ...

    async def wait_ticks(self, ticks: int) -> PrimitiveResult: ...


# --- the composition ------------------------------------------------------------------------------------------


class ComposedBody:
    """Generic Body built from per-channel sources, an optional frame source and an actuator."""

    def __init__(
        self,
        *,
        kind: BodyKind,
        capabilities: BodyCapabilities,
        actuator: Actuator,
        sources: Sequence[ObservationSource],
        clock: GameClock,
        frame_source: FrameSource | None = None,
        input_policy: InputPolicy | None = None,
        known_widgets: frozenset[str] | None = None,
    ) -> None:
        channels = [s.channel for s in sources]
        if len(set(channels)) != len(channels):
            raise ContractViolation(f"duplicate observation sources for channels {channels}")
        if not set(channels) <= set(capabilities.channels):
            raise ContractViolation("capabilities.channels must cover every observation source")
        if capabilities.has_frames and frame_source is None:
            raise ContractViolation("a body that declares frames needs a frame source")
        self._kind = kind
        self._caps = capabilities
        self._actuator = actuator
        self._sources = tuple(sources)
        self._frames = frame_source
        self._clock = clock
        self._policy = input_policy
        self._known_widgets = known_widgets
        self._last_screen: str | None = None

    @property
    def kind(self) -> BodyKind:
        return self._kind

    @property
    def capabilities(self) -> BodyCapabilities:
        return self._caps

    @property
    def clock(self) -> GameClock:
        return self._clock

    async def start(self) -> None:
        start = getattr(self._actuator, "start", None)
        if start is not None:
            await start()

    async def stop(self) -> None:
        try:
            await self._actuator.release_all()
        finally:
            stop = getattr(self._actuator, "stop", None)
            if stop is not None:
                await stop()

    # -- perception ------------------------------------------------------------------------------------
    async def capture(self) -> Observation:
        frame = await self._frames.grab() if self._frames is not None else None
        stamp = self._clock.stamp(frame.frame_id if frame is not None else None)

        async def one(src: ObservationSource) -> Reading[Any]:
            try:
                return await src.read(frame, stamp)
            except NotConfigured as exc:
                return Reading.unavailable(provenance=src.provenance, stamp=stamp, source=src.source_id, detail=str(exc))
            except Exception as exc:  # perception must degrade to UNKNOWN, never crash the body
                log.exception("observation source %s failed", src.source_id)
                return Reading.unknown(provenance=src.provenance, stamp=stamp, source=src.source_id, detail=repr(exc))

        readings = await asyncio.gather(*(one(s) for s in self._sources))
        obs = Observation(
            frame_id=frame.frame_id if frame is not None else None,
            stamp=stamp,
            body_kind=self._kind.value,
            readings={s.channel: r for s, r in zip(self._sources, readings)},
        )
        scr = obs.screen.value_or_none()
        if scr is not None:
            self._last_screen = scr.screen.value
        return obs

    # -- guards ----------------------------------------------------------------------------------------------
    def _require_running(self, what: str) -> None:
        if self._clock.paused:
            raise WorldPausedError(f"{what} needs the world running (game is paused)")

    # -- world-time primitives ---------------------------------------------------------------------------------
    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode = LookMode.ABS) -> PrimitiveResult:
        self._require_running("look")
        return await self._actuator.look(yaw_deg, pitch_deg, mode)

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        if not self._caps.aim_at_screen:
            raise ContractViolation(f"{self._kind.value} body cannot aim at screen pixels (check capabilities)")
        self._require_running("aim_at_screen")
        return await self._actuator.aim_at_screen(px, py)

    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        self._require_running("set_keys")
        return await self._actuator.set_keys(keys)

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        if ticks <= 0:
            raise ValueError("ticks must be positive")
        self._require_running("move")
        return await self._actuator.move(keys, ticks)

    async def attack(self, hold_ticks: int = 1) -> PrimitiveResult:
        self._require_running("attack")
        return await self._actuator.attack(hold_ticks)

    async def use(self, hold_ticks: int = 1) -> PrimitiveResult:
        self._require_running("use")
        return await self._actuator.use(hold_ticks)

    async def pick_block(self) -> PrimitiveResult:
        """Survival pick block at the crosshair (optional: an actuator without it fails softly)."""
        self._require_running("pick_block")
        fn = getattr(self._actuator, "pick_block", None)
        if fn is None:
            return PrimitiveResult.failure("body.unsupported", detail={"action": "pick_block"})
        return await fn()

    async def select_slot(self, slot: int) -> PrimitiveResult:
        if not 0 <= slot <= 8:
            raise ValueError("hotbar slot must be 0..8")
        self._require_running("select_slot")
        return await self._actuator.select_slot(slot)

    async def drop(self, stack: bool = False) -> PrimitiveResult:
        self._require_running("drop")
        return await self._actuator.drop(stack)

    async def swap_offhand(self) -> PrimitiveResult:
        self._require_running("swap_offhand")
        return await self._actuator.swap_offhand()

    async def open_inventory(self) -> PrimitiveResult:
        self._require_running("open_inventory")
        return await self._actuator.open_inventory()

    async def close_screen(self) -> PrimitiveResult:
        self._require_running("close_screen")
        return await self._actuator.close_screen()

    async def gui_click(self, slot_id: int, button: MouseButton = MouseButton.LEFT, shift: bool = False) -> PrimitiveResult:
        self._require_running("gui_click")
        if self._last_screen in (ScreenType.PAUSE_MENU.value, ScreenType.TITLE.value, ScreenType.OPTIONS.value):
            raise ContractViolation("gui_click addresses container slots; use click_widget on menu screens")
        return await self._actuator.gui_click(slot_id, button, shift)

    async def click_widget(self, widget_id: str) -> PrimitiveResult:
        if self._policy is not None:
            self._policy.check_widget(widget_id, self._last_screen, self._known_widgets)
        # Widgets on the death / options screens may be clicked while the world is
        # frozen behind them only by the supervisor; skills reach this via LeasedBody.
        return await self._actuator.click_widget(widget_id)

    async def recipe_book_craft(self, item_id: str, count: int = 1) -> PrimitiveResult:
        self._require_running("recipe_book_craft")
        return await self._actuator.recipe_book_craft(item_id, count)

    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        if self._policy is not None:
            self._policy.check_chord(chord)
        elif chord in (Chord.ESC, Chord.F3_ESC):
            raise ContractViolation("pause chords go through Body.pause/resume (PauseController)")
        if chord not in self._caps.chords:
            raise ContractViolation(f"{self._kind.value} body does not support chord {chord.value}")
        self._require_running(f"chord {chord.value}")
        return await self._actuator.press_chord(chord)

    async def wait_ticks(self, ticks: int) -> PrimitiveResult:
        self._require_running("wait_ticks")
        return await self._actuator.wait_ticks(ticks)

    # -- always legal -------------------------------------------------------------------------------------------
    async def release_all(self) -> PrimitiveResult:
        return await self._actuator.release_all()

    async def refresh_held(self) -> None:
        """Re-assert the keys held now with the actuator's input watchdog, where it has one (a no-op otherwise)."""
        fn = getattr(self._actuator, "refresh_held", None)
        if fn is not None:
            await fn()

    async def park_after_open(self) -> bool:
        """The actuator's cursor park after a container opened by a block use (False when it has none)."""
        fn = getattr(self._actuator, "park_after_open", None)
        return bool(await fn()) if fn is not None else False

    @property
    def sneak_pinned(self) -> bool | None:
        """The actuator's pinned crouch (None: it cannot pin one)."""
        v = getattr(self._actuator, "sneak_pinned", None)
        return None if v is None else bool(v)

    async def hold_sneak(self, on: bool) -> PrimitiveResult:
        """Sneak mode on an actuator that can pin the crouch key across actions (the pixel body); a failure means the
        caller holds sneak per action instead. Legal while paused: the crouch is held through think pauses by design."""
        fn = getattr(self._actuator, "hold_sneak", None)
        if fn is None:
            return PrimitiveResult.failure("body.no_pinned_crouch")
        return await fn(bool(on))

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        if variant not in self._caps.pause_variants:
            raise ContractViolation(f"{self._kind.value} body does not support pause variant {variant.value}")
        await self._actuator.release_all()
        return await self._actuator.pause(variant)

    async def resume(self) -> PrimitiveResult:
        return await self._actuator.resume()

    async def confirm_paused(self) -> bool:
        q = await self._actuator.query_paused()
        if q is not None:
            return q
        obs = await self.capture()
        scr = obs.screen.value_or_none()
        return scr is not None and scr.screen in (ScreenType.PAUSE_MENU, ScreenType.PAUSE_F3ESC)

    async def confirm_running(self) -> bool:
        q = await self._actuator.query_paused()
        if q is not None:
            return not q
        obs = await self.capture()
        scr = obs.screen.value_or_none()
        return scr is not None and scr.screen is ScreenType.IN_GAME
