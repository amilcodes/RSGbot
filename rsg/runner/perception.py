"""The perception pump: ``Body.capture() -> extras -> WorldModel.update -> WorldView``.

The WorldModel is the single writer of views, but it does not capture by itself. The runner
owns the loop (docs/ARCHITECTURE.md section 8). :class:`PerceptionPump` is the
``WorldViewProvider`` the executive, the skills and the strategist read through, and it
makes sure the WorldModel sees *every* observation the body produces:

* **Capture tap.** Motor primitives capture straight from the body (``LeasedBody.capture``
  calls the raw body's ``capture``). The pump replaces the raw body's ``capture`` with a tap
  that feeds each observation through the extras hub into ``WorldModel.update`` before it is
  returned, so the WorldModel never misses a death frame or a portal transit that a skill
  saw. (Core has no observation listener on ``ComposedBody``; see the core change request
  in docs/modules/runner.md.)
* **Pull mode** (deterministic bodies, SimBody): ``next_view`` captures once and returns the
  new view; game time only moves when a body action moves it. ``cycle_ticks`` lets the world
  run that many ticks per decision cycle while no lease is held (``idle``), which models the
  wall time a real client keeps running while the executive decides (a coded or random
  arbiter decides without a think pause). Without it a stepped simulator would freeze IGT
  between skill calls, and IGT-based cool-downs, the 1 Hz supervisor tick and the anti-stall
  clock could never advance across zero-tick calls.
* **Push mode** (PixelBody, StateBody): a background task captures at the perception cadence
  (``Layer.PERCEPTION``, 20 Hz) and ``next_view`` waits for the WorldModel's next view.

Each tap also screens the F3 column for the practice mod's announcement line (a ruleset run
is refused the moment one is seen; see :mod:`rsg.runner.preflight`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Literal

from rsg.core.body import ComposedBody
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.observation import Observation, ReadingStatus
from rsg.core.worldview import WorldView

from .extras import ExtrasHub

log = logging.getLogger(__name__)

__all__ = ["PerceptionPump", "PumpMode", "UnavailablePerceptionWatch"]

PumpMode = Literal["pull", "push"]
ObservationCheck = Callable[[Observation], Any]


class PerceptionPump:
    """``WorldViewProvider`` over a WorldModel that sees every capture of ``body``."""

    def __init__(
        self,
        body: ComposedBody,
        world_model: Any,
        hub: ExtrasHub | None = None,
        *,
        mode: PumpMode = "pull",
        latency: LatencyMonitor | None = None,
        cadence_hz: float = 20.0,
        checks: tuple[ObservationCheck, ...] = (),
        cycle_ticks: int = 0,
        idle: Callable[[], bool] | None = None,
    ) -> None:
        self.body = body
        self.world_model = world_model
        self.hub = hub or ExtrasHub()
        self.mode: PumpMode = mode
        self.latency = latency
        self.period_s = 1.0 / cadence_hz if cadence_hz > 0 else 0.05
        self.checks = tuple(checks)
        self.cycle_ticks = max(0, int(cycle_ticks))
        self.idle = idle
        self.cycle_ticks_spent = 0
        self.captures = 0
        self.update_errors = 0
        self._original: Callable[[], Awaitable[Observation]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self.last_capture_end: float | None = None
        self.pump_skips = 0

    # -- the tap ------------------------------------------------------------------------------------------
    def install(self) -> None:
        """Route every ``body.capture()`` through the WorldModel (idempotent)."""
        if self._original is not None:
            return
        original = self.body.capture
        self._original = original

        async def tapped() -> Observation:
            return await self._capture_through(original)

        self.body.capture = tapped  # type: ignore[method-assign]

    def uninstall(self) -> None:
        if self._original is not None:
            try:
                del self.body.capture  # type: ignore[attr-defined]  # back to the class method
            except AttributeError:
                self.body.capture = self._original  # type: ignore[method-assign]
            self._original = None

    async def _capture_through(self, capture: Callable[[], Awaitable[Observation]]) -> Observation:
        t0 = time.perf_counter()
        obs = await capture()
        self.captures += 1
        for check in self.checks:
            check(obs)
        try:
            enriched = self.hub.merge_into(obs, self.world_model.latest())
            self.world_model.update(enriched)
        except Exception:
            self.update_errors += 1
            raise
        finally:
            self.last_capture_end = time.monotonic()
            if self.latency is not None:
                self.latency.record(Layer.PERCEPTION, (time.perf_counter() - t0) * 1000.0)
        return obs

    async def capture(self) -> WorldView:
        """Capture once (through the tap) and return the WorldModel's newest view."""
        if self._original is None:
            await self._capture_through(self.body.capture)
        else:
            await self.body.capture()
        return self.world_model.latest()

    # -- WorldViewProvider ---------------------------------------------------------------------------------
    def latest(self) -> WorldView:
        return self.world_model.latest()

    async def next_view(self, after_seq: int, timeout_s: float | None = None) -> WorldView:
        if self.mode == "pull":
            if self.cycle_ticks and not self.body.clock.paused and (self.idle is None or self.idle()):
                await self.body.wait_ticks(self.cycle_ticks)
                self.cycle_ticks_spent += self.cycle_ticks
            view = await self.capture()
            if view.seq > after_seq:
                return view
            return self.world_model.latest()
        return await self.world_model.next_view(after_seq, timeout_s)

    async def refresh(self) -> WorldView:
        return await self.capture()

    # -- push mode ---------------------------------------------------------------------------------------------
    def start(self) -> None:
        """Push mode: capture at the perception cadence until :meth:`stop`."""
        if self.mode != "push" or self._task is not None:
            return
        self._stopped = False
        self._task = asyncio.create_task(self._loop(), name="runner.perception")

    async def _loop(self) -> None:
        """Capture at the cadence, but never back to back: the pump's own capture waits one period
        after ANY capture ended (a skill's tapped captures feed the WorldModel too). Live S1
        2026-10-06: under CPU load a capture took 300-900 ms, the old loop captured
        continuously and every skill snapshot queued behind it (a camera scan took minutes)."""
        while not self._stopped:
            last = self.last_capture_end
            if last is not None:
                gap = self.period_s - (time.monotonic() - last)
                if gap > 0:
                    if gap < self.period_s:
                        self.pump_skips += 1
                    await asyncio.sleep(gap)
                    continue
            try:
                await self.capture()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - perception trouble degrades to stale views, never a crash
                log.exception("perception capture failed")
                await asyncio.sleep(self.period_s)

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None


