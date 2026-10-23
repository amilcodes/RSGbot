"""Game clock, pause controller and pause accounting.

Ownership: the runner creates ONE :class:`GameClock` and ONE :class:`PauseController`
per run and hands them to the supervisor. Nobody else pauses or resumes the game.

Semantics
---------
* IGT ticks advance only while the world runs: not while paused, not on loading
  screens (rules A.5.4 / A.5.5). With an exact :class:`TickSource` (SimBody, StateBody)
  the source is authoritative; for PixelBody the clock integrates unpaused wall time
  (x20) and labels the result an estimate. The evaluator's SpeedRunIGT-style record
  is the official IGT, read post-run.
* All deadlines in rsg.core.data/phases.yaml are in IGT minutes or day-time ticks and
  are evaluated against this clock.
* While paused, only ``capture()``, ``release_all()`` and the PauseController's own
  resume are legal; every other body primitive raises ``WorldPausedError``. Container
  and inventory screens do NOT pause a single-player 1.16.1 world (opening one replaces
  the pause screen), so GUI work happens with the world running.
* Pause tier: :meth:`PauseController.think` pauses (Esc menu, or F3+Esc once
  validation fact V20 is validated), confirms the pause from the frame, and resumes
  after a frame check. Realtime tier: ``think()`` is a no-op and :meth:`pause` raises
  ``RulesetViolation`` (alarms run scripted reflexes instead).
* Every pause is recorded by :class:`ClockAccountant` (count, duration, reason) for
  the ruleset report, including the MCSR retime when IGT < 13 minutes.
"""

import time
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict

from .errors import RulesetViolation, Unavailable
from .ruleset import Ruleset, TimingTier, retimed_igt_seconds
from .stamp import Stamp
from .units import DAY_LENGTH_TICKS
from .version import RETIME_THRESHOLD_MINUTES, TICKS_PER_SECOND

T = TypeVar("T")


class PauseVariant(StrEnum):
    ESC_MENU = "esc_menu"  # always available; the frame is occluded by the menu
    F3_ESC = "f3_esc"  # menu-free frozen frame; requires validation fact V20 (pause frame)


class PauseReason(StrEnum):
    THINK_STRATEGIST = "think_strategist"
    THINK_ARBITER = "think_arbiter"
    THINK_VISION = "think_vision"  # the vision spotter looks at the frame (rsg.vision_advisor)
    ALARM = "alarm"
    AIM_CHECK = "aim_check"  # move-pause-check alignment
    PERCEPTION = "perception"  # perception backlog / low-confidence re-read
    OPERATOR = "operator"
    SELF_TEST = "self_test"
    OTHER = "other"


@runtime_checkable
class TickSource(Protocol):
    """An exact tick counter (SimBody, StateBody). PixelBody has none."""

    def current_tick(self) -> int | None: ...


class SampledTickSource:
    """Server ticks from an outside sampler (the live director's ~1 Hz oracle reads, TRAINING): the last sample plus at
    most ``lead_s`` of running time since it, never decreasing. The pixel body has no tick counter, and the wall-time
    estimate counted every unpaused wall second as 20 ticks: live 2026-10-17, with the server lagging and a pause and
    resume around each read, a 45-tick walk overran a 661-tick budget on ~105 server ticks."""

    def __init__(self, *, running: Callable[[], bool] = lambda: True, wall: Callable[[], float] = time.monotonic, lead_s: float = 1.0) -> None:
        self._running = running
        self._wall = wall
        self._lead = lead_s
        self._tick: int | None = None
        self._at = 0.0
        self._last: int | None = None

    def update(self, tick: int) -> None:
        self._tick, self._at = int(tick), self._wall()

    def current_tick(self) -> int | None:
        if self._tick is None:
            return None
        t = self._tick
        if self._running():
            t += int(min(max(0.0, self._wall() - self._at), self._lead) * TICKS_PER_SECOND)
        if self._last is not None and t < self._last:
            t = self._last
        self._last = t
        return t


class ClockSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    igt_ticks: int
    igt_exact: bool
    rta_seconds: float
    paused: bool
    loading: bool
    pause_count: int
    paused_seconds: float
    day_time_ticks: int | None  # estimated world day time (0 = sunrise); None before world load


_PAUSE_KEY = object()


