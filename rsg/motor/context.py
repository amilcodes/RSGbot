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
    "quick_views"   the instant-sweep port (rsg.motor.sweep); its ``freeze_ok`` also says whether turns apply while frozen

Frozen reads (TRAINING): when think pauses freeze ticks (the PauseController's actuator has
``variant_label == "tick_freeze"``, :class:`rsg.live.operator.TickFreezePauser`) nothing covers the
game view while paused, so a read can be taken with the world frozen and cost no game time. The
move-pause-check (:class:`~rsg.motor.stepping.Stepper`) then acts, freezes and reads (turns stay
frozen: the client turns the camera on its render thread, and the run's quick-view port sends the
practice mod's exact turn, ``deg_per_count``; the body's own ``look`` refuses a paused world), and
inside :meth:`MotorContext.frozen_reads` (the dig primitives) every capture with no key held is taken
frozen; a capture taken while the freeze has held since, with no turn sent, is the current state and
is not repeated (:meth:`MotorContext.current`).
Holding attack and walking (keys held) still capture with the world going, and anything that needs a
client tick (a hotbar tap, a GUI, the walk gait) runs inside :meth:`MotorContext.running_reads`. Live
2026-10-09 (attempt 024230, Direct v2 staircase): every read of a 400-tick slice ran with the world
going (~250 captures of ~100 ms), 1-3 blocks per slice. ``MotorConfig.freeze_reads`` off restores that.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, AsyncIterator, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import KeyState, LookMode, PrimitiveResult
from rsg.core.clock import PauseReason
from rsg.core.directive import RiskPolicy
from rsg.core.errors import RulesetViolation, Unavailable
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


FREEZE_VARIANT = "tick_freeze"
"""The pause actuator's ``variant_label`` when think pauses freeze ticks (TRAINING:
:class:`rsg.live.operator.TickFreezePauser`; the simulator's :class:`rsg.bodies.sim.SimTickFreezer`)."""
QUICK_VIEWS_EXTRA = "quick_views"
"""Context-extras key of the run's quick-view port (installed by the runner for a PixelBody with
practice-mod input and frames; absent otherwise). See :mod:`rsg.motor.sweep`."""

SAFETY_WARNINGS_KEY = "motor.safety_warnings"
HARD_STOPS: frozenset[str] = frozenset(
    {
        "motor.lava_ahead", "motor.fire_ahead", "motor.void_ahead", "motor.lava_exposed", "motor.refused_over_lava", "motor.refused_pumpkin",
        "motor.refused_bed_dimension", "motor.refused_respawn_anchor", "motor.refused_pearl_in_end",
    }
)
"""Refusals that stop a primitive under every ``MotorConfig.safety`` (documentation and tests: these sites never call
:meth:`MotorContext.soft_refusal`): stepping into lava, fire or the void, lava exposed by a break, the pumpkin, a bed
outside the Overworld, a pearl in the End. (The lava-bucket rule is a soft refusal since 2026-10-09: a hand bucket cast is the model's call
in minimal safety.)"""


