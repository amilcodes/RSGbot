"""The per-call motor runtime: config, facts, risk policy, sensing and stepping in one place.

:class:`MotorContext` wraps a core :class:`~rsg.core.skill.SkillContext` (the leased body,
the PauseController, the facts, the cancellation token) and adds what every primitive
needs: :class:`MotorConfig` (controller tuning, not game numbers), :class:`MotorFacts`, the
risk policy in force, fresh :class:`~rsg.motor.sense.Snapshot` captures, the eye position
for the current stance, and :class:`MotorAbort` for early exits with a typed result.

Injected services are read from ``SkillContext.extras``:

    "risk_policy"   rsg.core.directive.RiskPolicy in force (default: the playbook defaults)
    "motor_config"  MotorConfig overrides (``safety: minimal`` is set by the Commander wiring for advisory-pure)
    "motor.safety_warnings"  list[str] the call's soft refusals land in (created on first use; one list per call)
    "latency"       rsg.core.latency.LatencyMonitor (Track B runtime)
    "frame_source"  rsg.core.body.FrameSource for policies that need pixels
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, AsyncIterator, Literal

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


SAFETY_WARNINGS_KEY = "motor.safety_warnings"
HARD_STOPS: frozenset[str] = frozenset(
    {
        "motor.lava_ahead", "motor.void_ahead", "motor.lava_exposed", "motor.refused_over_lava", "motor.refused_pumpkin",
        "motor.refused_bed_dimension", "motor.refused_respawn_anchor", "motor.refused_pearl_in_end", "motor.refused_lava_bucket",
    }
)
"""Refusals that stop a primitive under every ``MotorConfig.safety`` (documentation and tests: these sites never call
:meth:`MotorContext.soft_refusal`): stepping into lava or the void, lava exposed by a break, the pumpkin, a bed
outside the Overworld, a pearl in the End, the lava-bucket rule."""


class MotorConfig(BaseModel):
    """Controller tuning for the primitives. These are control parameters, not game facts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # "standard": every motor refusal stops the primitive. "minimal" (the advisory-pure arm: the model is the only
    # safeguard): the soft refusals (MotorContext.soft_refusal) go ahead and are carried as warnings in the result /
    # outcome detail and a motor.safety_warning event; HARD_STOPS still stop (safety cuts 2026-10-09)
    safety: Literal["standard", "minimal"] = "standard"

    aim_tol_deg: float = Field(0.5, gt=0)
    aim_max_steps: int = Field(14, ge=1)
    aim_gain_bounds: tuple[float, float] = (0.25, 4.0)
    aim_stale_rereads: int = Field(4, ge=0, le=20)  # look_to: re-reads when the facing after a commanded turn still shows the facing before it (a lagging frame)
    aim_stale_wait_s: float = Field(0.05, ge=0.0, le=1.0)  # wall wait before each such re-read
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
    center_tol: float = Field(0.15, gt=0)
    fine_approach_blocks: float = Field(0.8, gt=0)
    settle_max_ticks: int = Field(20, ge=0)
    climb_max_ticks: int = Field(16, ge=1)
    gui_open_max_ticks: int = Field(10, ge=1)
    screen_px: tuple[int, int] | None = None  # capture frame size; default from the client profile
    fov_deg: float | None = None  # vertical FOV when perception does not publish one
    hazard_cone_deg: float = 75.0  # a hazard "ahead" lies within this yaw cone of the heading
    # view-limited hazard readings (pixel body, rsg.motor.hazards): memory of verified columns, surveys
    hazard_memory_ticks: int = Field(200, ge=1)  # a column verified clear (or a floor the F3 probe hit) stays valid this long
    hazard_memory_radius: float = Field(6.0, gt=0.0)  # columns within this of the feet are recorded from every snapshot
    hazard_survey: bool = True  # look around (never move) when a decision needs columns no recent view covered
    walk_floor_glances: int = Field(6, ge=0, le=16)  # per walk: glances down the heading that let the F3 probe confirm the next floor columns instead of sneaking over them
    # continuous gait (walk_to; live micro-bench T1 2026-10-06, requests.md 14:58: constant crouch-and-hop)
    walk_poll_ticks: int = Field(2, ge=1, le=10)  # at least this many ticks between captures while the keys stay held (a slower capture already used them)
    walk_input_latency_ticks: float = Field(1.0, ge=0.0, le=10.0)  # ticks between a key change being sent and the game applying it
    walk_sneak_min_on_ticks: float = Field(20.0, ge=0.0)  # sneak latch: once on, at least this long
    walk_sneak_clear_ticks: float = Field(10.0, ge=0.0)  # sneak latch: off only after the reason has been gone this long
    walk_steer_tol_deg: float = Field(3.0, gt=0.0)  # heading errors above this are corrected with the camera while walking
    walk_steer_max_deg: float = Field(35.0, gt=0.0, le=180.0)  # larger turns stop first (never sweep the hitbox sideways at speed)
    walk_stall_window_ticks: int = Field(6, ge=2)  # a stall is judged over this many ticks of continuously held keys
    walk_stall_frac: float = Field(0.35, gt=0.0, lt=1.0)  # ... as less than this fraction of the acceleration model's distance
    walk_step_jump_dist: float = Field(1.4, gt=0.5, le=2.5)  # jump a confirmed 1-high step whose centre is this close (horizontal)
    walk_jump_cooldown_ticks: int = Field(10, ge=1)  # one jump per landing (a jump lasts ~11 ticks)
    walk_max_step_down: int = Field(3, ge=0, le=3)  # walking steps down at most this far (1.16: fall damage = distance - 3, so 3 is free; deeper confirmed floor: motor.drop_ahead unless allow_drop). Was 2: live S1 2026-10-07 every 3-block ledge of a mountain was refused
    walk_drop_healthy_blocks: int = Field(5, ge=0, le=8)  # ... and down to this far (<= 2 HP) when healthy and the landing is F3-confirmed with nothing fluid on it
    walk_drop_healthy_min_hp: float = Field(16.0, ge=4.0, le=20.0)  # "healthy": at least this much health at the start of the walk
    walk_coast_margin: float = Field(0.1, ge=0.0)  # release this much before the glide would end at the target
    fine_approach_tol: float = Field(0.25, gt=0.0)  # the final approach sneaks only for tolerances below this (center())
    walk_probe_pitch_deg: float = Field(52.0, ge=30.0, le=89.0)  # probe tracking while walking: at most this steep (steeper views stop covering the lava corridor ahead)
    walk_probe_max_pitch_deg: float = Field(72.0, ge=30.0, le=89.0)  # probe tracking: steepest pitch when a column stays unconfirmed (below a ledge, behind a plant) or the walk stalled
    walk_path_survey_pitch_deg: float = Field(10.0, ge=0.0, le=45.0)  # view-limited hazards: one look along the path at this pitch before walking
    walk_path_survey_min_blocks: float = Field(4.0, ge=0.0)  # ... for walks longer than this
    walk_edge_probe_pitch_deg: float = Field(84.0, ge=60.0, le=89.0)  # a sneaking stall: look this steeply at the column ahead (the floor below a step edge)
    walk_probe_escalate_deg: float = Field(9.0, gt=0.0)  # probe tracking: the same column still unconfirmed a cycle later: this much steeper
    walk_probe_hold_ticks: int = Field(8, ge=0)  # probe tracking: hold a raised pitch this long before easing back
    walk_probe_relax_deg: float = Field(6.0, gt=0.0)  # probe tracking: ease back this much per cycle
    hazard_survey_pitches: tuple[float, ...] = (25.0, 55.0)  # candidate survey pitches: far ring (to ~6 blocks under the F3 mask), near ring
    hazard_survey_max_looks: int = Field(8, ge=0, le=16)  # a whole block-reach disk from scratch takes about 8 looks (F3 + HUD + hand masks)
    hazard_survey_tol_deg: float = Field(6.0, gt=0.0)  # survey looks are coarse: the coverage uses the facing F3 reports
    hazard_survey_look_steps: int = Field(3, ge=1)
    reflex_retreat_ticks: int = Field(30, ge=1)
    capture_retries: int = Field(3, ge=0, le=20)  # re-captures when a needed channel is momentarily unknown
    # relative pitch nudges (degrees, + is down) when the F3 overlay is up but its facing or position
    # line stays unread: the scene behind the text changes (live T1 2026-10-06 trial 06: the facing
    # line over a white birch trunk went unread for 4 minutes, every skill failed motor.f3_unreadable)
    f3_nudge_pitches: tuple[float, ...] = (14.0, -28.0)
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
        self.f3_nudges = 0  # camera tilts made to read an F3 line over a bright background (_f3_nudge)
        self.hazard_memory: Any = None  # rsg.motor.hazards.HazardMemory, created on first use

    # -- safety --------------------------------------------------------------------------------------------
    @property
    def minimal(self) -> bool:
        """``MotorConfig.safety == "minimal"``: soft refusals are warnings, not stops."""
        return self.config.safety == "minimal"

    @property
    def safety_warnings(self) -> list[str]:
        """The call's soft refusals that went ahead (shared by every MotorContext of the call)."""
        w = self.ctx.extras.get(SAFETY_WARNINGS_KEY)
        if not isinstance(w, list):
            w = []
            try:
                self.ctx.extras[SAFETY_WARNINGS_KEY] = w
            except TypeError:  # a read-only extras mapping: this context keeps its own list
                pass
        return w

    def soft_refusal(self, reason: str, detail: str = "", **kw: Any) -> None:
        """A refusal the safety level decides: under ``standard`` it stops the primitive (``raise fail``); under
        ``minimal`` the primitive goes ahead and the warning is recorded (outcome detail, ``motor.safety_warning``).
        Never used for :data:`HARD_STOPS`."""
        if not self.minimal or reason in HARD_STOPS:
            raise fail(reason, detail, **kw)
        text = f"{reason}: {detail}"[:240]
        self.safety_warnings.append(text)
        bus = getattr(self.ctx, "bus", None)
        if bus is not None:
            from .events import MotorSafetyWarning

            try:
                bus.publish(MotorSafetyWarning(reason=reason, detail=detail[:300], skill=getattr(self.ctx.call, "skill", None)))
            except Exception:  # noqa: BLE001 - a warning never breaks a primitive
                pass

    def warnings_text(self) -> str:
        """``safety warnings (n): ...`` for an outcome detail, or ''. Repeats are counted, not listed again (a walk past
        a pool warned "sneak:lava_seen not forced" three times and hid the skill's own reason)."""
        w = self.safety_warnings
        if not w:
            return ""
        counts: dict[str, int] = {}
        for x in w:
            counts[x] = counts.get(x, 0) + 1
        last = list(dict.fromkeys(reversed(w)))[:3][::-1]
        return f"safety warnings ({len(w)}): " + " | ".join(x + (f" (x{counts[x]})" if counts[x] > 1 else "") for x in last)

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
        return await self._snap(self.body.capture, need)

    async def snap_motor(self, *need: ObsChannel) -> Snapshot:
        """:meth:`snap` through the body's motor fast path when it has one (``capture_motor``: the
        pixel body reads F3 / HUD / death on a GUI-resolution frame in ~10 ms and merges the scene,
        hazards and screen of its latest parallel full read, see :attr:`Snapshot.hazard_source`);
        otherwise a full capture. For tight loops that must not stop the player (walking)."""
        cap = getattr(self.body, "capture_motor", None)
        return await self._snap(cap if cap is not None else self.body.capture, need)

    async def _snap(self, capture: Any, need: tuple[ObsChannel, ...]) -> Snapshot:
        self.check_cancel()
        s = Snapshot(await capture(), self.risk.min_perception_confidence)
        for _ in range(self.config.capture_retries if need else 0):
            if all(s.reading(ch).known for ch in need):
                break
            s = Snapshot(await capture(), self.risk.min_perception_confidence)
        if need and not all(s.reading(ch).known for ch in need):
            self.require_not_foreign_pause()
        if ObsChannel.F3 in need and s.reading(ObsChannel.F3).known and (s.facing is None or s.position is None):
            s = await self._f3_nudge(capture, s)
        self.last = s
        from .hazards import memory

        memory(self).observe(self, s)  # every view verifies what it covers (rsg.motor.hazards)
        return s

    async def _f3_nudge(self, capture: Any, s: Snapshot) -> Snapshot:
        """The overlay is up but its facing / position line stays unread (low contrast over a bright
        background): tilt the camera a little (pitch only: a held walk keeps its heading) so other
        pixels lie behind the text, and capture again. Never while someone else paused the world."""
        from rsg.core.body import LookMode

        for dp in self.config.f3_nudge_pitches:
            if self.ctx.clock.paused and not (self.own_pause and self.pause_tier):
                break
            await self.ensure_running()
            self.f3_nudges += 1
            await self.body.look(0.0, float(dp), LookMode.REL)
            s = Snapshot(await capture(), self.risk.min_perception_confidence)
            if s.facing is not None and s.position is not None:
                break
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
