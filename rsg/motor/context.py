"""The per-call motor runtime: config, facts, risk policy, sensing and stepping in one place.

:class:`MotorContext` wraps a core :class:`~rsg.core.skill.SkillContext` (the leased body,
the PauseController, the facts, the cancellation token) and adds what every primitive
needs: :class:`MotorConfig` (controller tuning, not game numbers), :class:`MotorFacts`, the
risk policy in force, fresh :class:`~rsg.motor.sense.Snapshot` captures, the eye position
for the current stance, and :class:`MotorAbort` for early exits with a typed result.

Injected services are read from ``SkillContext.extras``:

    "risk_policy"   rsg.core.directive.RiskPolicy in force (default: the playbook defaults)
    "motor_config"  MotorConfig overrides
    "latency"       rsg.core.latency.LatencyMonitor (Track B runtime)
    "frame_source"  rsg.core.body.FrameSource for policies that need pixels
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, AsyncIterator

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import KeyState, PrimitiveResult
from rsg.core.directive import RiskPolicy
from rsg.core.errors import Unavailable
from rsg.core.observation import ObsChannel
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillContext
from rsg.core.units import Vec3

from .facts import MotorFacts
from .geometry import eye_position
from .result import MotorResult
from .sense import Snapshot

F3 = ObsChannel.F3
HUD = ObsChannel.HUD
SCREEN = ObsChannel.SCREEN


class MotorConfig(BaseModel):
    """Controller tuning for the primitives. These are control parameters, not game facts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aim_tol_deg: float = Field(0.5, gt=0)
    aim_max_steps: int = Field(14, ge=1)
    aim_gain_bounds: tuple[float, float] = (0.25, 4.0)
    pause_stepping: bool = True  # move-pause-check in the pause tier (aim, eye alignment, sweeps)
    eye_align_tol_deg: float = Field(0.05, gt=0)
    eye_align_max_steps: int = Field(30, ge=1)
    aim_detection_max_steps: int = Field(10, ge=1)
    break_chunk_ticks: int = Field(4, ge=1)
    break_max_ticks: int = Field(600, ge=1)
    break_max_refills: int = Field(6, ge=0)
    place_max_points: int = Field(10, ge=1)
    walk_chunk_ticks: int = Field(5, ge=1)
    walk_pitch_deg: float = 30.0  # the crosshair meets the floor about 3 blocks ahead: the F3 ground probe
    end_walk_pitch_deg: float = 35.0  # the End: camera pitched down while moving (gate.end.camera_down_while_moving)
    walk_stall_steps: int = Field(8, ge=1)
    walk_max_steps: int = Field(3000, ge=1)
    walk_jump_ticks: int = Field(8, ge=1)
    center_tol: float = Field(0.15, gt=0)
    fine_approach_blocks: float = Field(0.8, gt=0)
    settle_max_ticks: int = Field(20, ge=0)
    climb_max_ticks: int = Field(16, ge=1)
    gui_poll_ticks: int = Field(2, ge=1)
    gui_open_max_ticks: int = Field(10, ge=1)
    screen_px: tuple[int, int] | None = None  # capture frame size; default from the client profile
    fov_deg: float | None = None  # vertical FOV when perception does not publish one
    hazard_cone_deg: float = 75.0  # a hazard "ahead" lies within this yaw cone of the heading
    reflex_retreat_ticks: int = Field(30, ge=1)
    capture_retries: int = Field(3, ge=0, le=20)  # re-captures when a needed channel is momentarily unknown
    enderman_look_cone_deg: float = Field(10.0, gt=0, le=45.0)  # a detected enderman this close to the crosshair counts as looked at
    lava_sea_clearance_blocks: int = Field(3, ge=1)  # Nether digs keep the feet this far above the lava sea surface
    bridge_edge_overhang_frac: float = Field(2.0 / 3.0, gt=0.0, lt=1.0)  # sneak-bridge: overhang past the edge, as a fraction of half the hitbox
    fall_watch_ticks: int = Field(120, ge=1)  # water_bucket_save: ticks to watch a fall before giving up
    fire_wait_ticks: int = Field(100, ge=1)  # extinguish: ticks to wait for the fire overlay after stepping off
    air_recover_ticks: int = Field(100, ge=2)  # breath_avoidance: ticks to swim up before giving up
    creeper_unseen_margin_blocks: float = Field(2.0, ge=0.0)  # extra gap: an unseen creeper keeps walking toward the player
    los_retreat_blocks: float = Field(6.0, gt=0.0)  # break_line_of_sight without blocks: extra gap to open from the shooter


class MotorAbort(Exception):
    """Raised inside a primitive to stop with a typed :class:`MotorResult`."""

    def __init__(self, result: MotorResult) -> None:
        super().__init__(f"{result.reason}: {result.detail}")
        self.result = result


def fail(reason: str, detail: str = "", **kw: Any) -> MotorAbort:
    """Build a :class:`MotorAbort` for ``raise fail(...)``."""
    return MotorAbort(MotorResult.failure(reason, detail, **kw))