class GameClock:
    def __init__(self, tick_source: TickSource | None = None, wall: Callable[[], float] = time.monotonic) -> None:
        self._wall = wall
        self._tick_source = tick_source
        self._start_wall: float | None = None
        self._start_tick: int | None = None
        self._counted = 0.0
        self._running_since: float | None = None
        self._paused = False
        self._loading = False
        self._pause_count = 0
        self._paused_total = 0.0
        self._pause_started: float | None = None
        self._day_reset_tick = 0
        self._day_time_at_reset = 0

    # -- lifecycle -------------------------------------------------------------------------
    def start(self) -> None:
        """World loaded (first controllable in-game frame): start counting IGT."""
        now = self._wall()
        self._start_wall = now
        self._running_since = now
        if self._tick_source is not None:
            self._start_tick = self._tick_source.current_tick()

    @property
    def started(self) -> bool:
        return self._start_wall is not None

    def attach_tick_source(self, source: TickSource) -> bool:
        """Count from ``source`` from now on, continuing from the IGT counted so far (no jump). False when the source
        has no tick yet or one is attached already."""
        if self._tick_source is not None:
            return False
        tick = source.current_tick()
        if tick is None:
            return False
        so_far = self.igt_ticks() if self.started else 0
        self._tick_source = source
        self._start_tick = tick - so_far
        return True

    def _stop_counting(self) -> None:
        if self._running_since is not None:
            self._counted += self._wall() - self._running_since
            self._running_since = None

    def _maybe_resume_counting(self) -> None:
        if self.started and not self._paused and not self._loading and self._running_since is None:
            self._running_since = self._wall()

    def _set_paused(self, paused: bool, key: object) -> None:
        if key is not _PAUSE_KEY:
            raise RulesetViolation("only the PauseController may change the paused state")
        if paused == self._paused:
            return
        now = self._wall()
        if paused:
            self._stop_counting()
            self._paused = True
            self._pause_count += 1
            self._pause_started = now
        else:
            self._paused = False
            if self._pause_started is not None:
                self._paused_total += now - self._pause_started
            self._pause_started = None
            self._maybe_resume_counting()

    def begin_loading(self) -> None:
        """A loading screen appeared (dimension change). Not a pause; not counted as IGT."""
        self._stop_counting()
        self._loading = True

    def end_loading(self) -> None:
        self._loading = False
        self._maybe_resume_counting()

    def on_slept(self) -> None:
        """The player slept through the night: world day time jumps to sunrise (0)."""
        self._day_reset_tick = self.igt_ticks()
        self._day_time_at_reset = 0

    def set_day_time(self, day_time: int) -> None:
        """The world's day time now (a continued run starts mid-day or at night, not at sunrise: live 2026-10-23, every
        restarted pilot read 'day time ~0' while the world was at night, and went out)."""
        self._day_reset_tick = self.igt_ticks()
        self._day_time_at_reset = int(day_time) % DAY_LENGTH_TICKS

    # -- queries ---------------------------------------------------------------------------
    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def loading(self) -> bool:
        return self._loading

    @property
    def exact(self) -> bool:
        return self._tick_source is not None

    def igt_seconds_estimate(self) -> float:
        if not self.started:
            return 0.0
        running = (self._wall() - self._running_since) if self._running_since is not None else 0.0
        return self._counted + running

    def igt_ticks(self) -> int:
        if not self.started:
            return 0
        if self._tick_source is not None and self._start_tick is not None:
            t = self._tick_source.current_tick()
            if t is not None:
                return max(0, t - self._start_tick)
        return int(self.igt_seconds_estimate() * TICKS_PER_SECOND)

    def igt_seconds(self) -> float:
        return self.igt_ticks() / TICKS_PER_SECOND

    def igt_minutes(self) -> float:
        return self.igt_seconds() / 60.0

    def rta_seconds(self) -> float:
        return 0.0 if self._start_wall is None else self._wall() - self._start_wall

    def paused_seconds(self) -> float:
        extra = (self._wall() - self._pause_started) if (self._paused and self._pause_started is not None) else 0.0
        return self._paused_total + extra

    @property
    def pause_count(self) -> int:
        return self._pause_count

    def day_time_ticks(self) -> int | None:
        if not self.started:
            return None
        return (self._day_time_at_reset + self.igt_ticks() - self._day_reset_tick) % DAY_LENGTH_TICKS

    def stamp(self, frame_id: int | None = None) -> Stamp:
        return Stamp(tick=self.igt_ticks() if self.started else None, wall=self._wall(), frame_id=frame_id)

    def snapshot(self) -> ClockSnapshot:
        return ClockSnapshot(
            igt_ticks=self.igt_ticks(),
            igt_exact=self.exact,
            rta_seconds=self.rta_seconds(),
            paused=self._paused,
            loading=self._loading,
            pause_count=self._pause_count,
            paused_seconds=self.paused_seconds(),
            day_time_ticks=self.day_time_ticks(),
        )


