"""PixelBody: the ComposedBody over the real client (capture + pixel perception + OS input).

On top of :class:`~rsg.core.body.ComposedBody` it

* keeps a :class:`~rsg.bodies.pixel.view.PixelView` from every capture (F3 facing, screen,
  frame size) for its actuator, and feeds the ``perception.*`` hints and the GUI cursor into
  the next frame's ``meta``;
* offers :meth:`PixelBody.observe` (a cheap capture with only the F3 and SCREEN sources) which
  the actuator uses for fresh facings and screens;
* confirms pauses from pixels: the expected pause screen AND a frozen world
  (:class:`~rsg.shell.pause.FrozenFrameConfirmer`), and running from the in-game screen;
* publishes :class:`~rsg.bodies.pixel.events.UnexpectedPause` when a pause screen appears that
  nobody requested (the client auto-pauses when it loses focus), or that a pause press left
  behind without the PauseController confirming it;
* owns the operator kill switch and the input watchdog, started and stopped with the body;
* points the input backend's focus-loss release path (``CGEventPostToPid``) at the located
  game window's process.

Pause confirmation never raises: without a frame (window gone or changed) it answers "not
confirmed" with the reason, and releases every key, like :meth:`PixelBody.capture`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Iterable, Sequence

from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody, ObservationSource
from rsg.core.clock import GameClock
from rsg.core.errors import NotConfigured, Unavailable
from rsg.core.input_policy import InputPolicy
from rsg.core.observation import Frame, ObsChannel, Observation, Reading, ScreenType
from rsg.core.stamp import Stamp
from rsg.shell.capture import ScreenCapture
from rsg.shell.input import InputController
from rsg.shell.killswitch import KillSwitch
from rsg.shell.pause import FrozenFrameConfirmer, PauseCheck, judge_paused, judge_running
from rsg.shell.window import GameWindow

from .actuator import PixelActuator
from .events import UnexpectedPause
from .view import PAUSE_SCREENS, PixelView

log = logging.getLogger(__name__)

OBSERVE_CHANNELS: frozenset[ObsChannel] = frozenset({ObsChannel.F3, ObsChannel.SCREEN})


class PixelBody(ComposedBody):
    """The PixelBody. Build it with :func:`rsg.bodies.pixel.build_pixel_body`."""

    def __init__(
        self,
        *,
        capabilities: BodyCapabilities,
        actuator: PixelActuator,
        sources: Sequence[ObservationSource],
        clock: GameClock,
        frame_source: ScreenCapture,
        window: GameWindow,
        controller: InputController,
        view: PixelView,
        confirmer: FrozenFrameConfirmer,
        kill_switch: KillSwitch | None = None,
        input_policy: InputPolicy | None = None,
        known_widgets: frozenset[str] | None = None,
        publish: Callable[[Any], Any] | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        watchdog_interval_s: float = 0.25,
    ) -> None:
        super().__init__(
            kind=BodyKind.PIXEL,
            capabilities=capabilities,
            actuator=actuator,
            sources=sources,
            clock=clock,
            frame_source=frame_source,
            input_policy=input_policy,
            known_widgets=known_widgets,
        )
        self.actuator = actuator
        self.capture_source = frame_source
        self.window = window
        self.controller = controller
        self.view = view
        self.confirmer = confirmer
        self.kill_switch = kill_switch
        self._publish = publish
        self._sleep = sleep
        self._watchdog_interval = watchdog_interval_s
        self._watchdog: asyncio.Task[Any] | None = None
        self._by_channel: dict[ObsChannel, ObservationSource] = {s.channel: s for s in sources}
        self.last_frame: Frame | None = None
        self.last_pause_check: PauseCheck | None = None
        self._unexpected_reported = False
        frame_source.add_meta_provider(view.frame_meta)
        actuator.observe = self.observe
        actuator.has_screen_channel = ObsChannel.SCREEN in self._by_channel

    # -- lifecycle -----------------------------------------------------------------------------------------
    async def start(self) -> None:
        """Locate exactly one game window, start the kill switch, the watchdog and audio."""
        self.window.locate()
        self.bind_target_process()
        if self.kill_switch is not None:
            self.kill_switch.start(asyncio.get_running_loop())
        if self._watchdog is None:
            self._watchdog = asyncio.get_running_loop().create_task(self.controller.run_watchdog(self._watchdog_interval))
        for src in self._by_channel.values():
            start = getattr(src, "start", None)
            if start is not None:
                await start()
        await super().start()

    async def stop(self) -> None:
        try:
            await super().stop()
        finally:
            if self._watchdog is not None:
                self._watchdog.cancel()
                try:
                    await self._watchdog
                except (asyncio.CancelledError, Exception):
                    pass
                self._watchdog = None
            if self.kill_switch is not None:
                self.kill_switch.stop()
            for src in self._by_channel.values():
                stop = getattr(src, "stop", None)
                if stop is not None:
                    try:
                        await stop()
                    except Exception:
                        log.exception("stopping %s failed", getattr(src, "source_id", src))
            self.capture_source.close()

    def bind_target_process(self) -> int | None:
        """Aim the backend's focus-loss key-ups at the game window's process (when it supports it)."""
        if not self.window.located:
            return None
        pid = self.window.geometry().window.owner_pid
        if hasattr(self.controller.backend, "target_pid"):
            self.controller.backend.target_pid = pid
        return pid

    def source(self, channel: ObsChannel) -> ObservationSource | None:
        """The observation source serving ``channel`` (None when the body has none)."""
        return self._by_channel.get(channel)

    def bind_lock(self, lock: Any) -> None:
        """Give the kill switch the run's BodyLock (OPERATOR preemption)."""
        if self.kill_switch is not None:
            self.kill_switch.bind_lock(lock)

    def declare_fov(self, fov_deg: float) -> None:
        """The FOV option now in force (after the settings procedure switched it)."""
        if not 1.0 <= fov_deg < 179.0:
            raise ValueError("FOV out of range")
        self.view.fov_deg = float(fov_deg)

    # -- perception ----------------------------------------------------------------------------------------
    async def _read_sources(self, frame: Frame | None, stamp: Stamp, sources: Iterable[ObservationSource]) -> dict[ObsChannel, Reading[Any]]:
        srcs = list(sources)

        async def one(src: ObservationSource) -> Reading[Any]:
            try:
                return await src.read(frame, stamp)
            except NotConfigured as exc:
                return Reading.unavailable(provenance=src.provenance, stamp=stamp, source=src.source_id, detail=str(exc))
            except Exception as exc:  # perception degrades to UNKNOWN, never crashes the body
                log.exception("observation source %s failed", src.source_id)
                return Reading.unknown(provenance=src.provenance, stamp=stamp, source=src.source_id, detail=repr(exc))

        readings = await asyncio.gather(*(one(s) for s in srcs))
        return {s.channel: r for s, r in zip(srcs, readings)}

    def _observation(self, frame: Frame | None, stamp: Stamp, readings: dict[ObsChannel, Reading[Any]]) -> Observation:
        return Observation(frame_id=frame.frame_id if frame is not None else None, stamp=stamp, body_kind=self.kind.value, readings=readings)

    def _after(self, obs: Observation, frame: Frame | None) -> None:
        if frame is not None:
            self.last_frame = frame
        self.view.update(obs, frame)
        scr = obs.screen.value_or_none() if ObsChannel.SCREEN in obs.readings else None
        if scr is not None:
            self._last_screen = scr.screen.value
            self._check_unexpected(scr.screen)

    def _check_unexpected(self, screen: ScreenType) -> None:
        if screen in PAUSE_SCREENS and not self.clock.paused and not self.view.pause_request_active():
            if not self._unexpected_reported and self._publish is not None:
                self._publish(UnexpectedPause(screen=screen.value, clock_paused=self.clock.paused))
            self._unexpected_reported = True
        elif screen is ScreenType.IN_GAME:
            self._unexpected_reported = False

    def _blind(self, srcs: Iterable[ObservationSource], exc: Exception) -> Observation:
        """No frame (window gone / resized): every channel UNAVAILABLE, keys released."""
        self.controller.release_all(f"capture failed: {exc}", focused=False)
        stamp = self.clock.stamp(None)
        readings = {s.channel: Reading.unavailable(provenance=s.provenance, stamp=stamp, source=s.source_id, detail=f"no frame: {exc}") for s in srcs}
        return self._observation(None, stamp, readings)

    async def capture(self) -> Observation:
        """Grab a frame and read every source. A lost window degrades to UNAVAILABLE readings."""
        try:
            frame = await self.capture_source.grab()
        except Unavailable as exc:
            return self._blind(self._by_channel.values(), exc)
        stamp = self.clock.stamp(frame.frame_id)
        readings = await self._read_sources(frame, stamp, self._by_channel.values())
        obs = self._observation(frame, stamp, readings)
        self._after(obs, frame)
        return obs

    async def observe(self, channels: frozenset[ObsChannel] = OBSERVE_CHANNELS) -> Observation:
        """A fresh frame read by the given sources only (default F3 + SCREEN)."""
        srcs = [s for c, s in self._by_channel.items() if c in channels]
        try:
            frame = await self.capture_source.grab()
        except Unavailable as exc:
            return self._blind(srcs, exc)
        stamp = self.clock.stamp(frame.frame_id)
        readings = await self._read_sources(frame, stamp, srcs)
        obs = self._observation(frame, stamp, readings)
        self._after(obs, frame)
        return obs

    # -- pause confirmation --------------------------------------------------------------------------------
    async def _screen_of(self, frame: Frame) -> Any:
        src = self._by_channel.get(ObsChannel.SCREEN)
        if src is None:
            return None
        stamp = self.clock.stamp(frame.frame_id)
        reading = (await self._read_sources(frame, stamp, [src]))[ObsChannel.SCREEN]
        obs = self._observation(frame, stamp, {ObsChannel.SCREEN: reading})
        self._after(obs, frame)
        return reading.value_or_none()

    def _no_frame(self, exc: Exception) -> PauseCheck:
        self.controller.release_all(f"capture failed: {exc}", focused=False)
        check = PauseCheck(False, None, None, f"no frame: {exc}")
        self.last_pause_check = check
        return check

    async def check_paused(self) -> PauseCheck:
        """Sample frames, read the screen, and judge (pause screen shown AND world frozen)."""
        await self._sleep(self.confirmer.tuning.settle_s)
        try:
            frames = await self.confirmer.sample(self.capture_source.grab, sleep=self._sleep)
        except Unavailable as exc:
            return self._no_frame(exc)
        screen = await self._screen_of(frames[-1])
        verdict = self.confirmer.verdict(frames, exclude_rects=self.view.exclusion_rects())
        check = judge_paused(screen, verdict, self.view.pause_requested)
        self.last_pause_check = check
        return check

    async def check_running(self) -> PauseCheck:
        await self._sleep(self.confirmer.tuning.settle_s)
        try:
            frame = await self.capture_source.grab()
        except Unavailable as exc:
            return self._no_frame(exc)
        check = judge_running(await self._screen_of(frame))
        self.last_pause_check = check
        return check

    async def confirm_paused(self) -> bool:
        return (await self.check_paused()).confirmed

    async def confirm_running(self) -> bool:
        return (await self.check_running()).confirmed


__all__ = ["OBSERVE_CHANNELS", "PixelBody"]