class MotorConfig(BaseModel):
    """Controller tuning for the primitives. These are control parameters, not game facts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # "standard": every motor refusal stops the primitive. "minimal" (the advisory-pure arm: the model is the only
    # safeguard): the soft refusals (MotorContext.soft_refusal) go ahead and are carried as warnings in the result /
    # outcome detail and a motor.safety_warning event; HARD_STOPS still stop (safety cuts 2026-10-09)
    # "none" (the user 2026-10-10: remove all safeties): HARD_STOPS are warnings too (MotorContext.hard_stop); nothing stops
    safety: Literal["standard", "minimal", "none"] = "standard"

    aim_tol_deg: float = Field(0.5, gt=0)
    aim_max_steps: int = Field(14, ge=1)
    aim_gain_bounds: tuple[float, float] = (0.25, 4.0)
    aim_stale_rereads: int = Field(4, ge=0, le=20)  # look_to: re-reads when the facing after a commanded turn still shows the facing before it (a lagging frame)
    aim_stale_wait_s: float = Field(0.05, ge=0.0, le=1.0)  # wall wait before each such re-read
    pause_stepping: bool = True  # move-pause-check in the pause tier (aim, eye alignment, sweeps)
    # frozen reads (TRAINING tick freeze only; the Esc-menu pause and the realtime tier are unchanged; module docstring)
    freeze_reads: bool = True  # act, freeze, read (move-pause-check) and freeze before every key-free capture of the dig primitives
    freeze_turns: bool = True  # ... turning the camera while frozen (off, or after frozen turns failed to show: resume, turn, freeze)
    reuse_frozen_reads: bool = True  # ... and use a frozen capture again while the freeze held and no turn was sent (no re-read)
    probe_current_ray: bool = True  # ... and classify a probed cell from the read in hand when its crosshair ray already crosses the cell (no re-aim)
    frozen_turn_misses: int = Field(2, ge=1)  # frozen turns that never showed in the frame before turns run unfrozen
    break_poll_ticks: int = Field(2, ge=1)  # tick freeze: the attack hold is checked this often, with the fast motor read (break_chunk_ticks otherwise)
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
        # frozen reads (module docstring): scope depth, the freeze epoch (+1 on every freeze, resume and
        # frozen turn: a capture tagged with the current epoch still shows the world), counters
        self.freeze_scope = 0
        self._scope_suspended = 0
        self._scope_entry_frozen = False
        self.freeze_epoch = 0
        self.read_freezes = 0  # freezes taken for a read
        self.frozen_captures = 0  # captures taken with the world frozen by this context
        self.reused_reads = 0  # captures not repeated (frozen since, no turn)
        self.frozen_turns = 0  # camera turns sent while frozen
        self.frozen_turn_misses = 0  # frozen turns whose frame still showed the old facing after the re-reads
        self._lockstep_seen: int | None = None  # the lockstep ticker's tick count at the previous read
        self.lockstep_read_ticks = 0  # ticks passed for reads made with keys held (lockstep, below)
        self.frozen_turns_off: str | None = None  # why turns stopped being made while frozen

    # -- safety --------------------------------------------------------------------------------------------
    @property
    def minimal(self) -> bool:
        """``MotorConfig.safety`` minimal or none: soft refusals are warnings, not stops."""
        return self.config.safety in ("minimal", "none")

    @property
    def no_safety(self) -> bool:
        """``MotorConfig.safety == "none"``: the hard stops are warnings too."""
        return self.config.safety == "none"

    def hard_stop(self, reason: str, detail: str = "", **kw: Any) -> None:
        """A :data:`HARD_STOPS` refusal: stops the primitive (``raise fail``) at every safety level except ``none``, where
        it is recorded as a warning and the primitive goes on."""
        if not self.no_safety:
            raise fail(reason, detail, **kw)
        self._warn(reason, detail)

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
        if not self.minimal or (reason in HARD_STOPS and not self.no_safety):
            raise fail(reason, detail, **kw)
        self._warn(reason, detail)

    def _warn(self, reason: str, detail: str) -> None:
        text = f"{reason}: {detail}"[:240]
        seen = text in self.safety_warnings
        if not self.no_safety:
            # safety none: nothing was refused, so no "refused_* / gate.*" text reaches the model's results (live
            # 2026-10-11 pure-sol: "refused_lava_bucket: gate.portal.water_before_lava" read as a rule); events still log it
            self.safety_warnings.append(text)
        bus = getattr(self.ctx, "bus", None)
        if bus is not None and not seen:  # a walk re-checks every cycle: one event per warning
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

    # -- frozen reads (TRAINING tick freeze) ----------------------------------------------------------------
    @property
    def tick_freeze(self) -> bool:
        """Think pauses freeze ticks (the PauseController's actuator is the tick freeze) and
        ``config.freeze_reads``: reads may be taken with the world frozen at no game-time cost."""
        if not (self.pause_tier and self.config.freeze_reads):
            return False
        return getattr(getattr(self.ctx.pause, "actuator", None), "variant_label", None) == FREEZE_VARIANT

    def _turn_port(self) -> Any | None:
        port = self.ctx.extras.get(QUICK_VIEWS_EXTRA)
        return port if port is not None and callable(getattr(port, "turn", None)) else None

    @property
    def turns_while_frozen(self) -> bool:
        """Camera turns are made with the world frozen: the tick freeze, ``config.freeze_turns``, a
        quick-view port that turns (the practice mod's input: its exact turn applies on the render
        thread while ticks are frozen, as the instant sweep's frozen views show), and frozen turns have
        not failed to show (here, or in the instant sweep: the port's ``freeze_ok``)."""
        if not (self.tick_freeze and self.config.freeze_turns) or self.frozen_turns_off is not None:
            return False
        port = self._turn_port()
        return port is not None and getattr(port, "freeze_ok", True) is not False

    @property
    def frozen_by_us(self) -> bool:
        """The world is paused, by this motor context (its own move-pause-check or frozen read)."""
        return bool(self.ctx.clock.paused and self.own_pause and self.pause_tier)

    @property
    def in_freeze_scope(self) -> bool:
        """Inside :meth:`frozen_reads` and not suspended by :meth:`running_reads`."""
        return self.freeze_scope > 0 and self._scope_suspended == 0

    async def freeze(self) -> bool:
        """Freeze the world for a read (the tick freeze only; a no-op otherwise). True when the world is
        frozen by this context afterwards. Never with a key held (the freeze releases every key, and
        holding attack or walking needs the ticks), never over a pause someone else holds."""
        if not self.tick_freeze:
            return False
        if self.ctx.clock.paused:
            return self.frozen_by_us
        if self.keys.any_held or getattr(self.body, "lease_active", True) is False:
            return False
        self.check_cancel()
        try:
            await self.ctx.pause.pause(PauseReason.AIM_CHECK)
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", str(exc)) from exc
        except RulesetViolation:
            return False
        self.own_pause = True
        self.keys = KeyState()  # the freeze released every key
        self.freeze_epoch += 1
        self.read_freezes += 1
        return True

    def current(self, *need: ObsChannel) -> Snapshot | None:
        """The last capture when it still shows the world as it is (``config.reuse_frozen_reads``): it was
        taken with the world frozen by this context, the freeze has held since and no turn was sent (the
        freeze epoch is unchanged), and every channel in ``need`` is known in it. None otherwise."""
        s = self.last
        if s is None or not self.config.reuse_frozen_reads or not self.frozen_by_us or not self.tick_freeze:
            return None
        if getattr(s, "freeze_epoch", None) != self.freeze_epoch:
            return None
        if not all(s.reading(ch).known for ch in need):
            return None
        self.reused_reads += 1
        return s

    async def read(self, *need: ObsChannel) -> Snapshot:
        """:meth:`current` when it holds, else a fresh :meth:`snap`."""
        s = self.current(*need)
        return s if s is not None else await self.snap(*need)

    def note_turn(self) -> None:
        """A camera turn was sent: frozen captures taken before it no longer show the view."""
        self.freeze_epoch += 1
        if self.frozen_by_us:
            self.frozen_turns += 1

    def note_frozen_turn_missed(self, detail: str) -> None:
        """A turn made while frozen never showed in the frame (the client dropping look events while its
        ticks are frozen, or frames lagging far behind): after ``config.frozen_turn_misses`` of them turns
        run with the world going (here, and in later sweeps when the run has a quick-view port)."""
        self.frozen_turn_misses += 1
        if self.frozen_turn_misses >= self.config.frozen_turn_misses and self.frozen_turns_off is None:
            self.frozen_turns_off = detail[:200]
            port = self.ctx.extras.get(QUICK_VIEWS_EXTRA)
            if port is not None:
                try:
                    port.freeze_ok = False
                except AttributeError:  # pragma: no cover - a port without attributes
                    pass

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode = LookMode.REL) -> PrimitiveResult:
        """A camera turn. With the world frozen by this context a relative turn keeps it frozen when turns
        are made frozen (:attr:`turns_while_frozen`: the quick-view port's exact turn); otherwise the
        world is resumed (our own pause only) and the body turns, as before."""
        if mode is LookMode.REL and self.frozen_by_us and self.turns_while_frozen:
            port = self._turn_port()
            self.note_turn()
            await port.turn(float(yaw_deg), float(pitch_deg))  # type: ignore[union-attr]
            return PrimitiveResult.success(detail={"frozen": True})
        await self.ensure_running()
        self.note_turn()
        return await self.body.look(yaw_deg, pitch_deg, mode)

    @contextlib.asynccontextmanager
    async def frozen_reads(self) -> AsyncIterator[None]:
        """Under the tick freeze (:attr:`tick_freeze`), every capture inside with no key held is taken
        with the world frozen (:meth:`freeze`), and move-pause-check steps leave the world frozen for the
        next read; anything needing ticks resumes it (``set_keys``, ``move``, ``wait``: :meth:`ensure_running`).
        Leaving the outermost scope resumes a freeze taken inside it, so the caller finds the world as it
        left it. A no-op without the tick freeze. Nested scopes are free."""
        outer = self.freeze_scope == 0
        if outer:
            self._scope_entry_frozen = self.frozen_by_us
        self.freeze_scope += 1
        try:
            yield
        except BaseException:
            self.freeze_scope -= 1
            if outer:
                with contextlib.suppress(Exception):
                    await self._leave_scope()
            raise
        self.freeze_scope -= 1
        if outer:
            await self._leave_scope()

    async def _leave_scope(self) -> None:
        """Resume a freeze taken inside the scope (never after losing the body lease: the preempting owner
        decides; and also when cancelled, which :meth:`ensure_running` would refuse)."""
        if not self._scope_entry_frozen and self.frozen_by_us and getattr(self.body, "lease_active", True):
            try:
                await self.ctx.pause.resume()
            except Unavailable as exc:
                raise fail("motor.pause_unconfirmed", str(exc)) from exc
            self.own_pause = False
            self.freeze_epoch += 1

    @contextlib.asynccontextmanager
    async def running_reads(self) -> AsyncIterator[None]:
        """Suspend :meth:`frozen_reads` (input that needs client ticks between the reads: the walk gait,
        a hotbar tap and its HUD check, an inventory screen): the world is resumed if this context froze
        it, and reads run with the world going, exactly as outside the scope."""
        if self.freeze_scope == 0:
            yield
            return
        self._scope_suspended += 1
        try:
            if self.frozen_by_us:
                await self.ensure_running()
            yield
        finally:
            self._scope_suspended -= 1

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

    @property
    def lockstep(self) -> Any | None:
        """The attempt's :class:`rsg.live.lockstep.LockstepTicker` (``ctx.extras["lockstep"]``) or None."""
        return self.ctx.extras.get("lockstep")

    async def _lockstep_read_tick(self) -> None:
        """Lockstep: a read with keys held and no tick since the previous read passes one tick first. Loops
        written for a running world (hold attack, read until the block breaks) then advance a tick per read
        instead of reading the same frozen frame forever; loops that wait explicitly pay nothing extra. A read
        after a camera turn also passes one tick: the game's crosshair ray (F3's targeted block, what a click
        breaks or places on) follows a turn only on the next tick (LockstepTicker.turned)."""
        ticker = self.lockstep
        if ticker is None:
            return
        if getattr(ticker, "turned", False) or (self.keys.any_held and self._lockstep_seen is not None and ticker.ticks == self._lockstep_seen):
            await ticker.pass_ticks(1)
            self.lockstep_read_ticks += 1
        self._lockstep_seen = ticker.ticks

    async def _snap(self, capture: Any, need: tuple[ObsChannel, ...]) -> Snapshot:
        self.check_cancel()
        await self._lockstep_read_tick()
        if self.in_freeze_scope:
            await self.freeze()  # the tick freeze, no key held: this read costs no game time
        s = Snapshot(await capture(), self.risk.min_perception_confidence)
        for _ in range(self.config.capture_retries if need else 0):
            if all(s.reading(ch).known for ch in need):
                break
            s = Snapshot(await capture(), self.risk.min_perception_confidence)
        if need and not all(s.reading(ch).known for ch in need):
            self.require_not_foreign_pause()
        if ObsChannel.F3 in need and s.reading(ObsChannel.F3).known and (s.facing is None or s.position is None):
            s = await self._f3_nudge(capture, s)
        if self.frozen_by_us and self.tick_freeze:
            s.freeze_epoch = self.freeze_epoch  # type: ignore[attr-defined]  # current while the freeze holds (current())
            self.frozen_captures += 1
        self.last = s
        from .hazards import memory

        memory(self).observe(self, s)  # every view verifies what it covers (rsg.motor.hazards)
        return s

    async def _f3_nudge(self, capture: Any, s: Snapshot) -> Snapshot:
        """The overlay is up but its facing / position line stays unread (low contrast over a bright
        background): tilt the camera a little (pitch only: a held walk keeps its heading) so other
        pixels lie behind the text, and capture again. Never while someone else paused the world."""
        for dp in self.config.f3_nudge_pitches:
            if self.ctx.clock.paused and not (self.own_pause and self.pause_tier):
                break
            self.f3_nudges += 1
            await self.look(0.0, float(dp), LookMode.REL)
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
        self.freeze_epoch += 1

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
        if self.keys.any_held:
            # a hold across waits (a held attack, a break) re-asserts its keys with the input watchdog, which lets go of a
            # key after max_hold_s of WALL time: under lockstep that is ~140 ticks (live 2026-10-29: hand breaks of stone
            # and cobblestone never ended; a player sealed in its own shelter burned itself to death to get out)
            fn = getattr(self.body, "refresh_held", None)
            if fn is not None:
                await fn()
        await self.body.wait_ticks(int(ticks))

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        await self.ensure_running()
        r = await self.body.move(keys, max(1, int(ticks)))
        return r

    @contextlib.asynccontextmanager
    async def holding(self, keys: KeyState) -> AsyncIterator[None]:
        """Hold ``keys`` for the block, then restore the keys held before (also on errors).

        A hold that presses attack first lets one tick pass with attack up: vanilla 1.16 keeps attackCooldown at 10000 on
        every tick a screen is open and clears it only on a tick with attack up, and under lockstep a screen can close
        with no tick after it (live 2026-10-25 EC2 i1: six breaks right after an inventory, crafting or chest screen dug
        nothing for 600 ticks each; a plain attack straight after, with the failed hold's release tick behind it, worked).
        """
        prev = self.keys
        if keys.attack and not prev.attack:
            await self.wait(1)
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
        s = await self.read(F3)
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
