"""``policy_rocket.interact``: the Claude spotter points, SAM 2 masks, ROCKET-3 acts (experimental).

One call = one instruction: a target (``target_pixel`` or ``target_box`` on a frame, normally a
:class:`rsg.vision_advisor.SpotTarget` the spotter returned) and an ``interaction`` in
{``mine``, ``approach``, ``hunt``, ``use``}. Flow:

1. **Goal view.** The frame the pixel was picked on: ``frame_id`` resolved through the current
   capture or the spotter's frame provider (``policy_rocket.target_stale`` when it is gone), or,
   without ``frame_id``, the frame of the skill's first capture.
2. **Mask, once.** With the world paused (pause tier, ``THINK_VISION``), SAM 2 turns the pixel
   or box into a mask on that whole frame, and ROCKET-3 encodes the goal view + mask +
   interaction type into cached goal tokens (:meth:`RocketPolicy.set_target`). A mask with a low
   SAM score, no area, or more than ``max_mask_frac`` of the image is rejected
   (``policy_rocket.mask_rejected``).
3. **Act.** The rest is :class:`rsg.policy_vpt.skills.LearnedTaskSkill`, reused, not copied:
   FOV 70 (switched with the options menu while paused and restored afterwards in the pause
   tier; refused in the realtime tier unless ``settings="ignore"``), tool selection, the
   ``realtime`` / ``pause_chunked`` / ``tick_stepped`` timing modes with chunked execution
   (``chunk_ticks``, default 4 in the pause tier, 2 in realtime), the latency alarm, the tick
   budget, :class:`~rsg.policy_vpt.safety.AbortWatch` and the shield -> filter -> shield chain
   (the filter is :class:`rsg.policy_rocket.safety.RocketActionFilter`). Cancellation, lease
   revocation and alarm pauses preempt it at the next tick exactly as for the VPT skills, so
   reflexes always win.
4. **Re-point.** ROCKET-3's visibility head says whether the target is in view. When it stays
   below ``min_visibility`` for ``lost_ticks`` game ticks, the skill asks the spotter again on
   the current frame (``target_class`` / ``target_subtype`` say what to look for), segments the
   new pixel and replaces the goal (memory reset unless ``repoint_reset_memory=False``), up to
   ``max_repoints`` times; then ``policy_rocket.target_lost``. No re-pointing in the realtime
   tier (the spotter needs a thinking pause).
5. **Goal check** (evidence, never "the policy stopped"):

   ==========  ===================================================================  ==========
   interaction evidence of success                                                  channel
   ==========  ===================================================================  ==========
   mine        hotbar count of ``items`` up by ``count`` (``blocks`` = what may be  HUD
               hit; both required)
   approach    F3 targeted block matches ``blocks`` within reach, or the player is  F3
               within ``radius`` of ``target_pos``
   hunt        hotbar count of ``items`` (the drops) up by ``count``; needs        HUD
               ``target_entity`` and a running entity detector
   use         ``screen`` opened (e.g. ``crafting_table``), or hotbar ``items`` up  screen/HUD
               (e.g. ``minecraft:milk_bucket``); ``blocks`` or ``target_entity``
               say what may be right-clicked
   ==========  ===================================================================  ==========

Stats (``skill.stats``): everything the VPT wrapper records plus ``rocket`` (goal view, SAM
score and mask area, set-up times, visibility per decision, re-points, the extra vetoes).
Known deviations from ROCKET-3's training setup are recorded, not hidden: the goal view may be
at another FOV than 70 when the FOV is switched after the spotter's frame; frames are 2880x1744
(1.65:1) squashed like MineStudio's 16:9; chunks longer than one tick.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import replace
from typing import Any, Callable, Literal

import numpy as np
from pydantic import Field, model_validator

from rsg.core.body import KeyState
from rsg.core.clock import PauseReason
from rsg.core.errors import NotConfigured, Unavailable
from rsg.core.evidence import Evidence
from rsg.core.observation import ObsChannel, ScreenType
from rsg.core.ruleset import TimingTier
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.motor.context import MotorAbort, MotorContext, fail, run_primitive
from rsg.motor.fov import fov_in_force
from rsg.motor.policy.actions import PolicyAction
from rsg.motor.result import MotorResult
from rsg.motor.sense import Snapshot
from rsg.policy_vpt.safety import AbortConfig
from rsg.policy_vpt.skills import REQUIRED_FOV, FrameFeed, HotbarCountGoal, LearnedParams, LearnedTaskSkill, TaskDef, TaskGoal

from .policy import GoalInfo, PointTarget, RocketPolicy, interaction_of
from .preprocess import frame_id_of, pixels_and_meta
from .reasons import reason
from .safety import NEVER_TARGET_ENTITIES, RocketActionFilter, is_protected, pattern_hits_forbidden, task_safety

SKILL_NAME = "policy_rocket.interact"
PROTECTED_SKILL_NAME = "policy_rocket.interact_protected"
INTERACTIONS = ("mine", "approach", "hunt", "use")
BASE_TAGS: tuple[str, ...] = ("unsneaked_move_near_edge", "sprint", "look_at_enderman", "lava_adjacent", "tunnel_1x2_plain", "melee", "combat", "open_chest")
"""The VPT task skills' common tags plus what mining, hunting and right-clicking can produce."""
PROTECTED_TAGS: tuple[str, ...] = BASE_TAGS + ("attack_golem", "attack_piglin")
VISION_EXTRAS = ("vision_advisor", "vision_spotter")
Interaction = Literal["mine", "approach", "hunt", "use"]


