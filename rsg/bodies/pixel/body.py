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
  game window's process;
* starts and stops a background-input backend (``start_input`` / ``stop_input``,
  :class:`~rsg.shell.mod_input.ModInputBackend`: engage / release and disengage the mod);
* offers :meth:`PixelBody.capture_motor`, the motor fast path (walking): F3 / HUD / death read on
  a GUI-resolution frame (:mod:`rsg.perception.fast`, ~10 ms) while every other source runs on a
  full frame in a worker thread at its own pace; the fast observation carries the latest full
  read's slower channels and that read as :attr:`~rsg.core.observation.Observation.hazard_source`.

Pause confirmation never raises: without a frame (window gone or changed) it answers "not
confirmed" with the reason, and releases every key, like :meth:`PixelBody.capture`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import time
from collections import deque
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
from .view import CONTAINER_SCREENS, PAUSE_SCREENS, PixelView

log = logging.getLogger(__name__)

OBSERVE_CHANNELS: frozenset[ObsChannel] = frozenset({ObsChannel.F3, ObsChannel.SCREEN})


def hotbar_from_full(fast: Reading[Any] | None, slow: Observation | None) -> Reading[Any] | None:
    """The fast HUD reading with each hotbar slot it could not match taken from the latest full read (``slow``, already
    checked fresh), or None when there is nothing to fill. At GUI scale 2 a block item's icon is drawn at full resolution,
    not pixel-doubled, so the GUI-resolution image loses it: on the cloud machine (2026-10-22) dirt, cobblestone and
    planks read UNKNOWN on every fast read while the full frame read them, and shelter refused "no cobblestone in the
    hotbar" at 3 HP with 64 in slot 2."""
    from rsg.core.items import SlotState

    if fast is None or slow is None:
        return None
    sr = slow.readings.get(ObsChannel.HUD)
    fh, sh = fast.value, (sr.value if sr is not None else None)
    if fh is None or sh is None or len(fh.hotbar) != 9 or len(sh.hotbar) != 9:
        return None
    slots = [b if a.state is SlotState.UNKNOWN and b.state is not SlotState.UNKNOWN else a for a, b in zip(fh.hotbar, sh.hotbar)]
    if all(x is a for x, a in zip(slots, fh.hotbar)):
        return None
    return fast.model_copy(update={"value": fh.model_copy(update={"hotbar": tuple(slots)})})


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
        motor_fast: Any = None,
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
        self.last_motor_frame: Frame | None = None  # the motor fast path's GUI-resolution frame
        self.last_pause_check: PauseCheck | None = None
        self._unexpected_reported = False
        self.auto_resume_unexpected = False
        """Resume a pause screen nobody owns (the clock running, no pause request active). Off by
        default; the live segment agent turns it on, and off again before it leaves the game
        paused on purpose. Live 2026-10-06 (S1 attempt 1): a move-pause-check pause that took
        effect after its confirmation had given up left the world frozen behind the controller's
        back; every later input went to the pause screen and the attempt stalled for minutes."""
        self.auto_resume_delay_s = 0.6
        self.keep_f3_open = False
        """Re-open the F3 overlay when captures keep reading it closed in game (``client.f3_open``).
        Off by default; the live segment agent turns it on. Live micro-bench 2026-10-06 (T1, snowy
        anchors): a pause chord left the overlay closed mid-skill, the skill failed
        ``motor.f3_unreadable``, and every later F3+Esc pause went unconfirmed (the menu-free
        "Game paused" label over snow is not classified): the attempt froze for minutes."""
        self._f3_heal_held: bool | None = None  # keep_f3_open saved while set_f3_heal(False) holds it off
        self.f3_heal_after_s = 0.25  # closed for at least this long (two or more captures) before a tap
        self.f3_heal_min_interval_s = 3.0  # at most one F3 tap per interval (a misread never toggles in a loop)
        self.f3_heals = 0
        self._f3_closed_since: float | None = None
        self._f3_last_heal: float | None = None
        self.auto_resumes = 0
        self._resume_task: asyncio.Task[Any] | None = None
        frame_source.add_meta_provider(view.frame_meta)
        actuator.observe = self.observe
        actuator.has_screen_channel = ObsChannel.SCREEN in self._by_channel
        # -- motor fast path (capture_motor) --
        self.motor_fast = motor_fast
        """:class:`rsg.perception.fast.MotorFastPath` (None: ``capture_motor`` captures fully)."""
        self.motor_slow_period_s = 0.2
        """Least wall time between two full reads started by the fast path (0: whenever the worker is
        idle). Live W1 2026-10-06: a worker kept busy (full read ~60 ms) doubled the fast read
        (p50 22 ms instead of ~11) through the interpreter lock; at 5 Hz the hazard view is at most
        ~0.3 s old and the motor loop keeps its budget."""
        self.offload_reads = False
        """Run every full read (``capture``, ``observe``, the pause checks' screen reads) in the
        perception worker thread instead of the event loop. Live W1 2026-10-06: the agent's own
        perception tick kept calling ``capture`` while walking; each full read (~150 ms) blocked the
        event loop, so the walk's fast reads and key updates waited (fast read p90 30-40 ms, grab
        p90 45 ms). Off by default (sources bound to the event loop); on for the real stack."""
        self.motor_slow_max_age_s = 1.0
        """A full read older than this is not merged: its channels read UNKNOWN in fast observations."""
        self._slow_exec: concurrent.futures.ThreadPoolExecutor | None = None
        self._slow_future: concurrent.futures.Future[Any] | None = None
        self._slow_pending: tuple[Frame, Stamp, float] | None = None
        self._slow_obs: Observation | None = None  # the latest full read (capture() or the worker)
        self._slow_wall: float | None = None  # its frame's wall time
        self._motor_geo: Any = None  # FrameGeometry of the latest full read (origin, size, GUI scale)
        self._full_geo: Any = None  # the geometry decided by the last _read_full
        self.motor_stats: dict[str, Any] = {
            "fast": 0, "fallbacks": 0, "stale": 0, "slow": 0,
            "fast_ms": deque(maxlen=2000), "grab_ms": deque(maxlen=2000), "slow_ms": deque(maxlen=2000), "slow_age_ms": deque(maxlen=2000),
        }

    # -- lifecycle -----------------------------------------------------------------------------------------
    async def start(self) -> None:
        """Locate exactly one game window, start the kill switch, the watchdog and audio."""
        self.window.locate()
        self.bind_target_process()
        start_input = getattr(self.controller.backend, "start_input", None)
        if start_input is not None:
            await start_input()  # background input (rsg.shell.mod_input): connect and engage the mod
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
        self.auto_resume_unexpected = False
        if self._resume_task is not None and not self._resume_task.done():
            self._resume_task.cancel()
        if self._slow_exec is not None:
            ex, self._slow_exec = self._slow_exec, None
            await asyncio.to_thread(ex.shutdown, True, cancel_futures=True)
            self._slow_future = None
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
            stop_input = getattr(self.controller.backend, "stop_input", None)
            if stop_input is not None:
                try:
                    await stop_input()  # background input: release everything and disengage
                except Exception:
                    log.exception("stopping the input backend failed")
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
            if scr.screen is not ScreenType.IN_GAME:
                self.actuator.note_cursor_released()

    def _check_unexpected(self, screen: ScreenType) -> None:
        if screen in PAUSE_SCREENS and not self.clock.paused and not self.view.pause_request_active():
            if not self._unexpected_reported and self._publish is not None:
                self._publish(UnexpectedPause(screen=screen.value, clock_paused=self.clock.paused))
            self._unexpected_reported = True
            if self.auto_resume_unexpected and (self._resume_task is None or self._resume_task.done()):
                try:
                    self._resume_task = asyncio.get_running_loop().create_task(self._resume_unexpected())
                except RuntimeError:  # no running loop (synchronous caller): nothing to schedule
                    pass
        elif screen is ScreenType.IN_GAME:
            self._unexpected_reported = False

    def _unowned_pause(self, screen: ScreenType | None) -> bool:
        return screen in PAUSE_SCREENS and not self.clock.paused and not self.view.pause_request_active()

    async def _resume_unexpected(self) -> None:
        """Wait ``auto_resume_delay_s`` (a pause being taken right now becomes owned), look again,
        and resume when the pause screen is still unowned. Never raises."""
        try:
            await self._sleep(self.auto_resume_delay_s)
            if not self.auto_resume_unexpected:
                return
            obs = await self.observe(frozenset({ObsChannel.SCREEN}))
            scr = obs.screen.value_or_none()
            if scr is None or not self._unowned_pause(scr.screen) or not self.auto_resume_unexpected:
                return
            r = await self.actuator.resume()
            self.auto_resumes += 1
            log.warning("resumed an unowned pause screen (%s): %s", scr.screen.value, getattr(r, "reason", None) or "ok")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - recovery only; the next action reports what is wrong
            log.exception("resuming an unowned pause failed")

    def _blind(self, srcs: Iterable[ObservationSource], exc: Exception) -> Observation:
        """No frame (window gone / resized): every channel UNAVAILABLE, keys released."""
        self.controller.release_all(f"capture failed: {exc}", focused=False)
        stamp = self.clock.stamp(None)
        readings = {s.channel: Reading.unavailable(provenance=s.provenance, stamp=stamp, source=s.source_id, detail=f"no frame: {exc}") for s in srcs}
        return self._observation(None, stamp, readings)

    async def _operator_wait(self) -> bool:
        """Captures wait while the operator pause gate is closed: the window region would show
        the operator's own screen (perception junk, private frames in the evidence), and the
        first capture after the pause is a fresh one taken by the coordinator before the agent
        acts again (rsg.bodies.pixel.operator).

        Returns False when the kill switch fired during the wait (the caller grabs nothing and
        returns a blind observation, so a kill while paused never hangs the run). Inside the
        coordinator's resume sequence (an exemption) a fresh pause aborts with OperatorPaused."""
        gate = getattr(self.controller, "operator_gate", None)
        if gate is not None and self.controller.operator_closed():
            if getattr(gate, "exempt_active", lambda: None)() is not None:
                from rsg.shell.operator_pause import OperatorPaused

                raise OperatorPaused(f"operator pause during {gate.exempt_active()}")
            await gate.wait_open(cancel=lambda: self.controller.killed)
            if self.controller.killed and self.controller.operator_closed():
                return False
        return True

    async def _await_turn_render(self) -> None:
        """Wait until a turn the body sent can have rendered (``turned_wall + turn_latency_s``).

        Every reading of a frame captured earlier still shows the OLD facing (live run
        2026-10-06: the first capture after a mouse move, ~10 ms later, read the pre-turn F3
        facing while the server already had the new one, so ``look_to`` "converged" on stale
        reads). The view's facing filter only protects the actuator's cached facing; callers
        that read ``Observation.f3`` (the motor primitives) need the frame itself to be late
        enough. At most ``turn_latency_s`` per capture, and only right after a turn. Tapped
        keys (hotbar selection: the HUD kept the old slot for up to ~70 ms) wait
        ``input_latency_s`` the same way.
        """
        ready = self.view.render_ready_at()
        if ready is None:
            return
        wait = ready - self.view.wall()
        if wait > 0:
            await self._sleep(wait)
        floor = getattr(self.capture_source, "frames_not_before", None)
        if floor is not None:  # a frame captured earlier, though fresh, can predate the input on a slow client
            floor((time.time() - (self.view.wall() - ready)) * 1000.0)

    async def capture(self) -> Observation:
        """Grab a frame and read every source. A lost window degrades to UNAVAILABLE readings.

        A capture requested right after a camera turn waits until the turn can have rendered."""
        if not await self._operator_wait():
            return self._blind(self._by_channel.values(), Unavailable("operator kill while the operator pause is on: no frame grabbed"))
        await self._await_turn_render()
        try:
            frame = await self.capture_source.grab()
        except Unavailable as exc:
            return self._blind(self._by_channel.values(), exc)
        stamp = self.clock.stamp(frame.frame_id)
        readings = await self._read_full(frame, stamp, self._by_channel.values())  # never concurrent with a worker read
        obs = self._observation(frame, stamp, readings)
        self._after(obs, frame)
        self._adopt_full(obs, frame, self._full_geo)  # decided in the thread that read the frame
        if await self._park_centred_cursor():
            return await self.capture()
        if self.keep_f3_open and await self._heal_f3(obs):
            return await self.capture()
        return obs

    def set_f3_heal(self, on: bool) -> None:
        """Hold the F3 auto-heal off (False) while a skill drives the debug screen itself, and give it back (True).
        Live 2026-10-16: pie_scan's Shift+F3 closes an open debug screen for a moment before reopening it with the
        chart, and the heal pressed F3 in between (debug back on, no chart): 0 of 2 scans read a chart."""
        if not on:
            if self._f3_heal_held is None:
                self._f3_heal_held = self.keep_f3_open
            self.keep_f3_open = False
            self._f3_closed_since = None
        elif self._f3_heal_held is not None:
            self.keep_f3_open, self._f3_heal_held = self._f3_heal_held, None

    async def _heal_f3(self, obs: Observation) -> bool:
        """Tap F3 when the overlay has read "not visible" in game (no screen open, the world
        running, no pause being taken) for ``f3_heal_after_s``; at most once per
        ``f3_heal_min_interval_s``. True when F3 was tapped (the caller captures again)."""
        r = obs.readings.get(ObsChannel.F3)
        if r is None:
            return False
        if r.value_or_none() is not None:
            self._f3_closed_since = None
            return False
        if (r.detail or "") != "F3 overlay not visible":
            return False  # unreadable for another reason (a toast, a dim): never toggle blindly
        sr = obs.readings.get(ObsChannel.SCREEN)
        scr = sr.value_or_none() if sr is not None else None
        if scr is None or scr.screen is not ScreenType.IN_GAME or self.clock.paused or self.view.pause_request_active():
            self._f3_closed_since = None
            return False
        now = self.view.wall()
        if self._f3_closed_since is None:
            self._f3_closed_since = now
            return False
        if now - self._f3_closed_since < self.f3_heal_after_s:
            return False
        if self._f3_last_heal is not None and now - self._f3_last_heal < self.f3_heal_min_interval_s:
            return False
        from rsg.core.input_policy import Chord

        self._f3_last_heal, self._f3_closed_since = now, None
        res = await self.actuator.press_chord(Chord.F3)
        self.f3_heals += 1
        log.warning("the F3 overlay read closed in game for %.1f s: pressed F3 (%s)", self.f3_heal_after_s, "ok" if getattr(res, "ok", False) else getattr(res, "reason", "?"))
        return bool(getattr(res, "ok", False))

    async def _park_centred_cursor(self) -> bool:
        """A container screen just opened (by a block use, the inventory key or the client) and
        the client centred the cursor on it: move the cursor to ``screen.neutral`` so the
        hovered slot's highlight and tooltip do not hide a slot from the next read (live run
        2026-10-06: the crafting table's main slot 14 and the inventory's slot 13). Cursor
        motion only, no click; never raises (a focus loss is reported by the next action)."""
        v = self.view
        st = v.screen
        if not v.cursor_centred or st is None or st.screen not in CONTAINER_SCREENS:
            return False
        try:
            return await self.actuator.park_cursor(st)
        except Exception:  # noqa: BLE001 - hygiene only; the read stands as it is
            log.debug("cursor park failed", exc_info=True)
            v.cursor_centred = False
            return False

    async def observe(self, channels: frozenset[ObsChannel] = OBSERVE_CHANNELS) -> Observation:
        """A fresh frame read by the given sources only (default F3 + SCREEN)."""
        srcs = [s for c, s in self._by_channel.items() if c in channels]
        if not await self._operator_wait():
            return self._blind(srcs, Unavailable("operator kill while the operator pause is on: no frame grabbed"))
        await self._await_turn_render()
        try:
            frame = await self.capture_source.grab()
        except Unavailable as exc:
            return self._blind(srcs, exc)
        stamp = self.clock.stamp(frame.frame_id)
        readings = await self._read_full(frame, stamp, srcs)
        obs = self._observation(frame, stamp, readings)
        self._after(obs, frame)
        if ObsChannel.SCREEN in channels and await self._park_centred_cursor():
            return await self.observe(channels)
        if self.keep_f3_open and ObsChannel.F3 in channels and await self._heal_f3(obs):
            return await self.observe(channels)
        return obs

    async def read_frame(self, frame: Frame, channels: frozenset[ObsChannel] = OBSERVE_CHANNELS) -> Observation:
        """Read the given sources on a frame grabbed earlier (the instant survey sweep grabs every
        view first and analyses afterwards). The view state is not touched: the frame may be older
        than the latest capture."""
        srcs = [s for c, s in self._by_channel.items() if c in channels]
        stamp = self.clock.stamp(frame.frame_id)
        readings = await self._read_full(frame, stamp, srcs)
        return self._observation(frame, stamp, readings)

    def quick_views(self) -> Any:
        """The instant survey port (:class:`rsg.bodies.pixel.sweep.ModQuickViews`) when this body
        turns through the practice mod's input and reads the mod's frames; else None."""
        from .sweep import ModQuickViews

        return ModQuickViews.for_body(self)

    # -- motor fast path -----------------------------------------------------------------------------------
    def _geometry_of(self, frame: Frame) -> Any:
        """The game image's origin, size and GUI scale in ``frame`` (the overlay context's decision)."""
        src = self._by_channel.get(ObsChannel.F3)
        ctx = getattr(src, "ctx", None)
        geometry_for = getattr(ctx, "geometry_for", None)
        if geometry_for is None:
            return None
        try:
            return geometry_for(frame)
        except Exception:  # noqa: BLE001 - no geometry: the fast path stays off until a full read gives one
            log.debug("geometry decision failed", exc_info=True)
            return None

    def _adopt_full(self, obs: Observation, frame: Frame, geo: Any) -> None:
        """A full read (``capture`` or the worker) becomes the fast path's slow observation."""
        if self._slow_wall is not None and frame.wall < self._slow_wall:
            return  # never replace a newer full read with an older one
        self._slow_obs, self._slow_wall = obs, frame.wall
        if geo is not None and getattr(geo, "scale", 0):
            self._motor_geo = geo

    async def _read_full(self, frame: Frame, stamp: Stamp, srcs: Iterable[ObservationSource]) -> dict[ObsChannel, Reading[Any]]:
        """A full read of ``srcs``: in the worker thread when ``offload_reads`` (FIFO with the motor
        path's slow reads, so the sources are never used by two threads), else in the event loop."""
        await self._slow_idle()
        srcs = list(srcs)
        if not self.offload_reads:
            readings = await self._read_sources(frame, stamp, srcs)
            self._full_geo = self._geometry_of(frame)
            return readings
        if self._slow_exec is None:
            self._slow_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="rsg-slow-perception")
        readings, self._full_geo, _ = await asyncio.wrap_future(self._slow_exec.submit(self._slow_read, frame, stamp, srcs))
        return readings

    async def _slow_idle(self) -> None:
        """Wait for a running worker read to finish (and adopt it): the sources are single-threaded."""
        fut = self._slow_future
        if fut is not None and not fut.done():
            try:
                await asyncio.wrap_future(fut)
            except Exception:  # noqa: BLE001 - reported by _collect_slow
                pass
        self._collect_slow()

    def _slow_read(self, frame: Frame, stamp: Stamp, srcs: list[ObservationSource]) -> tuple[dict[ObsChannel, Reading[Any]], Any, float]:
        """Worker thread: every source on the full frame (own event loop), then the geometry."""
        t0 = time.perf_counter()
        loop = asyncio.new_event_loop()
        try:
            readings = loop.run_until_complete(self._read_sources(frame, stamp, srcs))
        finally:
            loop.close()
        return readings, self._geometry_of(frame), (time.perf_counter() - t0) * 1000.0

    def _slow_submit(self, frame: Frame, stamp: Stamp) -> None:
        if self._slow_exec is None:
            self._slow_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="rsg-slow-perception")
        self._slow_pending = (frame, stamp, self.view.wall())
        self._slow_future = self._slow_exec.submit(self._slow_read, frame, stamp, list(self._by_channel.values()))

    def _collect_slow(self) -> None:
        """Adopt a finished worker read: the slow observation, the frame size and the screen state
        (unexpected pauses are noticed at this pace while walking); never its older facing."""
        fut = self._slow_future
        if fut is None or not fut.done() or self._slow_pending is None:
            return
        frame, stamp, _ = self._slow_pending
        self._slow_future, self._slow_pending = None, None
        try:
            readings, geo, ms = fut.result()
        except Exception:  # noqa: BLE001 - perception degrades; the next full read retries
            log.exception("slow perception read failed")
            return
        obs = self._observation(frame, stamp, readings)
        self.motor_stats["slow"] += 1
        self.motor_stats["slow_ms"].append(ms)
        screen_only = {ObsChannel.SCREEN: readings[ObsChannel.SCREEN]} if ObsChannel.SCREEN in readings else {}
        self._after(self._observation(frame, stamp, screen_only), frame)
        self._adopt_full(obs, frame, geo)

    async def capture_motor(self) -> Observation:
        """The motor fast path (walking): see the module docstring and :mod:`rsg.perception.fast`.

        One grab per call: the GUI-resolution picture (from the practice mod directly, else reduced
        from the full frame) is read for F3, HUD and death right here; when the worker is idle the
        full frame is handed to it for every other source. The observation merges the latest full
        read (at most ``motor_slow_max_age_s`` old; else those channels read UNKNOWN) and names it
        as ``hazard_source``. Falls back to :meth:`capture` before the first full read (no geometry
        yet) and when the fast F3 has no position or facing (2 of 79 live T1 frames: a bright scene
        under the XYZ line). Waits for the operator pause and for a sent turn to render, like
        :meth:`capture`."""
        fast = self.motor_fast
        if fast is None or self._motor_geo is None or self._slow_obs is None:
            return await self.capture()
        if not await self._operator_wait():
            return self._blind(self._by_channel.values(), Unavailable("operator kill while the operator pause is on: no frame grabbed"))
        await self._await_turn_render()
        self._collect_slow()
        geo = self._motor_geo
        now = self.view.wall()
        want_full = self._slow_future is None and (self._slow_wall is None or now - self._slow_wall >= self.motor_slow_period_s)
        t0 = time.perf_counter()
        try:
            full, gui = await self.capture_source.grab_motor(int(geo.scale), origin=(int(geo.x), int(geo.y)), size=(int(geo.w), int(geo.h)), full=want_full)
        except Unavailable as exc:
            return self._blind(self._by_channel.values(), exc)
        grab_ms = (time.perf_counter() - t0) * 1000.0
        stamp = self.clock.stamp(gui.frame_id)
        self.last_motor_frame = gui  # the fight loop tracks mobs on it (rsg.commander.fight): no full read per look
        if full is not None and want_full:
            self._slow_submit(full, stamp)
        fr = fast.read(gui.pixels, stamp, frame_id=gui.frame_id, wall=gui.wall)
        st = self.motor_stats
        st["fast"] += 1
        st["fast_ms"].append(fr.ms)
        st["grab_ms"].append(grab_ms)
        f3r = fr.readings.get(ObsChannel.F3)
        f3 = f3r.value_or_none() if f3r is not None else None
        if f3 is None or f3.xyz is None or f3.facing is None:
            st["fallbacks"] += 1
            return await self.capture()
        self._collect_slow()
        slow = self._slow_obs
        age = (gui.wall - self._slow_wall) if self._slow_wall is not None else None
        readings: dict[ObsChannel, Reading[Any]] = {}
        if slow is not None and age is not None and age <= self.motor_slow_max_age_s:
            st["slow_age_ms"].append(max(0.0, age) * 1000.0)
            readings.update({ch: r for ch, r in slow.readings.items() if ch not in fr.readings})
        else:
            st["stale"] += 1
            slow = None
            for ch, src in self._by_channel.items():
                if ch not in fr.readings:
                    readings[ch] = Reading.unknown(provenance=src.provenance, stamp=stamp, source=src.source_id, detail=f"motor fast path: no full read within {self.motor_slow_max_age_s:g} s")
        readings.update(fr.readings)
        filled = hotbar_from_full(readings.get(ObsChannel.HUD), slow)
        if filled is not None:
            readings[ObsChannel.HUD] = filled
            st["hotbar_filled"] = st.get("hotbar_filled", 0) + 1
        obs = Observation(frame_id=gui.frame_id, stamp=stamp, body_kind=self.kind.value, readings=readings, hazard_source=slow)
        self.view.update(self._observation(None, stamp, {ObsChannel.F3: f3r}), None, seen=PixelView._captured_at(gui))
        return obs

    def client_fps(self) -> float | None:
        """The frame rate the client reports through the practice mod's input heartbeat (None for other backends)."""
        st = getattr(getattr(self.controller, "backend", None), "status", None) or {}
        v = st.get("fps") if isinstance(st, dict) else None
        return float(v) if isinstance(v, (int, float)) and v > 0 else None

    def motor_report(self) -> dict[str, Any]:
        """Fast-path counters and latency percentiles (ms) for the bench."""
        st = self.motor_stats

        def q(xs: Any, f: float) -> float | None:
            v = sorted(xs)
            return round(v[min(len(v) - 1, int(f * len(v)))], 2) if v else None

        out: dict[str, Any] = {k: st[k] for k in ("fast", "fallbacks", "stale", "slow")}
        for k in ("fast_ms", "grab_ms", "slow_ms", "slow_age_ms"):
            out[k] = {"p50": q(st[k], 0.5), "p90": q(st[k], 0.9), "n": len(st[k])}
        return out

    # -- pause confirmation --------------------------------------------------------------------------------
    async def _screen_of(self, frame: Frame) -> Any:
        src = self._by_channel.get(ObsChannel.SCREEN)
        if src is None:
            return None
        stamp = self.clock.stamp(frame.frame_id)
        reading = (await self._read_full(frame, stamp, [src]))[ObsChannel.SCREEN]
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
