"""Runner-side adapters around the supervisor's Executive and the strategist.

* :class:`RunnerExecutive` adds the risk policy in force under the key the motor layer reads
  (``extras["risk_policy"]``; the executive publishes it only as
  ``extras["supervisor.risk_policy"]``, so without this every primitive would run with the
  playbook defaults instead of the directive-tuned policy; cross-module bug recorded in
  docs/modules/runner.md). It also matches the loop detector's cool-downs against the
  offered options with *validated* params: the detector keys a looping call by its
  validated params (``SkillSpec.validate_params`` fills every default), while the stock
  ``Executive._restrict`` compares the option's raw params, so a looping call was never
  withheld (cross-module bug, same notes).
* **Think pauses only between decision cycles.** Every :meth:`RunnerExecutive.step` (view,
  supervisor tick, decide, execute) runs under :attr:`RunnerExecutive.cycle_gate`, and the
  strategist's pause-tier think hook is :meth:`RunnerExecutive.think_between_cycles`, which
  takes the same gate before ``PauseController.think``. The strategist scheduler is its own
  task, so without the gate its pause (Esc / F3+Esc sent on the raw body, outside the
  BodyLock) could land while a leased skill is mid-primitive (its inputs then reach the pause
  menu and every later primitive raises ``WorldPausedError``), and ``Executive._ensure_running``
  could resume the world while the strategist still reasons about it frozen.
* **Halt.** :meth:`RunnerExecutive.halt` ends the run at once for a ruleset violation seen
  mid-run (the practice mod's announcement) or an operator kill: the body is preempted at
  OPERATOR priority (every key released, the running skill's lease revoked) and any lease
  the executive takes afterwards is revoked before the skill gets it.
* :class:`GoalCheckedStrategist` enforces INV-G on every assembled request: the supervisor's
  ``check_strategist_request`` must accept it (top-level goal and next milestone restated,
  current stage epoch), otherwise the call is answered UNAVAILABLE without reaching the model.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Sequence

from rsg.core.bodylock import Lease, Priority
from rsg.core.clock import PauseReason
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.outcome import SkillCall
from rsg.core.skill import CancellationToken, SkillContext
from rsg.core.strategist import StrategistResult, StrategistStatus
from rsg.supervisor import Executive, ForcedAction, OptionsRestricted, Supervisor
from rsg.supervisor.stall import params_key

log = logging.getLogger(__name__)

__all__ = ["GoalCheckedStrategist", "HALT_OWNER", "RISK_POLICY_EXTRA", "RunnerExecutive"]

HALT_OWNER = "operator:runner.halt"
"""BodyLock owner of the halt preemption (OPERATOR priority)."""

RISK_POLICY_EXTRA = "risk_policy"
"""The SkillContext extras key rsg.motor.context.MotorContext reads the risk policy from."""


class RunnerExecutive(Executive):
    """The supervisor's Executive with the run's dynamic context extras, validated loop keys,
    think pauses serialised with the decision cycle, and an immediate halt.

    State is created lazily (``__dict__``) so the class can also be swapped onto an Executive
    built elsewhere (tests do ``executive.__class__ = RunnerExecutive``).
    """

    # -- cycle gate ---------------------------------------------------------------------------------------------------
    @property
    def cycle_gate(self) -> asyncio.Lock:
        """Held for every decision cycle and by every strategist think pause."""
        gate = self.__dict__.get("_cycle_gate")
        if gate is None:
            gate = self.__dict__["_cycle_gate"] = asyncio.Lock()
        return gate

    def set_before_cycle(self, hook: Callable[[], Awaitable[Any]] | None) -> None:
        """A coroutine run before every decision cycle, outside :attr:`cycle_gate` (pause tier: the
        strategist's :meth:`~rsg.strategist.StrategistScheduler.process_due`, so a call asked for by
        a phase change, an alarm, a failed skill or the decision count thinks with the world
        paused between cycles and the next decision follows its directive)."""
        self.__dict__["_before_cycle"] = hook

    async def step(self) -> Any:
        """One decision cycle under :attr:`cycle_gate` (never interleaved with a think pause)."""
        hook = self.__dict__.get("_before_cycle")
        if hook is not None and self.halted is None:
            try:
                await hook()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the strategist never costs a decision cycle
                log.exception("before-cycle hook failed")
        async with self.cycle_gate:
            return await super().step()

    @asynccontextmanager
    async def think_between_cycles(self, reason: PauseReason = PauseReason.THINK_STRATEGIST) -> AsyncIterator[None]:
        """The strategist's pause-tier think hook: wait for the running cycle (and its skill) to
        end, then freeze the world for the call; the next cycle starts only after the resume."""
        async with self.cycle_gate:
            self.__dict__["_thinking"] = True
            try:
                async with self.pause.think(reason):
                    yield
            finally:
                self.__dict__["_thinking"] = False

    @property
    def thinking(self) -> bool:
        """A strategist think pause is in progress (between cycles)."""
        return bool(self.__dict__.get("_thinking", False))

    # -- halt -------------------------------------------------------------------------------------------------------
    @property
    def halted(self) -> str | None:
        """Why the run was halted (``None`` while it may act)."""
        return self.__dict__.get("_halted")

    def halt(self, reason: str) -> asyncio.Task[None] | None:
        """Stop acting now: no further cycle, the body preempted at OPERATOR priority (keys
        released, the running skill's lease revoked). Returns the preemption task (``None``
        outside an event loop, or when already halted)."""
        if self.__dict__.get("_halted") is not None:
            return None
        self.__dict__["_halted"] = reason
        self.stop()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(self._preempt_body(), name="runner.halt")
        self.__dict__["_halt_task"] = task
        return task

    async def _preempt_body(self) -> None:
        try:
            lease = await self.lock.acquire(HALT_OWNER, Priority.OPERATOR)
        except Exception:  # noqa: BLE001 - the halt must not raise into the event loop
            log.exception("halt: the body could not be preempted")
            return
        try:
            await lease.body.release_all()
        except Exception:  # noqa: BLE001
            log.exception("halt: release_all failed")
        finally:
            lease.release()

    async def wait_halted(self) -> None:
        """Wait for the halt preemption (if any) to finish."""
        task = self.__dict__.get("_halt_task")
        if task is not None:
            try:
                await task
            except Exception:  # noqa: BLE001
                log.exception("halt task failed")

    # -- context -------------------------------------------------------------------------------------------------------
    def _context(self, call: SkillCall, lease: Lease, token: CancellationToken) -> SkillContext:
        ctx = super()._context(call, lease, token)
        ctx.extras[RISK_POLICY_EXTRA] = self.supervisor.policy_in_force
        reason = self.halted
        if reason is not None:
            # a lease taken after the halt is revoked before the skill can press anything:
            # every body call raises BodyLockLost and the skill ends CANCELLED (core.preempted)
            token.cancel("runner.halt")
            self.lock.release(lease)
            lease.revoked_by = HALT_OWNER
            lease.revoked.set()
        return ctx

    def _validated_key(self, skill: str, params: Mapping[str, Any]) -> str:
        """The params key the loop detector uses for a call built from these option params."""
        try:
            return params_key(self.skills.get(skill).spec.validate_params(dict(params)))
        except Exception:  # noqa: BLE001 - unknown skill or params: compare raw
            return params_key(params)

    def _restrict(self, os_: OptionSet, forced: Sequence[ForcedAction], tick: int) -> OptionSet:
        """``Executive._restrict`` with loop cool-downs matched on validated params."""
        if self.advisory_control:
            # advisory control: exclusivity and loop cool-downs are reported, never enforced by narrowing (the base
            # class's rule; this override had dropped it: live FULL 2026-10-09 attempt 024230 refused the model's
            # tunnel with gate_blocked supervisor.loop_cooldown)
            return os_
        exclusive = any(a.exclusive for a in forced)
        forced_names = {a.skill for a in forced}
        cooling = self.supervisor.loops.cooling(tick)
        kept: list[OfferedOption] = []
        removed: list[tuple[str, str]] = []
        for o in os_.offered:
            if exclusive and o.skill not in forced_names:
                removed.append((o.skill, "supervisor.exclusive"))
            elif o.skill not in forced_names and ((o.skill, params_key(o.params)) in cooling or (o.skill, self._validated_key(o.skill, o.params)) in cooling):
                removed.append((o.skill, "supervisor.loop_cooldown"))
            else:
                kept.append(o)
        if not removed:
            return os_
        new = os_.model_copy(update={"offered": tuple(kept), "removed": (*os_.removed, *removed)})
        self.bus.publish(OptionsRestricted(option_set_id=os_.option_set_id, kept=[o.skill for o in kept], removed=removed))
        return new


class GoalCheckedStrategist:
    """Delegates to a strategist, refusing requests the supervisor's INV-G check rejects."""

    def __init__(self, inner: Any, supervisor: Supervisor) -> None:
        self.inner = inner
        self.supervisor = supervisor
        self.refused = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def availability(self) -> Any:
        return self.inner.availability()

    async def consult(self, request: Any) -> StrategistResult:
        if not self.supervisor.check_strategist_request(request):
            self.refused += 1
            return StrategistResult(status=StrategistStatus.UNAVAILABLE, error=f"INV-G: {self.supervisor.ctx.goal_detail}")
        return await self.inner.consult(request)

    async def consult_detailed(self, request: Any, parse_context: Any = None, *, digest: Any = None) -> Any:
        if not self.supervisor.check_strategist_request(request):
            self.refused += 1
            from rsg.strategist import ConsultOutcome

            return ConsultOutcome(result=StrategistResult(status=StrategistStatus.UNAVAILABLE, error=f"INV-G: {self.supervisor.ctx.goal_detail}"))
        return await self.inner.consult_detailed(request, parse_context, digest=digest)
