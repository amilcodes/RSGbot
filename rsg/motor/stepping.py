"""Move-pause-check: act, read the result, and keep the world frozen while deciding.

The pause tier lets the agent think with the world frozen (Esc menu, or F3+Esc once
validation fact V20 is validated; in TRAINING the tick freeze). Aiming then becomes a loop of
*move, pause, check, adjust*, exactly as runners align on a thrown eye. :class:`Stepper`
implements one step.

**Esc menu (and F3+Esc).** The menu covers the F3 overlay, so the read must come first:

1. ``PauseController.step_then_pause`` resumes the world if it is paused;
2. the action runs (a mouse move), then the body is captured **while the world is still
   running**;
3. the controller pauses (reason ``AIM_CHECK``) and confirms the pause from the frame;
4. the primitive computes the next correction from the captured snapshot.

**Tick freeze (TRAINING: the pause actuator's ``variant_label`` is ``tick_freeze``).** Nothing
covers the view while frozen, so the step acts, freezes, and only then reads: every check costs no
game time (live 2026-10-09: reading first spent ~100 ms of game time per check). A camera turn
(``turns=True``: the step action turns through :meth:`MotorContext.look`, as ``look_to`` does) is made
with the world kept frozen when the run has the practice mod's exact turn (``MotorContext.turns_while_frozen``:
the client turns the camera on its render thread; frozen turns that never show switch this off); any
other action (a tick wait, a body turn) runs with the world going and the freeze follows it. ``verify`` (the stale-frame re-reads after a turn) runs after the freeze. Under
:meth:`MotorContext.frozen_reads` this applies to steppers created with stepping disabled too, and
the world stays frozen after :meth:`Stepper.finish` for the scope's next read.

When the primitive finishes, :meth:`Stepper.finish` resumes the world it paused, so the next
primitive finds it running. Ownership is tracked on the :class:`MotorContext`
(``own_pause``): a pause taken by anyone else (an alarm, a thinking pause, the operator) is
never resumed by a step; the primitive stops with ``core.world_paused`` instead. In the realtime tier (or with stepping disabled in
:class:`~rsg.motor.context.MotorConfig`) a step is just "act, then read".

Pausing releases every held key (the menu takes the keyboard; the tick freeze releases them
before freezing), so stepping is only used by primitives that hold no keys across steps
(aiming, eye alignment, sweeps).
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from rsg.core.body import KeyState
from rsg.core.clock import PauseReason
from rsg.core.errors import RulesetViolation, Unavailable
from rsg.core.observation import ObsChannel

from .context import MotorContext, fail
from .sense import Snapshot

Action = Callable[[], Awaitable[Any]]


class Stepper:
    def __init__(self, mc: MotorContext, *, reason: PauseReason = PauseReason.AIM_CHECK, enabled: bool | None = None, need: tuple[ObsChannel, ...] = (ObsChannel.F3,), turns: bool = False) -> None:
        self.mc = mc
        self.need = need
        self.reason = reason
        self.enabled = mc.stepping if enabled is None else (enabled and mc.pause_tier)
        self.turns = turns  # every step action is one camera turn through MotorContext.look (made frozen under the tick freeze)
        self.pauses = 0
        self._paused_by_us = False  # this stepper took the pause now in force (mc.own_pause is set too)

    async def step(self, action: Action, *, verify: Action | None = None) -> Snapshot:
        """Run ``action``, then ``verify`` (re-reads after a turn), then capture: with the world running
        and then paused (Esc menu), or with the world frozen before the capture (tick freeze)."""
        self.mc.check_cancel()
        if self.mc.tick_freeze and (self.enabled or self.mc.in_freeze_scope):
            return await self._frozen_step(action, verify)

        async def act_and_read() -> Snapshot:
            await action()
            if verify is not None:
                await verify()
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

    async def _frozen_step(self, action: Action, verify: Action | None) -> Snapshot:
        """Tick freeze: act, freeze, verify, read (a turn is made with the world kept frozen)."""
        mc = self.mc
        mc.require_not_foreign_pause()
        if self.turns and mc.turns_while_frozen:
            await mc.freeze()  # a no-op when frozen already; refused with a key held (MotorContext.look then resumes)
            await action()
        else:
            await mc.ensure_running()
            await action()
            mc.note_turn()  # whatever the action did, a read before it is not current
            await mc.freeze()
        if verify is not None:
            await verify()
        snap = await mc.snap(*self.need)
        if mc.frozen_by_us:
            self._paused_by_us = True
            self.pauses += 1
        return snap

    async def finish(self) -> None:
        """Resume the world if this stepper left it paused (never after losing the body lease:
        the preempting owner decides what happens next). Inside :meth:`MotorContext.frozen_reads`
        a tick freeze stays for the scope's next read (the scope resumes it when it ends)."""
        if self._paused_by_us and self.mc.own_pause and self.mc.ctx.clock.paused and self.mc.body.lease_active:
            if self.mc.tick_freeze and self.mc.in_freeze_scope:
                self._paused_by_us = False
                return
            try:
                await self.mc.ctx.pause.resume()
            except Unavailable as exc:
                raise fail("motor.pause_unconfirmed", str(exc)) from exc
            self.mc.own_pause = False
            self.mc.freeze_epoch += 1
        self._paused_by_us = False

    async def __aenter__(self) -> "Stepper":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.finish()
