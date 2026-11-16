"""Lockstep (TAS-style) game time for the live harness (TRAINING only; arm flag ``commander.lockstep``).

The world stays frozen for the whole attempt: the owner-counted tick freezer (:class:`rsg.live.operator.
OracleTickFreezer`) holds a ``lockstep`` owner, so a think pause's resume never lets it run (the pauser's
``confirm_running`` already treats another owner's freeze as "this pause is over"). Game time passes only
when the body asks for it, as an exact ``tick.step``:

* a wait, a held move, a tap or a click (:class:`~rsg.shell.input.InputBatch` sleeps and
  :meth:`~rsg.bodies.pixel.actuator.PixelActuator.wait_ticks`): N ticks for N ticks asked;
* a motor read with keys held when no tick has passed since the previous read (a loop written for a
  running world, e.g. holding attack until a block breaks): one tick (:class:`~rsg.motor.context.
  MotorContext`).

Reads, camera turns (the practice mod applies them on the render thread, frozen) and the model's thinking
cost no game time. Before every step the input barrier makes sure each input event posted so far was
applied by the client's render thread, so the stepped tick sees it; steps run on their own oracle session
(a long step must not hold up the input lease's heartbeat or the director's samples).

Live micro-bench (scripts/bench_lockstep.py, 2026-10-18): a frozen turn 0 ticks and on screen within ~60 ms,
a 20-tick held walk exactly 20 ticks in 800 ms wall, a 1-tick step ~54 ms wall, attack held over stepped
ticks breaks a block, F5 needs a tick (key bindings are read on the client tick).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import traceback
from typing import Any, AsyncIterator, Callable, Awaitable

from rsg.core import TICKS_PER_SECOND

LOCKSTEP_OWNER = "lockstep"
EXTRA = "lockstep"  # SkillContext.extras key of the attempt's LockstepTicker
TICK_S = 1.0 / TICKS_PER_SECOND


class LockstepTicker:
    """Passes game time as exact tick steps after the input barrier."""

    def __init__(
        self,
        stepper: Any,
        input_backend: Any = None,
        *,
        max_step: int = 1200,
        barrier_timeout_s: float = 1.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        wall: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stepper = stepper
        self.input = input_backend
        self.max_step = max(1, int(max_step))
        self.barrier_timeout_s = barrier_timeout_s
        self._sleep = sleep
        self._wall = wall
        self.ticks = 0  # ticks stepped in all
        # a camera turn since the last tick: the game's own crosshair ray (F3 "Targeted Block", block breaking and
        # placing) uses the rotation of the last tick (Entity.getPitch(tickDelta 0) is prevPitch), so a read made
        # after a frozen turn sees the block hit at the OLD angle until one tick passes (live 2026-10-19 RSG-2: 111
        # of 143 DROP AHEAD stops read stale targets after the look-ahead's turns)
        self.turned = False
        self.steps = 0  # step requests (one per pass_ticks call, more when chunked)
        self.step_wall_s = 0.0
        self.barrier_wall_s = 0.0
        self.barrier_timeouts = 0
        self._lock = asyncio.Lock()
        self.freezer: Any = None  # the session's tick freezer (its ``lockstep`` owner): :meth:`running`
        self.free = False  # inside :meth:`running`: the world runs on its own, a wait is a sleep
        self.free_wall_s = 0.0
        self.watchdog_freezes = 0  # running(max_s=...) windows frozen by their wall-clock limit
        # RSG_LOCKSTEP_TRACE=1: (ticks, the rsg frames that asked) per step, in the attempt summary (where ticks go).
        # RSG_LOCKSTEP_TRACE=<file>: also every step as a JSON line there as it happens, with its step and barrier wall
        # ms (2026-11-16: actions ran ~5x slower than real time at ~2 ticks a step; which loops make the small steps)
        env = os.environ.get("RSG_LOCKSTEP_TRACE") or ""
        self.trace: list[tuple[int, str, float]] | None = [] if env else None
        self.trace_path: str | None = env if env not in ("", "0", "1") else None

    @staticmethod
    def ticks_for(seconds: float) -> int:
        """Ticks for a wait written in wall seconds (at least one: a tap must see a tick)."""
        return max(1, int(round(max(0.0, seconds) / TICK_S)))

    async def barrier(self) -> None:
        """Every input event posted so far is applied by the render thread (the mod's queue is empty)."""
        b = self.input
        if b is None:
            return
        t0 = self._wall()
        flush = getattr(b, "flush", None)
        if callable(flush):
            await flush(self.barrier_timeout_s)
        transport = getattr(b, "transport", None)
        call = getattr(transport, "call", None)
        if callable(call):
            while True:
                try:
                    st = await call("input.status", {})
                except Exception:  # noqa: BLE001 - the step still runs; a late event lands on the next tick
                    break
                if not isinstance(st, dict) or not st.get("queued"):
                    break
                if self._wall() - t0 > self.barrier_timeout_s:
                    self.barrier_timeouts += 1
                    break
                await self._sleep(0.004)
        self.barrier_wall_s += self._wall() - t0

    async def pass_ticks(self, n: int) -> int:
        """Run the world for exactly ``n`` ticks (lockstep, the reply after a frame shows the last one)."""
        n = int(n)
        if n <= 0:
            return 0
        if self.free:
            await self._sleep(n * TICK_S)
            self.ticks += n
            self.turned = False
            return n
        async with self._lock:
            tb = self._wall()
            started = time.time()
            await self.barrier()
            t0 = self._wall()
            left = n
            while left > 0:
                k = min(left, self.max_step)
                await self.stepper.step(k)
                self.steps += 1
                left -= k
            step_s = self._wall() - t0
            self.step_wall_s += step_s
            self.ticks += n
            self.turned = False
            if self.trace is not None:
                fr = [f"{f.filename.rsplit('/rsg/', 1)[-1]}:{f.lineno}:{f.name}" for f in traceback.extract_stack()[:-1] if '/rsg/' in f.filename and 'lockstep.py' not in f.filename]
                who = " < ".join(reversed(fr[-9:]))
                self.trace.append((n, who, round(started, 3)))
                if self.trace_path is not None:
                    self._trace_line({"t": round(started, 3), "n": n, "step_ms": round(step_s * 1000.0, 1), "barrier_ms": round((t0 - tb) * 1000.0, 1), "who": who})
        return n

    def _trace_line(self, row: dict[str, Any]) -> None:
        try:
            with open(self.trace_path or "", "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            self.trace_path = None  # a trace never stops a run

    @contextlib.asynccontextmanager
    async def running(self, max_s: float | None = None) -> AsyncIterator[bool]:
        """The world runs on its own inside the block (the ``lockstep`` freeze released, waits sleep) and is frozen
        again after it; yields whether it runs. For what needs client ticks in its frames: the F3 profiler chart shows
        each frame's own profile, and a lockstep frame has no tick in it, so the chart never lists "tick" (live
        2026-10-21 RSG-9: pie_scan failed both times in the Nether, "could not step into 'tick'").

        ``max_s``: the world is frozen again after this many wall seconds even while the block still runs (game time
        never outruns wall time, so at most 20 ticks a second). A cap the block checks itself needs its reads to return:
        live 2026-10-22 the frames stalled inside a pie_scan and the world ran 80 s with lava 0.8 blocks away."""
        fr = self.freezer
        if fr is None or self.free:
            yield self.free
            return
        async with self._lock:
            await fr.unfreeze(LOCKSTEP_OWNER)
            self.free = True
        t0 = self._wall()
        watchdog = asyncio.ensure_future(self._freeze_after(max_s)) if max_s is not None else None
        try:
            yield True
        finally:
            if watchdog is not None:
                watchdog.cancel()
            async with self._lock:
                if self.free:
                    self.free = False
                    await fr.freeze(LOCKSTEP_OWNER)
            self.free_wall_s += self._wall() - t0

    async def _freeze_after(self, s: float) -> None:
        await asyncio.sleep(max(0.0, s))
        async with self._lock:
            if self.free and self.freezer is not None:
                self.free = False
                await self.freezer.freeze(LOCKSTEP_OWNER)
                self.watchdog_freezes += 1

    def record(self) -> dict[str, Any]:
        return {
            "ticks": self.ticks,
            "free_wall_s": round(self.free_wall_s, 2),
            "watchdog_freezes": self.watchdog_freezes,
            "steps": self.steps,
            "step_wall_s": round(self.step_wall_s, 2),
            "barrier_wall_s": round(self.barrier_wall_s, 2),
            "barrier_timeouts": self.barrier_timeouts,
            **({"trace": self.trace[-400:]} if self.trace is not None else {}),
        }


class LockstepSession:
    """One attempt's lockstep: its own stepping session, the freezer's ``lockstep`` owner, the ticker on the
    body's input controller and in the skills' extras. :meth:`start` after setup (setup needs a running
    world), :meth:`stop` in the attempt's ``finally``."""

    def __init__(self, arena: Any, freezer: Any, ruleset: Any) -> None:
        self.arena = arena
        self.freezer = freezer
        self.ruleset = ruleset
        self.client: Any = None
        self.ticker: LockstepTicker | None = None
        self._controller: Any = None
        self._extras: list[dict[str, Any]] = []
        self.error: str | None = None

    async def start(self, agent: Any) -> LockstepTicker:
        from rsg.core.ruleset import Channel
        from rsg.practice import PracticeOracleClient
        from rsg.practice.training import grant_tick_control

        base = getattr(self.arena, "client", None)
        client = PracticeOracleClient(self.ruleset.require(Channel.MINEFLAYER_STATE_FULL), config=getattr(base, "config", None))
        stepper = grant_tick_control(self.ruleset, client)
        await client.connect()
        self.client = client
        controller = getattr(agent.body, "controller", None)
        backend = getattr(controller, "backend", None)
        self.ticker = LockstepTicker(stepper, backend, max_step=getattr(stepper, "max_step", 1200) or 1200)
        self.ticker.freezer = self.freezer
        await self.freezer.freeze(LOCKSTEP_OWNER)
        if controller is not None:
            controller.ticker = self.ticker
            self._controller = controller
        # the skills' extras: the supervisor executive keeps its own copy of the stack's (each skill call reads it)
        for owner in (getattr(agent, "executive", None), getattr(agent, "stack", None)):
            extras = getattr(owner, "context_extras", None)
            if isinstance(extras, dict) and all(extras is not e for e in self._extras):
                extras[EXTRA] = self.ticker
                self._extras.append(extras)
        if not self._extras:
            self.error = "no skill extras to install the ticker in: reads with keys held and the look-ahead run as unlocked"
        return self.ticker

    async def stop(self) -> None:
        if self._controller is not None:
            self._controller.ticker = None
        for extras in self._extras:
            extras.pop(EXTRA, None)
        self._extras = []
        try:
            await self.freezer.unfreeze(LOCKSTEP_OWNER)
        except Exception as exc:  # noqa: BLE001 - the attempt end force-unfreezes anyway
            self.error = f"unfreeze: {type(exc).__name__}: {exc}"
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:  # noqa: BLE001
                pass
            self.client = None

    def record(self) -> dict[str, Any]:
        out: dict[str, Any] = {"on": True}
        if self.ticker is not None:
            out.update(self.ticker.record())
        if self.error:
            out["error"] = self.error
        return out
