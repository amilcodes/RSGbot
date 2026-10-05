"""Move-pause-check: act with the world running, read the result, then freeze while deciding.

The pause tier lets the agent think with the world frozen (Esc menu, or F3+Esc once
validation fact V20 is validated). Aiming then becomes a loop of *move, pause, check,
adjust*, exactly as runners align on a thrown eye. :class:`Stepper` implements one step:

1. ``PauseController.step_then_pause`` resumes the world if it is paused;
2. the action runs (a mouse move), then the body is captured **while the world is still
   running**, because the Esc menu covers the F3 overlay (until V20 the controller uses the
   menu variant);
3. the controller pauses (reason ``AIM_CHECK``) and confirms the pause from the frame;
4. the primitive computes the next correction from the captured snapshot.

When the primitive finishes, :meth:`Stepper.finish` resumes the world it paused, so the next
primitive finds it running. Ownership is tracked on the :class:`MotorContext`
(``own_pause``): a pause taken by anyone else (an alarm, a thinking pause, the operator) is
never resumed by a step; the primitive stops with ``core.world_paused`` instead. In the realtime tier (or with stepping disabled in
:class:`~rsg.motor.context.MotorConfig`) a step is just "act, then read".

Pausing releases every held key (the menu takes the keyboard), so stepping is only used by
primitives that hold no keys across steps (aiming, eye alignment, sweeps).
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from rsg.core.body import KeyState
from rsg.core.clock import PauseReason
from rsg.core.errors import RulesetViolation, Unavailable
from rsg.core.observation import ObsChannel

from .context import MotorContext, fail
from .sense import Snapshot


class Stepper:
    def __init__(self, mc: MotorContext, *, reason: PauseReason = PauseReason.AIM_CHECK, enabled: bool | None = None, need: tuple[ObsChannel, ...] = (ObsChannel.F3,)) -> None:
        self.mc = mc
        self.need = need
        self.reason = reason
        self.enabled = mc.stepping if enabled is None else (enabled and mc.pause_tier)
        self.pauses = 0
        self._paused_by_us = False  # this stepper took the pause now in force (mc.own_pause is set too)

    async def step(self, action: Callable[[], Awaitable[Any]]) -> Snapshot:
        """Run ``action`` with the world running, capture, then pause (pause tier)."""
        self.mc.check_cancel()

        async def act_and_read() -> Snapshot:
            await action()
            return await self.mc.snap(*self.need)

        if not self.enabled:
            await self.mc.ensure_running()
            return await act_and_read()
        # step_then_pause would resume *any* pause: refuse a pause someone else holds
        self.mc.require_not_foreign_pause()
        try:
            snap = await self.mc.ctx.pause.step_then_pause(act_and_read, self.reason)
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", str(exc)) from exc
        except RulesetViolation:
            # realtime tier after all: no pause, the action already ran inside step_then_pause
            self.enabled = False
            return await self.mc.snap(*self.need)
        self._paused_by_us = True
        self.mc.own_pause = True
        self.pauses += 1
        self.mc.keys = KeyState()  # the pause released every key
        return snap

    async def finish(self) -> None:
        """Resume the world if this stepper left it paused (never after losing the body lease:
        the preempting owner decides what happens next)."""
        if self._paused_by_us and self.mc.own_pause and self.mc.ctx.clock.paused and self.mc.body.lease_active:
            try:
                await self.mc.ctx.pause.resume()
            except Unavailable as exc:
                raise fail("motor.pause_unconfirmed", str(exc)) from exc
            self.mc.own_pause = False
        self._paused_by_us = False

    async def __aenter__(self) -> "Stepper":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.finish()