# -- params -----------------------------------------------------------------------------------------------------------
def _ns(v: tuple[str, ...], prefix: str, what: str) -> tuple[str, ...]:
    for x in v:
        if not x.startswith(prefix):
            raise ValueError(f"{what} are namespaced ids ({prefix}...), got {x!r}")
    return v


class RocketInteractParams(LearnedParams):
    """Parameters of ``policy_rocket.interact`` (``prompt`` is ignored: ROCKET-3 takes no text)."""

    interaction: Interaction
    target_pixel: tuple[float, float] | None = None
    target_box: tuple[float, float, float, float] | None = None  # x0, y0, x1, y1
    coords: Literal["pixels", "fraction"] = "pixels"  # "fraction": 0..1 of the frame (the skill picker's SPOTTER block)
    frame_id: int | None = None  # the frame the target was picked on (None: the skill's first capture)
    target_class: str | None = None  # rsg.vision_advisor.TargetClass value, for re-pointing
    target_subtype: str | None = Field(None, max_length=40)
    target_entity: str | None = None  # entity.minecraft.cow ... (hunt; use on an entity)
    blocks: tuple[str, ...] = ()  # F3 block-id patterns: mine = may be hit; approach = reach one; use = may be right-clicked
    items: tuple[str, ...] = ()  # hotbar item patterns whose count proves success
    count: int = Field(1, ge=1, le=64)
    target_pos: tuple[float, float, float] | None = None  # approach: known world position (x, y, z)
    radius: float = Field(2.5, ge=0.5, le=16.0)
    screen: str | None = None  # use: ScreenType value that proves success
    tool: tuple[str, ...] = ()  # item patterns, one must be in the hotbar; selected at the start
    max_repoints: int = Field(2, ge=0, le=5)
    min_visibility: float = Field(0.2, ge=0.0, le=1.0)
    lost_ticks: int = Field(40, ge=4, le=400)
    repoint_reset_memory: bool = True
    min_mask_score: float = Field(0.5, ge=0.0, le=1.0)
    max_mask_frac: float = Field(0.5, gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _consistent(self) -> "RocketInteractParams":
        if (self.target_pixel is None) == (self.target_box is None):
            raise ValueError("give exactly one of target_pixel or target_box")
        _ns(self.blocks, "minecraft:", "blocks")
        _ns(self.items, "minecraft:", "items")
        _ns(self.tool, "minecraft:", "tool")
        if self.target_entity is not None:
            _ns((self.target_entity,), "entity.minecraft.", "target_entity")
        if self.target_class is not None:
            from rsg.vision_advisor.types import TargetClass  # noqa: PLC0415

            TargetClass(self.target_class)
        if self.screen is not None:
            ScreenType(self.screen)
        it = self.interaction
        if it == "mine":
            if not self.blocks or not self.items:
                raise ValueError("mine needs blocks (what may be hit) and items (what must reach the hotbar)")
            for p in self.blocks:
                bad = pattern_hits_forbidden(p)
                if bad is not None:
                    raise ValueError(f"block pattern {p!r} matches {bad}, which is never mined")
        elif it == "approach":
            if not self.blocks and self.target_pos is None:
                raise ValueError("approach needs blocks (reach one) or target_pos")
        elif it == "hunt":
            if self.target_entity is None or not self.items:
                raise ValueError("hunt needs target_entity and items (the drops that prove the kill)")
        elif it == "use":
            if not self.blocks and self.target_entity is None:
                raise ValueError("use needs blocks or target_entity (what may be right-clicked)")
            if self.screen is None and not self.items:
                raise ValueError("use needs screen or items (what proves success)")
        return self


# -- goal checks ------------------------------------------------------------------------------------------------------
class ReachBlockGoal(TaskGoal):
    """F3 targeted block matches ``blocks`` within block reach of the eye."""

    def __init__(self, mc: MotorContext, start: Snapshot, blocks: tuple[str, ...]) -> None:
        import fnmatch  # noqa: PLC0415

        self._match = lambda b: any(fnmatch.fnmatchcase(b, p) for p in blocks)
        self.mc, self.blocks = mc, blocks
        self.best: float | None = None

    def _dist(self, snap: Snapshot) -> float | None:
        tb, pos = snap.targeted_block, snap.position
        if tb is None or pos is None:
            return None
        e = self.mc.eye(pos)
        return math.dist((e.x, e.y, e.z), (tb.x + 0.5, tb.y + 0.5, tb.z + 0.5))

    def evidence(self, snap: Snapshot) -> Evidence | None:
        tid = snap.targeted_block_id
        d = self._dist(snap)
        if tid is None or d is None or not self._match(tid):
            return None
        self.best = d if self.best is None else min(self.best, d)
        if d <= float(self.mc.facts.block_reach) + 0.5:
            tb = snap.targeted_block
            return snap.f3_evidence(f"targeting {tid} at {d:.1f} blocks (within reach)", after=[tb.x, tb.y, tb.z, tid])  # type: ignore[union-attr]
        return None

    def progress(self, snap: Snapshot | None) -> dict[str, Any]:
        return {"blocks": list(self.blocks), "targeted": None if snap is None else snap.targeted_block_id, "best_distance": None if self.best is None else round(self.best, 2)}


class NearPositionGoal(TaskGoal):
    def __init__(self, start: Snapshot, pos: tuple[float, float, float], radius: float) -> None:
        if start.position is None:
            raise fail("policy.goal_unreadable", "F3 position unreadable: cannot measure the approach")
        self.pos, self.radius = pos, float(radius)
        p = start.position
        self.d0 = math.hypot(p.x - pos[0], p.z - pos[2])
        self.best = self.d0

    def _d(self, snap: Snapshot) -> float | None:
        p = snap.position
        if p is None:
            return None
        d = math.hypot(p.x - self.pos[0], p.z - self.pos[2])
        self.best = min(self.best, d)
        return d

    def evidence(self, snap: Snapshot) -> Evidence | None:
        d = self._d(snap)
        if d is not None and d <= self.radius and abs(snap.position.y - self.pos[1]) <= 3.0:  # type: ignore[union-attr]
            p = snap.position
            return snap.f3_evidence(f"{d:.1f} blocks from ({self.pos[0]:.0f}, {self.pos[2]:.0f})", before=round(self.d0, 2), after=[p.x, p.y, p.z])  # type: ignore[union-attr]
        return None

    def partial(self, snap: Snapshot) -> Evidence | None:
        d = self._d(snap)
        if d is not None and d <= 0.5 * self.d0 and snap.position is not None:
            return snap.f3_evidence(f"closed from {self.d0:.1f} to {d:.1f} blocks", before=round(self.d0, 2), after=round(d, 2))
        return None

    def progress(self, snap: Snapshot | None) -> dict[str, Any]:
        return {"start": round(self.d0, 2), "best": round(self.best, 2), "radius": self.radius}


class ScreenGoal(TaskGoal):
    def __init__(self, start: Snapshot, screen: ScreenType) -> None:
        self.screen = screen
        self.start = start.screen_type

    def evidence(self, snap: Snapshot) -> Evidence | None:
        if snap.screen_type is self.screen:
            return snap.screen_evidence(f"{self.screen.value} screen opened", before=None if self.start is None else self.start.value, after=self.screen.value)
        return None

    def progress(self, snap: Snapshot | None) -> dict[str, Any]:
        return {"screen": self.screen.value, "now": None if snap is None or snap.screen_type is None else snap.screen_type.value}


def make_goal(mc: MotorContext, p: RocketInteractParams, snap: Snapshot) -> TaskGoal:
    if p.interaction in ("mine", "hunt"):
        return HotbarCountGoal(snap, tuple(p.items), p.count, "/".join(i.split(":")[1] for i in p.items))
    if p.interaction == "approach":
        if p.target_pos is not None:
            return NearPositionGoal(snap, p.target_pos, p.radius)
        return ReachBlockGoal(mc, snap, tuple(p.blocks))
    if p.screen is not None:
        return ScreenGoal(snap, ScreenType(p.screen))
    return HotbarCountGoal(snap, tuple(p.items), p.count, "/".join(i.split(":")[1] for i in p.items))


# -- re-pointing ------------------------------------------------------------------------------------------------------
Repointer = Callable[[MotorContext, Snapshot, Any, RocketInteractParams], Any]
"""``async (mc, snap, frame, params) -> PointTarget | None``: a new target on ``frame``."""


def advisor_of(ctx: SkillContext) -> Any | None:
    for k in VISION_EXTRAS:
        adv = ctx.extras.get(k)
        if adv is not None:
            return adv
    return None


class SpotterRepointer:
    """Asks the Claude vision spotter for the target again on the current frame."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, mc: MotorContext, snap: Snapshot, frame: Any, p: RocketInteractParams) -> PointTarget | None:
        from rsg.vision_advisor.types import SpotGoal, TargetClass, VisionFrame  # noqa: PLC0415

        adv = advisor_of(mc.ctx)
        if adv is None or p.target_class is None or not getattr(adv, "available", True):
            return None
        cls = TargetClass(p.target_class)
        fid = frame_id_of(frame)
        vf = adv.frame_for(fid) if fid is not None and hasattr(adv, "frame_for") else None
        if vf is None:
            px, meta = pixels_and_meta(frame)
            vf = VisionFrame(fid, px, facing=snap.facing, fov_deg=fov_in_force(mc, snap), label="current view", meta=meta)
        what = p.target_subtype or cls.value.replace("_", " ")
        goal = SpotGoal(text=f"Find the {what} the player was told to {p.interaction}; it may have moved or be partly hidden. Point only at that object.", classes=(cls,), key=f"policy_rocket.repoint|{cls.value}|{p.target_subtype}", max_targets=3)
        self.calls += 1
        res = await adv.spot(goal, [vf], decision_key=f"policy_rocket:{mc.ctx.call.call_id}")
        if not getattr(res, "answered", False):
            return None
        cands = [t for t in res.of(cls) if t.view == 0 and (p.target_subtype is None or t.subtype in (None, p.target_subtype))]
        if not cands:
            return None
        best = max(cands, key=lambda t: t.confidence)
        return PointTarget(xy=(float(best.x), float(best.y)))


# -- the run (a LearnedTaskSkill with ROCKET's hooks) -----------------------------------------------------------------
def mask_problem(info: GoalInfo, p: RocketInteractParams) -> str | None:
    if info.mask_frac <= 0.0:
        return "empty mask"
    if info.mask_score < p.min_mask_score:
        return f"SAM score {info.mask_score:.2f} < {p.min_mask_score:.2f}"
    if info.mask_frac > p.max_mask_frac:
        return f"mask covers {info.mask_frac:.0%} of the image (> {p.max_mask_frac:.0%})"
    if info.point_in_mask is False:
        return "the pointed pixel is outside its own mask"
    return None


class _RocketRun(LearnedTaskSkill):
    """One call's run: VPT's loop with ROCKET's previous-action feed, filter and re-pointing."""

    def __init__(self, policy: RocketPolicy, task: TaskDef, *, params: RocketInteractParams, repoint: Callable[..., Any], **kw: Any) -> None:
        super().__init__(policy, task, **kw)
        self.params = params
        self._repoint_fn = repoint
        self._mc: MotorContext | None = None
        self._rfilt: RocketActionFilter | None = None
        self._last_exec: PolicyAction | None = None
        self._lost = 0
        self.visibility: list[float] = []
        self.repoints: list[dict[str, Any]] = []
        self.lost_events = 0

    async def _run(self, mc: MotorContext, params: LearnedParams) -> MotorResult:
        self._mc = mc
        return await super()._run(mc, params)

    def _count(self, run: Any, a: PolicyAction) -> None:  # type: ignore[override]
        self._last_exec = a
        LearnedTaskSkill._count(run, a)

    def _safe(self, shield: Any, filt: Any, snap: Snapshot, a: PolicyAction) -> PolicyAction:
        if self._rfilt is None or self._rfilt.inner is not filt:
            p = self.params
            self._rfilt = RocketActionFilter(self._mc, filt, p.interaction, blocks=tuple(p.blocks), target_entity=p.target_entity)  # type: ignore[arg-type]
        x = shield.apply(snap, a)
        x = self._rfilt.apply(x, snap)
        return shield.apply(snap, x)

    async def _decide(self, frame: Any, snap: Snapshot, instruction: str, step: int) -> tuple[list[PolicyAction], float, dict[str, Any]]:
        if step > 0:
            self.policy.note_executed(self._last_exec)
        self._last_exec = None
        acts, ms, info = await super()._decide(frame, snap, instruction, step)
        vis = info.get("target_visible")
        if vis is None:
            return acts, ms, info
        self.visibility.append(float(vis))
        p = self.params
        self._lost = self._lost + int(self.stats.get("chunk_ticks", 1)) if vis < p.min_visibility else 0
        if self._lost < p.lost_ticks:
            return acts, ms, info
        self.lost_events += 1
        if len(self.repoints) >= p.max_repoints:
            raise fail(reason("target_lost"), f"visibility below {p.min_visibility:g} for {self._lost} ticks after {len(self.repoints)} re-points")
        t0 = self._clock()
        new = await self._repoint_fn(self._mc, snap, frame)
        if new is None:
            raise fail(reason("target_lost"), f"visibility below {p.min_visibility:g} for {self._lost} ticks; re-pointing found no target")
        self.repoints.append({**new.as_dict(), "at_step": step, "ms": round((self._clock() - t0) * 1000.0, 1)})
        self._lost = 0
        acts, ms2, info = await super()._decide(frame, snap, instruction, step)
        info["repointed"] = True
        return acts, ms + ms2, info

    def rocket_stats(self) -> dict[str, Any]:
        v = np.asarray(self.visibility, dtype=float)
        vis = None if v.size == 0 else {"mean": round(float(v.mean()), 3), "min": round(float(v.min()), 3), "last": round(float(v[-1]), 3), "n": int(v.size)}
        return {"visibility": vis, "repoints": list(self.repoints), "lost_events": self.lost_events, "vetoes": dict(self._rfilt.vetoes) if self._rfilt is not None else {}}


# -- the skill --------------------------------------------------------------------------------------------------------
class RocketInteractSkill:
    """``policy_rocket.interact`` (or ``policy_rocket.interact_protected``); see the module docstring."""

    def __init__(
        self,
        policy: RocketPolicy,
        *,
        protected: bool = False,
        repointer: Repointer | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        abort: AbortConfig | None = None,
        max_consecutive_alarms: int = 3,
    ) -> None:
        self.policy = policy
        self.protected = bool(protected)
        self.repointer = repointer if repointer is not None else SpotterRepointer()
        self._clock = clock
        self._sleep = sleep
        self.abort_cfg = abort or AbortConfig()
        self.max_consecutive_alarms = int(max_consecutive_alarms)
        what = "including explicitly targeted protected mobs (iron golem, piglin, villager ...)" if protected else "never protected mobs"
        self.spec = SkillSpec(
            name=PROTECTED_SKILL_NAME if protected else SKILL_NAME,
            summary=f"Learned pointing controller (ROCKET-3 + SAM 2, experimental): mine / approach / hunt / use the object the spotter pointed at; {what}"[:200],
            params_model=RocketInteractParams,
            default_tick_budget=20 * 60,
            max_tick_budget=20 * 300,
            gate_tags=PROTECTED_TAGS if protected else BASE_TAGS,
            risk=RiskClass.HIGH,
            realtime_safe_idle=True,
        )
        self.stats: dict[str, Any] = {}

    async def run(self, ctx: SkillContext) -> Any:
        mc = MotorContext(ctx)
        params = RocketInteractParams.model_validate(ctx.call.params)
        return (await run_primitive(self._run(mc, params))).to_outcome(ctx.call)

    async def safe_idle(self, ctx: SkillContext) -> None:
        if not ctx.body.lease_active or ctx.clock.paused:
            return
        await ctx.body.release_all()
        await ctx.body.set_keys(KeyState(sneak=True))

    # -- pieces ------------------------------------------------------------------------------------------------------
    def _check_target(self, p: RocketInteractParams) -> None:
        ent = p.target_entity
        if ent is not None and any(ent.startswith(x) or x.startswith(ent) for x in NEVER_TARGET_ENTITIES):
            raise fail(reason("refused_target"), f"{ent} is never a target")
        if ent is not None and is_protected(ent) and not self.protected:
            raise fail(reason("protected_target"), f"{ent} is protected: call {PROTECTED_SKILL_NAME} to target it explicitly")

    async def _goal_frame(self, mc: MotorContext, frames: FrameFeed, snap: Snapshot, p: RocketInteractParams) -> Any:
        cur = frames.paired_frame(snap) or await frames.grab()
        if p.frame_id is None:
            if cur is None:
                raise NotConfigured("motor.policy_rocket", "no frame for this capture (the body keeps no last_frame and there is no frame_source)")
            return cur
        if cur is not None and frame_id_of(cur) == p.frame_id:
            return cur
        adv = advisor_of(mc.ctx)
        vf = adv.frame_for(p.frame_id) if adv is not None and hasattr(adv, "frame_for") else None
        if vf is not None:
            return vf
        raise fail(reason("target_stale"), f"frame {p.frame_id} is gone (current {frame_id_of(cur)}); spot the target again")

    @staticmethod
    def _target(frame: Any, p: RocketInteractParams) -> PointTarget:
        px, _ = pixels_and_meta(frame)
        h, w = px.shape[:2]
        sx, sy = (w, h) if p.coords == "fraction" else (1.0, 1.0)
        xy = None if p.target_pixel is None else (p.target_pixel[0] * sx, p.target_pixel[1] * sy)
        box = None if p.target_box is None else (p.target_box[0] * sx, p.target_box[1] * sy, p.target_box[2] * sx, p.target_box[3] * sy)
        try:
            t = PointTarget(xy, box)  # type: ignore[arg-type]
        except ValueError as exc:
            raise fail(reason("target_outside_frame"), str(exc)) from exc
        masked = getattr(frame, "masked", None)
        pts = [t.xy] if t.xy is not None else [((t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2)]  # type: ignore[index]
        if not t.inside(w, h) or (callable(masked) and any(masked(x, y) for x, y in pts)):
            raise fail(reason("target_outside_frame"), f"target {xy or box} outside the {w}x{h} frame or on the HUD")
        return t

    async def _point(self, mc: MotorContext, frame: Any, target: PointTarget, p: RocketInteractParams, *, reset_memory: bool) -> GoalInfo:
        """Segment + encode the goal with the world paused (pause tier); keys are released by the pause."""
        was_running = not mc.ctx.clock.paused
        try:
            async with mc.ctx.pause.think(PauseReason.THINK_VISION):
                info = await self.policy.set_target(frame, target, interaction_of(p.interaction), reset_memory=reset_memory)
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", f"segmentation pause: {exc}") from exc
        if was_running and mc.pause_tier:
            mc.keys = KeyState()  # the pause released every key
        return info

    async def _repoint(self, mc: MotorContext, snap: Snapshot, frame: Any, p: RocketInteractParams) -> GoalInfo | None:
        if mc.ctx.ruleset.timing_tier is TimingTier.REALTIME and mc.ctx.extras.get("tick_stepper") is None:
            return None  # the spotter needs a thinking pause
        was_running = not mc.ctx.clock.paused
        try:
            async with mc.ctx.pause.think(PauseReason.THINK_VISION):
                t = await self.repointer(mc, snap, frame, p)
                info = None if t is None else await self.policy.set_target(frame, t, interaction_of(p.interaction), reset_memory=p.repoint_reset_memory)
        except Unavailable as exc:
            raise fail("motor.pause_unconfirmed", f"re-point pause: {exc}") from exc
        if was_running and mc.pause_tier:
            mc.keys = KeyState()
        if info is None or mask_problem(info, p) is not None:
            return None
        return info

    def _task(self, mc: MotorContext, p: RocketInteractParams) -> TaskDef:
        return TaskDef(
            name=self.spec.name,
            summary=self.spec.summary,
            prompt="",
            params_model=RocketInteractParams,
            safety=task_safety(p.interaction, blocks=tuple(p.blocks), target_entity=p.target_entity),
            gate_tags=self.spec.gate_tags,
            default_ticks=self.spec.default_tick_budget,
            max_ticks=self.spec.max_tick_budget,
            make_goal=lambda params, snap: make_goal(mc, params, snap),
            needs_tool=tuple(p.tool),
            required_fov=REQUIRED_FOV,
            pause_chunk_ticks=4,
        )

    def _abort(self, p: RocketInteractParams) -> AbortConfig:
        """The abort watch's config; a ``use`` call's goal screen is not an abort."""
        if p.interaction == "use" and p.screen is not None:
            st = ScreenType(p.screen)
            if st not in self.abort_cfg.allowed_screens:
                return replace(self.abort_cfg, allowed_screens=self.abort_cfg.allowed_screens + (st,))
        return self.abort_cfg

    # -- the run -----------------------------------------------------------------------------------------------------
    async def _run(self, mc: MotorContext, p: RocketInteractParams) -> MotorResult:
        ctx = mc.ctx
        self.stats = {}
        self._check_target(p)
        self.policy._require()
        frames = FrameFeed(ctx)
        if not frames.available:
            raise NotConfigured("motor.policy_rocket", "ROCKET-3 needs pixels: run it on a PixelBody (body.last_frame) or pass extras['frame_source']")
        snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
        needs_detector = p.interaction == "hunt" or (p.interaction == "use" and p.target_entity is not None)
        if needs_detector and snap.detections is None:
            raise fail(reason("detections_unavailable"), f"{p.interaction} on {p.target_entity} needs the entity detector; its channel is unknown")
        frame = await self._goal_frame(mc, frames, snap, p)
        target = self._target(frame, p)
        t0 = self._clock()
        info = await self._point(mc, frame, target, p, reset_memory=True)
        rocket: dict[str, Any] = {"goal": info.as_dict(), "goal_setup_ms": round((self._clock() - t0) * 1000.0, 1), "goal_view_fov": fov_in_force(mc, snap), "world_paused_for_goal": mc.pause_tier}
        self.stats = {"rocket": rocket}
        bad = mask_problem(info, p)
        if bad is not None:
            raise fail(reason("mask_rejected"), bad, data={"rocket": rocket})

        async def repoint(mc_: MotorContext, snap_: Snapshot, frame_: Any) -> GoalInfo | None:
            return await self._repoint(mc_, snap_, frame_, p)

        run = _RocketRun(self.policy, self._task(mc, p), params=p, repoint=repoint, clock=self._clock, sleep=self._sleep, abort=self._abort(p), max_consecutive_alarms=self.max_consecutive_alarms)
        try:
            res = await run._run(mc, p)
        except MotorAbort as exc:
            res = exc.result
        rocket.update(run.rocket_stats())
        self.stats = {**run.stats, "rocket": rocket}
        return res.with_data(**self.stats)


def build_rocket_skills(policy: RocketPolicy, **kw: Any) -> list[RocketInteractSkill]:
    return [RocketInteractSkill(policy, **kw), RocketInteractSkill(policy, protected=True, **kw)]


def register_rocket_skills(registry: Any, policy: RocketPolicy, **kw: Any) -> list[str]:
    """Register both skills (the runner does this through ``rsg.motor.register(registry, policy=...)``
    too: ``RocketPolicy.task_skills()`` with ``task_skills_only``)."""
    names = []
    for s in build_rocket_skills(policy, **kw):
        registry.register(s)
        names.append(s.spec.name)
    return names