# --- accounting ------------------------------------------------------------------------------------


class PauseRecord(BaseModel):
    reason: PauseReason
    variant: PauseVariant
    start_wall: float
    end_wall: float | None = None
    start_tick: int | None = None

    @property
    def duration(self) -> float | None:
        return None if self.end_wall is None else self.end_wall - self.start_wall


class TimingSummary(BaseModel):
    """Timing block of every attempt record (see rsg.core.records.AttemptRecord)."""

    igt_seconds: float
    igt_source: str  # "agent_estimate" | "agent_exact" | "speedrunigt_record"
    rta_seconds: float
    pause_count: int
    paused_seconds: float
    paused_by_reason: dict[str, float]
    retime_threshold_minutes: float = RETIME_THRESHOLD_MINUTES
    retime_applies: bool
    retimed_igt_seconds: float
    igt_cap_minutes: float
    over_cap: bool


class ClockAccountant:
    def __init__(self, wall: Callable[[], float] = time.monotonic) -> None:
        self._wall = wall
        self.records: list[PauseRecord] = []
        self._open: PauseRecord | None = None

    def begin(self, reason: PauseReason, variant: PauseVariant, tick: int | None) -> None:
        if self._open is not None:
            return
        self._open = PauseRecord(reason=reason, variant=variant, start_wall=self._wall(), start_tick=tick)

    def end(self) -> PauseRecord | None:
        if self._open is None:
            return None
        rec = self._open.model_copy(update={"end_wall": self._wall()})
        self.records.append(rec)
        self._open = None
        return rec

    @property
    def pause_count(self) -> int:
        return len(self.records) + (1 if self._open is not None else 0)

    def paused_seconds(self) -> float:
        total = sum(r.duration or 0.0 for r in self.records)
        if self._open is not None:
            total += self._wall() - self._open.start_wall
        return total

    def by_reason(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in self.records:
            out[r.reason.value] = out.get(r.reason.value, 0.0) + (r.duration or 0.0)
        return out

    def summary(self, *, igt_seconds: float, igt_source: str, rta_seconds: float, igt_cap_minutes: float) -> TimingSummary:
        paused = self.paused_seconds()
        applies, retimed = retimed_igt_seconds(igt_seconds, paused)
        return TimingSummary(
            igt_seconds=igt_seconds,
            igt_source=igt_source,
            rta_seconds=rta_seconds,
            pause_count=self.pause_count,
            paused_seconds=paused,
            paused_by_reason=self.by_reason(),
            retime_applies=applies,
            retimed_igt_seconds=retimed,
            igt_cap_minutes=igt_cap_minutes,
            over_cap=igt_seconds > igt_cap_minutes * 60.0,
        )


# --- pause controller --------------------------------------------------------------------------------


@runtime_checkable
class PauseActuator(Protocol):
    """Implemented by bodies that can freeze the world (Body.pause/resume + frame checks)."""

    async def pause(self, variant: PauseVariant) -> Any: ...

    async def resume(self) -> Any: ...

    async def confirm_paused(self) -> bool: ...

    async def confirm_running(self) -> bool: ...


class PauseController:
    """The only component that pauses or resumes the game. Tier-aware.

    ``pause_frame_validated`` must be the effective status of validation fact V20
    (``validation.pause_frame_f3esc`` == validated). Until then an F3_ESC preference
    falls back to ESC_MENU and ``fallback_reason`` says why.
    """

    def __init__(
        self,
        ruleset: Ruleset,
        clock: GameClock,
        actuator: PauseActuator | None,
        *,
        preferred_variant: PauseVariant = PauseVariant.ESC_MENU,
        pause_frame_validated: bool = False,
        accountant: ClockAccountant | None = None,
        publish: Callable[[Any], None] | None = None,
        confirm_attempts: int = 3,
    ) -> None:
        self.ruleset = ruleset
        self.tier = ruleset.timing_tier
        self.clock = clock
        self.actuator = actuator
        self.accountant = accountant or ClockAccountant()
        self._publish = publish
        self._confirm_attempts = max(1, confirm_attempts)
        self.fallback_reason: str | None = None
        if preferred_variant is PauseVariant.F3_ESC and not pause_frame_validated:
            self.variant = PauseVariant.ESC_MENU
            self.fallback_reason = (
                "F3+Esc menu-free pause frame is validation fact V20 (untested); using the Esc menu"
            )
        else:
            self.variant = preferred_variant
        if self.tier is TimingTier.PAUSE and actuator is None:
            raise ValueError("the pause tier needs a PauseActuator (the body)")
        self._reason: PauseReason | None = None

    @property
    def paused(self) -> bool:
        return self.clock.paused

    async def _confirm(self, check: Callable[[], Awaitable[bool]]) -> bool:
        for _ in range(self._confirm_attempts):
            if await check():
                return True
        return False

    def _emit(self, event: Any) -> None:
        if self._publish is not None:
            self._publish(event)

    async def pause(self, reason: PauseReason, *, variant: PauseVariant | None = None) -> None:
        """Pause with the configured variant, or with ``variant`` for this one pause (the options
        menu needs the Esc menu even where F3+Esc is preferred: ``rsg.motor.primitives.settings``)."""
        if self.tier is TimingTier.REALTIME:
            raise RulesetViolation("thinking pauses are not allowed in the realtime tier")
        if self.clock.paused:
            return
        assert self.actuator is not None
        v = self.variant if variant is None else variant
        await self.actuator.pause(v)
        if not await self._confirm(self.actuator.confirm_paused):
            raise Unavailable("pause could not be confirmed from the frame")
        self.clock._set_paused(True, _PAUSE_KEY)
        self._reason = reason
        self.accountant.begin(reason, v, self.clock.igt_ticks())
        from .events import PauseStarted  # local import keeps events free of clock imports

        self._emit(PauseStarted(reason=reason.value, variant=v.value))

    async def resume(self) -> None:
        if self.tier is TimingTier.REALTIME or not self.clock.paused:
            return
        assert self.actuator is not None
        await self.actuator.resume()
        if not await self._confirm(self.actuator.confirm_running):
            raise Unavailable("resume could not be confirmed from the frame")
        self.clock._set_paused(False, _PAUSE_KEY)
        rec = self.accountant.end()
        from .events import PauseEnded

        self._emit(
            PauseEnded(
                reason=(self._reason or PauseReason.OTHER).value,
                duration_s=(rec.duration if rec and rec.duration is not None else 0.0),
            )
        )
        self._reason = None

    @asynccontextmanager
    async def think(self, reason: PauseReason) -> AsyncIterator[None]:
        """Freeze the world while deciding (pause tier); no-op in the realtime tier."""
        if self.tier is TimingTier.REALTIME:
            yield
            return
        was_paused = self.clock.paused
        if not was_paused:
            await self.pause(reason)
        try:
            yield
        finally:
            if not was_paused:
                await self.resume()

    async def step_then_pause(self, action: Callable[[], Awaitable[T]], reason: PauseReason = PauseReason.AIM_CHECK) -> T:
        """Move-pause-check helper: resume, run ``action`` (world-time), pause again.

        Realtime tier: just runs ``action``.
        """
        if self.tier is TimingTier.REALTIME:
            return await action()
        if self.clock.paused:
            await self.resume()
        result = await action()
        await self.pause(reason)
        return result

    async def self_test(self) -> dict[str, Any]:
        """Pause, confirm, resume, confirm. A pause-tier ruleset run refuses to start unless ok."""
        if self.tier is TimingTier.REALTIME:
            return {"ok": True, "tier": "realtime", "detail": "no pausing in this tier"}
        t0 = time.monotonic()
        try:
            await self.pause(PauseReason.SELF_TEST)
            t1 = time.monotonic()
            await self.resume()
            t2 = time.monotonic()
        except (Unavailable, RulesetViolation) as exc:
            return {"ok": False, "variant": self.variant.value, "detail": str(exc)}
        return {
            "ok": True,
            "variant": self.variant.value,
            "pause_latency_s": t1 - t0,
            "resume_latency_s": t2 - t1,
            "fallback_reason": self.fallback_reason,
        }