class UnavailablePerceptionWatch:
    """Observation check: a body whose every channel is UNAVAILABLE is an unconfigured body.

    The executive ends a run NOT_CONFIGURED only when skill outcomes are UNAVAILABLE, but the
    skills turn unavailable perception into FAILED ``*.perception_unknown`` before they act
    (cross-module note, docs/modules/runner.md), so a body built without its jar, weights or
    permissions would idle into a stall instead. After ``after`` consecutive captures in which
    every reading is UNAVAILABLE (never merely UNKNOWN), this publishes
    ``NotConfiguredEncountered`` with the sources' own detail and calls ``on_unconfigured``.
    """

    def __init__(self, bus: EventBus, on_unconfigured: Callable[[str], Any], *, after: int = 20, min_s: float = 0.0, wall: Callable[[], float] = time.monotonic) -> None:
        self.bus = bus
        self.on_unconfigured = on_unconfigured
        self.after = max(1, after)
        # and for at least this long: a client stalled for a while (a software renderer loading many chunks: live
        # 2026-10-22, over a minute without a frame) is not an unconfigured body
        self.min_s = float(min_s)
        self._wall = wall
        self._since: float | None = None
        self.streak = 0
        self.tripped = False

    def __call__(self, obs: Observation) -> None:
        if self.tripped:
            return
        readings = list(obs.readings.values())
        if not readings or any(r.status is not ReadingStatus.UNAVAILABLE for r in readings):
            self.streak = 0
            self._since = None
            return
        self.streak += 1
        now = self._wall()
        if self._since is None:
            self._since = now
        if self.streak < self.after or now - self._since < self.min_s:
            return
        self.tripped = True
        detail = next((r.detail for r in readings if r.detail), None) or "every perception channel is unavailable"
        self.bus.publish(NotConfiguredEncountered(component="perception", what_to_set=detail[:300]))
        self.on_unconfigured(detail)