class MotorContext:
    """Everything a primitive needs for one skill call."""

    def __init__(self, ctx: SkillContext, *, config: MotorConfig | None = None, facts: MotorFacts | None = None) -> None:
        self.ctx = ctx
        cfg = config or ctx.extras.get("motor_config")
        self.config: MotorConfig = cfg if isinstance(cfg, MotorConfig) else MotorConfig()
        self.facts = facts or MotorFacts(ctx.facts)
        risk = ctx.extras.get("risk_policy")
        self.risk: RiskPolicy = risk if isinstance(risk, RiskPolicy) else RiskPolicy()
        self.keys = KeyState()  # keys this primitive believes it holds (pauses and releases reset it)
        self.last: Snapshot | None = None
        # True while a pause *this motor context* took (a move-pause-check step) is in force.
        # Only such a pause is ever resumed by motor code: a supervisor, alarm or operator
        # pause belongs to its owner (clock.py: nobody else pauses or resumes the game).
        self.own_pause = False

    @property
    def sneak_held(self) -> bool:
        return bool(self.keys.sneak)

    @sneak_held.setter
    def sneak_held(self, value: bool) -> None:
        self.keys = self.keys.model_copy(update={"sneak": bool(value)})

    # -- shortcuts -----------------------------------------------------------------------------------------
    @property
    def body(self) -> Any:
        return self.ctx.body

    @property
    def tier(self) -> TimingTier:
        return self.ctx.ruleset.timing_tier

    @property
    def pause_tier(self) -> bool:
        return self.tier is TimingTier.PAUSE

    @property
    def stepping(self) -> bool:
        """Move-pause-check is active (pause tier and enabled in the config)."""
        return self.pause_tier and self.config.pause_stepping

    def check_cancel(self) -> None:
        if self.ctx.cancel.cancelled:
            reason = self.ctx.cancel.reason if self.ctx.cancel.reason in ("core.cancelled", "core.aborted", "core.preempted") else "core.cancelled"
            raise MotorAbort(MotorResult.failure(reason, "cancelled"))

    # -- sensing -------------------------------------------------------------------------------------------
    async def snap(self, *need: ObsChannel) -> Snapshot:
        """A fresh capture (legal while paused; shared perception needs no lease).

        ``need`` lists channels the caller cannot work without: a capture in which one of
        them is unknown (a dropped frame, a parse failure) is retried up to
        ``config.capture_retries`` times before the last snapshot is returned as it is (the
        caller then fails closed). Nothing is ever filled in. When a needed channel stays
        unknown because someone else paused the world (the pause menu covers the overlay),
        the primitive stops with ``core.world_paused`` rather than a perception failure.
        """
        self.check_cancel()
        s = Snapshot(await self.body.capture(), self.risk.min_perception_confidence)
        for _ in range(self.config.capture_retries if need else 0):
            if all(s.reading(ch).known for ch in need):
                break
            s = Snapshot(await self.body.capture(), self.risk.min_perception_confidence)
        if need and not all(s.reading(ch).known for ch in need):
            self.require_not_foreign_pause()
        self.last = s
        return s

    def eye(self, feet: Vec3) -> Vec3:
        return eye_position(feet, self.facts.eye_height_for(self.sneak_held))

    # -- body helpers --------------------------------------------------------------------------------------
    def require_not_foreign_pause(self) -> None:
        """Raise ``core.world_paused`` when the world is paused by someone other than this motor
        context (an alarm, a thinking pause, the operator): the primitive must stop, not resume."""
        if self.ctx.clock.paused and not (self.own_pause and self.pause_tier):
            raise fail("core.world_paused", "the world was paused by another owner (alarm, planner or operator); the primitive stops")

    async def ensure_running(self) -> None:
        """Resume the world if *our own* move-pause-check left it paused (body calls need it running).

        Cancellation is checked first. A pause taken by anyone else is never resumed: the
        primitive stops with ``core.world_paused`` instead.
        """
        self.check_cancel()
        if not self.ctx.clock.paused:
            self.own_pause = False
            return
        self.require_not_foreign_pause()
        try:
            await self.ctx.pause.resume()
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", str(exc)) from exc
        self.own_pause = False

    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        await self.ensure_running()
        r = await self.body.set_keys(keys)
        self.keys = keys
        return r

    async def release(self) -> None:
        """Release every held key we hold (no-op after preemption: the keys belong to the new owner)."""
        try:
            await self.body.release_all()
        finally:
            self.keys = KeyState()

    async def wait(self, ticks: int) -> None:
        if ticks <= 0:
            return
        await self.ensure_running()
        await self.body.wait_ticks(int(ticks))

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        await self.ensure_running()
        r = await self.body.move(keys, max(1, int(ticks)))
        return r

    @contextlib.asynccontextmanager
    async def holding(self, keys: KeyState) -> AsyncIterator[None]:
        """Hold ``keys`` for the block, then restore the keys held before (also on errors)."""
        prev = self.keys
        await self.set_keys(keys)
        try:
            yield
        finally:
            restored = KeyState()
            with contextlib.suppress(Exception):
                if self.body.lease_active and not self.ctx.clock.paused:
                    await self.body.set_keys(prev)
                    restored = prev
            self.keys = restored

    async def settle(self, max_ticks: int | None = None) -> Snapshot:
        """Wait until two consecutive F3 positions agree (standing still), up to ``max_ticks``."""
        n = self.config.settle_max_ticks if max_ticks is None else max_ticks
        s = await self.snap(F3)
        prev = s.position
        for _ in range(n):
            await self.wait(1)
            s = await self.snap(F3)
            cur = s.position
            if prev is not None and cur is not None and abs(cur.x - prev.x) < 1e-3 and abs(cur.y - prev.y) < 1e-3 and abs(cur.z - prev.z) < 1e-3:
                return s
            prev = cur
        return s

    async def yield_now(self) -> None:
        """Give the event loop a turn (lets run_skill_call observe cancellation and leases)."""
        await asyncio.sleep(0)


async def run_primitive(coro: Any) -> MotorResult:
    """Await a primitive body, turning :class:`MotorAbort` into its result."""
    try:
        return await coro
    except MotorAbort as abort:
        return abort.result
