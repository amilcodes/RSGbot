"""PolicySkill: run a visuomotor policy at 20 Hz in one- or two-tick chunks (Track B).

One step:

    t_obs   capture the observation (and the frame from ``extras["frame_source"]`` when the
            policy needs pixels)
    t_inf   policy.act(...) -> PolicyOutput; MOTOR_INFERENCE latency recorded
            (chunk length checked: at most MAX_ACTION_CHUNK_TICKS ticks)
    t_act   the first action is applied; MOTOR_E2E latency = t_act - t_obs recorded
            if the end-to-end latency is over the alarm bound (200 ms) the chunk is stale:
            it is dropped and the skill's safe_idle runs instead (release, sneak); after
            ``max_consecutive_alarms`` stale steps the skill stops with policy.latency_alarm
    pace    exact-tick bodies (sim, state) advance one tick per action; wall-clock bodies
            sleep to the next 50 ms boundary

Every action passes the :class:`~rsg.motor.policy.shield.ActionShield` (built from the
step's capture) and then the caller's optional ``action_filter`` before it reaches the body,
so the hard-safety rules hold whatever the policy emits; vetoes are counted in ``stats``.
The skill declares every gate tag a shielded raw policy can still produce
(:data:`~rsg.motor.policy.shield.POLICY_ACTION_TAGS`); a narrower ``gate_tags`` is accepted
only together with an ``action_filter`` that enforces the difference. Track B is the
realtime tier's runtime: in the pause tier it refuses (``policy.realtime_only``) unless the
caller opts in with ``allow_pause_tier``.

The skill stops when the policy reports ``done``, when ``max_steps`` runs out, or when the
executor's tick budget, abort conditions, cancellation or lease revocation stop it. It
succeeds only when the caller's ``goal`` check finds observational evidence; a policy that
merely says ``done`` yields UNVERIFIED.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from rsg.core.body import KeyState, LookMode
from rsg.core.errors import NotConfigured
from rsg.core.evidence import Evidence
from rsg.core.latency import MAX_ACTION_CHUNK_TICKS, Layer, LatencyMonitor
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.core.units import ticks_to_seconds

from ..context import MotorContext, fail, run_primitive
from ..result import MotorResult
from ..sense import Snapshot
from .actions import ActionChunk, PolicyAction
from .protocol import PolicyInput, PolicyOutput, VisuomotorPolicy
from .shield import POLICY_ACTION_TAGS, ActionShield

GoalCheck = Callable[[Snapshot], Evidence | None]
ActionFilter = Callable[[PolicyAction, Snapshot], PolicyAction]


class PolicySkill:
    """Runs a :class:`VisuomotorPolicy` under the skill executor."""

    def __init__(
        self,
        policy: VisuomotorPolicy,
        *,
        name: str = "motor.policy_run",
        summary: str = "Run the learned realtime policy (Track B) on the current instruction",
        goal: GoalCheck | None = None,
        max_steps: int = 20 * 60,
        max_consecutive_alarms: int = 3,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        gate_tags: tuple[str, ...] | None = None,
        action_filter: ActionFilter | None = None,
        allow_pause_tier: bool = False,
    ) -> None:
        tags = POLICY_ACTION_TAGS if gate_tags is None else tuple(gate_tags)
        dropped = set(POLICY_ACTION_TAGS) - set(tags)
        if dropped and action_filter is None:
            raise ValueError(f"gate_tags drops {sorted(dropped)}: pass an action_filter that enforces them")
        self.policy = policy
        self.action_filter = action_filter
        self.allow_pause_tier = bool(allow_pause_tier)
        self.goal = goal
        self.max_steps = int(max_steps)
        self.max_consecutive_alarms = int(max_consecutive_alarms)
        self._clock = clock
        self._sleep = sleep
        self.spec = SkillSpec(
            name=name,
            summary=summary,
            default_tick_budget=20 * 60,
            max_tick_budget=20 * 600,
            gate_tags=tags,
            risk=RiskClass.HIGH,
            realtime_safe_idle=True,
        )
        self.stats: dict[str, Any] = {}

    # -- skill protocol ---------------------------------------------------------------------------------------
    async def run(self, ctx: SkillContext) -> Outcome:
        mc = MotorContext(ctx)
        return (await run_primitive(self._run(mc))).to_outcome(ctx.call)

    async def safe_idle(self, ctx: SkillContext) -> None:
        if not ctx.body.lease_active or ctx.clock.paused:
            return
        await ctx.body.release_all()
        await ctx.body.set_keys(KeyState(sneak=True))

    # -- the loop --------------------------------------------------------------------------------------------------
    def _monitor(self, mc: MotorContext) -> LatencyMonitor:
        m = mc.ctx.extras.get("latency")
        if isinstance(m, LatencyMonitor):
            return m
        m = LatencyMonitor(publish=mc.ctx.bus.publish)
        mc.ctx.extras["latency"] = m
        return m

    async def _run(self, mc: MotorContext) -> MotorResult:
        ctx = mc.ctx
        if mc.pause_tier and not self.allow_pause_tier:
            raise fail("policy.realtime_only", "the pause tier runs Track A primitives; pass allow_pause_tier to override")
        shield = ActionShield(mc)
        monitor = self._monitor(mc)
        alarm_ms = monitor.budgets.get(Layer.MOTOR_E2E).alarm_ms
        frames = ctx.extras.get("frame_source")
        if self.policy.needs_frames and frames is None:
            raise NotConfigured("motor.policy", "the policy needs pixels: run it on a body with a frame source (extras['frame_source'])")
        instruction = f"{ctx.call.skill} {ctx.call.params}"
        await self.policy.reset(instruction)
        exact = bool(mc.body.capabilities.exact_ticks)
        tick_s = ticks_to_seconds(1)
        stale = 0
        alarms = 0
        steps = 0
        ticks = 0
        done = False
        while steps < self.max_steps:
            mc.check_cancel()
            t_obs = self._clock()
            obs = await mc.body.capture()
            snap = Snapshot(obs, mc.risk.min_perception_confidence)
            frame = await frames.grab() if frames is not None and self.policy.needs_frames else None
            t_inf0 = self._clock()
            out = await self.policy.act(PolicyInput(observation=obs, frame=frame, instruction=instruction, step=steps, tick=obs.stamp.tick))
            t_inf1 = self._clock()
            monitor.record(Layer.MOTOR_INFERENCE, (t_inf1 - t_inf0) * 1000.0)
            chunk = self._check_chunk(out)
            steps += 1
            e2e_ms = (self._clock() - t_obs) * 1000.0
            if e2e_ms > alarm_ms:
                monitor.record(Layer.MOTOR_E2E, e2e_ms)
                alarms += 1
                stale += 1
                await self.safe_idle(ctx)
                if stale >= self.max_consecutive_alarms:
                    self.stats = {"steps": steps, "ticks": ticks, "alarms": alarms, "vetoes": dict(shield.vetoes)}
                    raise fail("policy.latency_alarm", f"{stale} consecutive steps over {alarm_ms:g} ms (last {e2e_ms:.0f} ms)", data=dict(self.stats))
                continue
            stale = 0
            for i, action in enumerate(chunk.actions):
                t_step = self._clock()
                safe = shield.apply(snap, action)
                if self.action_filter is not None:
                    safe = shield.apply(snap, self.action_filter(safe, snap))  # a filter can only narrow
                await self._apply(mc, safe)
                if i == 0:
                    monitor.record(Layer.MOTOR_E2E, (self._clock() - t_obs) * 1000.0)
                if exact:
                    await mc.body.wait_ticks(1)
                else:
                    remaining = tick_s - (self._clock() - t_step)
                    if remaining > 0:
                        await self._sleep(remaining)
                ticks += 1
            if out.done:
                done = True
                break
        await mc.release()
        self.stats = {"steps": steps, "ticks": ticks, "alarms": alarms, "done": done, "vetoes": dict(shield.vetoes)}
        final = await mc.snap()
        if self.goal is not None:
            ev = self.goal(final)
            if ev is not None:
                return MotorResult.success([ev], data=dict(self.stats))
            return MotorResult.failure("policy.unverified_goal", "the goal check found no evidence", data=dict(self.stats))
        return MotorResult(ok=True, reason="core.ok", detail="policy finished; no goal check to verify it", data=dict(self.stats))

    @staticmethod
    def _check_chunk(out: PolicyOutput) -> ActionChunk:
        chunk = out.chunk
        acts = getattr(chunk, "actions", None)
        if acts is None or not 1 <= len(acts) <= MAX_ACTION_CHUNK_TICKS:
            raise fail("policy.chunk_too_long", f"chunk of {0 if acts is None else len(acts)} ticks (max {MAX_ACTION_CHUNK_TICKS})")
        return chunk

    @staticmethod
    async def _apply(mc: MotorContext, a: PolicyAction) -> None:
        mc.check_cancel()
        mc.require_not_foreign_pause()
        body = mc.body
        if a.hotbar is not None:
            await body.select_slot(a.hotbar)
        if a.d_yaw or a.d_pitch:
            await body.look(a.d_yaw, a.d_pitch, LookMode.REL)
        if a.swap_offhand:
            await body.swap_offhand()
        if a.drop:
            await body.drop(False)
        if a.inventory:
            await body.open_inventory()
        await body.set_keys(a.keys)
        mc.keys = a.keys
