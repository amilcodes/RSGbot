"""Learned task skills: ``policy.chop_tree``, ``policy.mine_stone``, ``policy.mine_ore``,
``policy.explore`` (an experiment against the scripted motor; research only).

Each skill runs the learned controller (VPT or STEVE-1, :class:`~rsg.policy_vpt.policy.
NativeVptPolicy`) on the current pixels until a **goal check** finds observational evidence:

==================  ==================================================================  =========
skill               goal check (evidence)                                               default
==================  ==================================================================  =========
policy.chop_tree    hotbar count of logs (``*_log``/``*_wood``) up by ``logs`` (HUD)    1 log
policy.mine_stone   hotbar count of cobblestone up by ``cobblestone`` (HUD); needs a    1
                    pickaxe in the hotbar
policy.mine_ore     hotbar count of ``items`` (coal, raw iron ore ...) up by ``count``  1
                    (HUD); needs a pickaxe
policy.explore      horizontal distance from the start >= ``distance`` blocks (F3)      24 blocks
==================  ==================================================================  =========

A policy that merely stops proves nothing: without the evidence the outcome is FAILED
(``policy.budget_exhausted``), or PARTIAL when some progress was seen. Breaks of the targeted
block seen on F3 are counted in the stats (``breaks_seen``) but never count as success: the
item has to reach the hotbar.

**Tick budget.** ``max_ticks`` (default per skill), capped by the call's tick budget.

**Settings.** VPT and STEVE-1 were trained at FOV 70 (MineRL's ``fov_range [70, 70]``). Each
skill declares ``required_fov = 70``; ``settings="auto"`` switches the FOV with the options
menu around the skill in the pause tier (``rsg.motor.fov.fov_for``, restored afterwards) and
refuses with ``policy.settings_mismatch`` in the realtime tier; ``"require"`` always refuses,
``"ignore"`` runs anyway and records the mismatch. Other differences from the training setup
are not switched and are recorded in ``stats["setup"]``: F3 open (the overlay text covers
both sides of the frame), GUI scale and window aspect, gamma, graphics, view bobbing.

**Timing modes** (``stats["mode"]``):

* ``realtime`` (realtime tier): capture -> infer -> apply ``chunk_ticks`` ticks, paced to
  50 ms (exact-tick bodies advance one tick per action). End-to-end latency over the alarm
  bound drops the chunk and runs safe idle; three in a row fail with
  ``policy.latency_alarm`` (as ``PolicySkill``).
* ``pause_chunked`` (pause tier): the model infers while the world is paused (no IGT cost),
  then the world runs ``chunk_ticks`` ticks (default 4) and pauses again
  (:class:`rsg.motor.stepping.Stepper`; the frame and the readings are captured before the
  pause menu covers the screen). The pause releases held keys, which would reset mining, so
  after a chunk that ends with ``attack`` held the world is **not** paused: the next
  inference runs with the world going and the attack still held (its time is IGT spent,
  reported as ``unpaused_infer_ms``).
* ``tick_stepped`` (practice/training runs): with ``extras["tick_stepper"]`` (an object with
  async ``freeze()``, ``step(n)``, ``unfreeze()``, e.g. the practice mod's tick stepper
  minted by ``rsg.training``), the world is frozen while the model thinks and stepped one tick
  per action, exactly as MineRL trained VPT.

**Safety.** Every tick's action passes the Track B ``ActionShield``, then the task's
:class:`~rsg.policy_vpt.safety.TaskActionFilter`, then the shield again (a filter can only
narrow). :class:`~rsg.policy_vpt.safety.AbortWatch` stops the skill on damage, falls, fire,
nearby lava or hostiles, an opened screen, death or a dimension change. Cancellation, lease
revocation and an alarm pause (any pause the skill did not take) stop it at the next tick, so
reflexes and alarms always preempt it. The skills run only in the Overworld.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.body import KeyState
from rsg.core.errors import NotConfigured
from rsg.core.evidence import Evidence
from rsg.core.items import SlotState
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.core.units import Dimension, ticks_to_seconds
from rsg.motor.context import MotorContext, fail, run_primitive
from rsg.motor.fov import client_profile, fov_for, fov_in_force
from rsg.motor.policy.actions import PolicyAction
from rsg.motor.policy.runtime import PolicySkill
from rsg.motor.policy.shield import ActionShield
from rsg.motor.result import MotorResult
from rsg.motor.sense import Snapshot
from rsg.motor.stepping import Stepper

from .chunking import MAX_HOLD_TICKS, ChunkConfig, expand
from .reasons import reason
from .safety import EXPLORE_BLOCKS, LOG_BLOCKS, ORE_BLOCKS, STONE_BLOCKS, AbortConfig, AbortWatch, TaskActionFilter, TaskSafety

REQUIRED_FOV = 70
TRAINING_SETUP = {"fov": 70, "f3_open": False, "gui_scale_hotbar_frac": 0.061, "aspect": 16 / 9, "view_bobbing": True, "graphics": "fancy", "gamma": "0 (contractors) / 2 (MineRL)"}
SettingsMode = Literal["auto", "switch", "require", "ignore"]


# -- params -------------------------------------------------------------------------------------------------------
class LearnedParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_ticks: int | None = Field(None, ge=20, le=20 * 600)
    chunk_ticks: int | None = Field(None, ge=1, le=MAX_HOLD_TICKS)
    prompt: str | None = Field(None, min_length=1, max_length=120)  # STEVE-1 goal override (visual prompt name or text)
    settings: SettingsMode = "auto"


class ChopTreeParams(LearnedParams):
    logs: int = Field(1, ge=1, le=64)


class MineStoneParams(LearnedParams):
    cobblestone: int = Field(1, ge=1, le=64)


class MineOreParams(LearnedParams):
    items: tuple[str, ...] = ("minecraft:coal", "minecraft:iron_ore")
    count: int = Field(1, ge=1, le=16)

    @field_validator("items")
    @classmethod
    def _ns(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if not v or any(not i.startswith("minecraft:") for i in v):
            raise ValueError("items are namespaced item ids (minecraft:coal ...)")
        return v


class ExploreParams(LearnedParams):
    distance: float = Field(24.0, ge=4.0, le=512.0)


# -- goal checks ---------------------------------------------------------------------------------------------------
def hotbar_count(snap: Snapshot, patterns: tuple[str, ...]) -> int | None:
    """Items in the hotbar matching ``patterns``; None when any slot is unreadable."""
    hb = snap.hotbar
    if hb is None or any(s.state is SlotState.UNKNOWN for s in hb):
        return None
    return sum(s.stack.count for s in hb if s.stack is not None and any(fnmatch.fnmatchcase(s.stack.item, p) for p in patterns))


def hotbar_has_room(snap: Snapshot, patterns: tuple[str, ...], stack_max: int = 64) -> bool:
    hb = snap.hotbar or ()
    for s in hb:
        if s.state is SlotState.EMPTY:
            return True
        if s.stack is not None and any(fnmatch.fnmatchcase(s.stack.item, p) for p in patterns) and s.stack.count < stack_max:
            return True
    return False


class TaskGoal:
    def evidence(self, snap: Snapshot) -> Evidence | None:
        raise NotImplementedError

    def progress(self, snap: Snapshot | None) -> dict[str, Any]:
        raise NotImplementedError

    def partial(self, snap: Snapshot) -> Evidence | None:
        return None


class HotbarCountGoal(TaskGoal):
    def __init__(self, start: Snapshot, patterns: tuple[str, ...], need: int, what: str) -> None:
        n0 = hotbar_count(start, patterns)
        if n0 is None:
            raise fail(reason("goal_unreadable"), f"the hotbar is unreadable: cannot count {what}")
        if not hotbar_has_room(start, patterns):
            raise fail(reason("goal_unreadable"), f"no hotbar room for {what}: a pickup would go to the main inventory, which the HUD does not show")
        self.patterns, self.need, self.what, self.start = patterns, int(need), what, n0
        self.best = n0

    def _n(self, snap: Snapshot) -> int | None:
        n = hotbar_count(snap, self.patterns)
        if n is not None:
            self.best = max(self.best, n)
        return n

    def evidence(self, snap: Snapshot) -> Evidence | None:
        n = self._n(snap)
        if n is not None and n - self.start >= self.need:
            return snap.hud_evidence(f"hotbar {self.what}: {self.start} -> {n} (+{n - self.start}, needed +{self.need})", before=self.start, after=n)
        return None

    def partial(self, snap: Snapshot) -> Evidence | None:
        n = self._n(snap)
        if n is not None and n > self.start:
            return snap.hud_evidence(f"hotbar {self.what}: {self.start} -> {n} (needed +{self.need})", before=self.start, after=n)
        return None

    def progress(self, snap: Snapshot | None) -> dict[str, Any]:
        n = hotbar_count(snap, self.patterns) if snap is not None else None
        return {"what": self.what, "start": self.start, "now": n, "best": self.best, "need": self.need}


class DistanceGoal(TaskGoal):
    def __init__(self, start: Snapshot, distance: float) -> None:
        if start.position is None:
            raise fail(reason("goal_unreadable"), "F3 position unreadable: cannot measure the distance explored")
        self.p0, self.distance, self.best = start.position, float(distance), 0.0

    def _d(self, snap: Snapshot) -> float | None:
        p = snap.position
        if p is None:
            return None
        d = math.hypot(p.x - self.p0.x, p.z - self.p0.z)
        self.best = max(self.best, d)
        return d

    def evidence(self, snap: Snapshot) -> Evidence | None:
        d = self._d(snap)
        if d is not None and d >= self.distance:
            return snap.f3_evidence(f"moved {d:.1f} blocks from ({self.p0.x:.1f}, {self.p0.z:.1f})", before=[self.p0.x, self.p0.z], after=[snap.position.x, snap.position.z])  # type: ignore[union-attr]
        return None

    def partial(self, snap: Snapshot) -> Evidence | None:
        d = self._d(snap)
        if d is not None and d >= 0.25 * self.distance:
            return snap.f3_evidence(f"moved {d:.1f} of {self.distance:.0f} blocks", before=[self.p0.x, self.p0.z], after=[snap.position.x, snap.position.z])  # type: ignore[union-attr]
        return None

    def progress(self, snap: Snapshot | None) -> dict[str, Any]:
        return {"distance": round(self._d(snap) or 0.0, 2) if snap is not None else None, "best": round(self.best, 2), "need": self.distance}


LOG_ITEMS = ("minecraft:*_log", "minecraft:*_wood")
PICKAXES = ("minecraft:*_pickaxe",)
AXES = ("minecraft:*_axe",)


# -- task definitions ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class TaskDef:
    name: str
    summary: str
    prompt: str  # STEVE-1 visual prompt (VPT ignores it)
    params_model: type[LearnedParams]
    safety: TaskSafety
    gate_tags: tuple[str, ...]
    default_ticks: int
    max_ticks: int
    make_goal: Callable[[Any, Snapshot], TaskGoal]
    needs_tool: tuple[str, ...] = ()  # one of these must be in the hotbar (selected at the start)
    prefer_tool: tuple[str, ...] = ()  # selected at the start when present
    required_fov: int = REQUIRED_FOV
    pause_chunk_ticks: int = 4


_COMMON_TAGS = ("unsneaked_move_near_edge", "sprint", "look_at_enderman")

TASKS: tuple[TaskDef, ...] = (
    TaskDef(
        name="policy.chop_tree",
        summary="Learned controller (VPT/STEVE-1, experimental): approach a tree and chop logs until the hotbar shows more",
        prompt="wood",
        params_model=ChopTreeParams,
        safety=TaskSafety(attack_blocks=LOG_BLOCKS, allow_hotbar=False),
        gate_tags=_COMMON_TAGS,
        default_ticks=20 * 60,
        max_ticks=20 * 300,
        make_goal=lambda p, s: HotbarCountGoal(s, LOG_ITEMS, p.logs, "logs"),
        prefer_tool=AXES,
    ),
    TaskDef(
        name="policy.mine_stone",
        summary="Learned controller (VPT/STEVE-1, experimental): dig down to stone and mine cobblestone with a pickaxe",
        prompt="dig",
        params_model=MineStoneParams,
        safety=TaskSafety(attack_blocks=STONE_BLOCKS, allow_hotbar=False),
        gate_tags=_COMMON_TAGS + ("lava_adjacent", "tunnel_1x2_plain"),
        default_ticks=20 * 60,
        max_ticks=20 * 300,
        make_goal=lambda p, s: HotbarCountGoal(s, ("minecraft:cobblestone",), p.cobblestone, "cobblestone"),
        needs_tool=PICKAXES,
    ),
    TaskDef(
        name="policy.mine_ore",
        summary="Learned controller (VPT/STEVE-1, experimental): find and mine ore (coal, iron) with a pickaxe",
        prompt="dig",
        params_model=MineOreParams,
        safety=TaskSafety(attack_blocks=ORE_BLOCKS, allow_hotbar=False),
        gate_tags=_COMMON_TAGS + ("lava_adjacent", "tunnel_1x2_plain"),
        default_ticks=20 * 120,
        max_ticks=20 * 600,
        make_goal=lambda p, s: HotbarCountGoal(s, tuple(p.items), p.count, "/".join(i.split(":")[1] for i in p.items)),
        needs_tool=PICKAXES,
    ),
    TaskDef(
        name="policy.explore",
        summary="Learned controller (VPT/STEVE-1, experimental): cross terrain away from here (F3-verified distance)",
        prompt="explore",
        params_model=ExploreParams,
        safety=TaskSafety(attack_blocks=EXPLORE_BLOCKS, allow_hotbar=False),
        gate_tags=_COMMON_TAGS,
        default_ticks=20 * 60,
        max_ticks=20 * 300,
        make_goal=lambda p, s: DistanceGoal(s, p.distance),
    ),
)
TASK_NAMES: tuple[str, ...] = tuple(t.name for t in TASKS)


# -- frames ---------------------------------------------------------------------------------------------------------
def _raw_body(body: Any) -> Any:
    lease = getattr(body, "_lease", None)
    lock = getattr(lease, "_lock", None)
    return getattr(lock, "raw_body", None)


class FrameFeed:
    """Pixels for a capture: the body's own frame of that capture when it keeps one
    (``last_frame`` with the capture's ``frame_id``: readings and pixels from the same image),
    else a grab from ``extras["frame_source"]`` taken next to the capture."""

    def __init__(self, ctx: SkillContext) -> None:
        self.source = ctx.extras.get("frame_source")
        self.bodies = [b for b in (ctx.body, _raw_body(ctx.body)) if b is not None]
        self.paired = 0
        self.grabbed = 0

    @property
    def available(self) -> bool:
        return self.source is not None or any(hasattr(b, "last_frame") for b in self.bodies)

    async def grab(self) -> Any:
        if self.source is None:
            return None
        self.grabbed += 1
        return await self.source.grab()

    def paired_frame(self, snap: Snapshot) -> Any:
        fid = snap.obs.frame_id
        for b in self.bodies:
            f = getattr(b, "last_frame", None)
            if f is not None and fid is not None and getattr(f, "frame_id", None) == fid:
                self.paired += 1
                return f
        return None


# -- the skill ------------------------------------------------------------------------------------------------------
@dataclass
class _Run:
    steps: int = 0
    ticks: int = 0
    pauses: int = 0
    alarms: int = 0
    stale: int = 0
    infer_ms: list[float] = field(default_factory=list)
    unpaused_infer_ms: float = 0.0
    breaks_seen: int = 0
    attack_ticks: int = 0
    camera_deg: float = 0.0


def _pct(xs: list[float]) -> dict[str, float] | None:
    if not xs:
        return None
    a = np.asarray(xs)
    return {"p50": round(float(np.percentile(a, 50)), 1), "p95": round(float(np.percentile(a, 95)), 1), "max": round(float(a.max()), 1), "n": len(xs)}


class LearnedTaskSkill:
    """One learned task (see the module docstring) under the skill executor."""

    def __init__(
        self,
        policy: Any,
        task: TaskDef,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        abort: AbortConfig | None = None,
        max_consecutive_alarms: int = 3,
    ) -> None:
        self.policy = policy
        self.task = task
        self.abort_cfg = abort or AbortConfig()
        self.max_consecutive_alarms = int(max_consecutive_alarms)
        self._clock = clock
        self._sleep = sleep
        self.spec = SkillSpec(
            name=task.name,
            summary=task.summary[:200],
            params_model=task.params_model,
            default_tick_budget=task.default_ticks,
            max_tick_budget=task.max_ticks,
            gate_tags=task.gate_tags,
            risk=RiskClass.HIGH,
            realtime_safe_idle=True,
        )
        self.stats: dict[str, Any] = {}

    async def run(self, ctx: SkillContext) -> Outcome:
        mc = MotorContext(ctx)
        params = self.spec.params_model.model_validate(ctx.call.params) if self.spec.params_model is not None else LearnedParams()
        return (await run_primitive(self._run(mc, params))).to_outcome(ctx.call)

    async def safe_idle(self, ctx: SkillContext) -> None:
        if not ctx.body.lease_active or ctx.clock.paused:
            return
        await ctx.body.release_all()
        await ctx.body.set_keys(KeyState(sneak=True))

    # -- helpers ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _monitor(mc: MotorContext) -> LatencyMonitor:
        m = mc.ctx.extras.get("latency")
        if isinstance(m, LatencyMonitor):
            return m
        m = LatencyMonitor(publish=mc.ctx.bus.publish)
        mc.ctx.extras["latency"] = m
        return m

    def _mode(self, mc: MotorContext) -> str:
        if mc.ctx.extras.get("tick_stepper") is not None:
            return "tick_stepped"
        if mc.pause_tier and mc.config.pause_stepping:
            return "pause_chunked"
        return "realtime"

    def _chunk(self, mode: str, params: LearnedParams) -> ChunkConfig:
        pol = getattr(self.policy, "chunk", None)
        camera = pol.camera if isinstance(pol, ChunkConfig) else "first"
        if params.chunk_ticks is not None:
            return ChunkConfig(ticks=params.chunk_ticks, camera=camera)
        base = pol.ticks if isinstance(pol, ChunkConfig) else 1
        if mode == "pause_chunked":
            return ChunkConfig(ticks=max(base, self.task.pause_chunk_ticks), camera=camera)
        return ChunkConfig(ticks=base, camera=camera)

    def _setup_diff(self, mc: MotorContext, fov: float) -> dict[str, Any]:
        p = client_profile(mc)
        return {
            "fov": fov,
            "f3_open": p.f3_open,
            "gui_scale": p.gui_scale,
            "window": [p.window_width, p.window_height],
            "gamma": p.gamma,
            "graphics": p.graphics,
            "view_bobbing": p.view_bobbing,
            "trained_with": TRAINING_SETUP,
        }

    async def _select_tool(self, mc: MotorContext, snap: Snapshot) -> str | None:
        hb = snap.hotbar
        if hb is None:
            return None
        pats = self.task.needs_tool or self.task.prefer_tool
        if not pats:
            return None
        for i, s in enumerate(hb):
            if s.stack is not None and any(fnmatch.fnmatchcase(s.stack.item, p) for p in pats):
                if snap.selected_slot != i:
                    await mc.ensure_running()
                    await mc.body.select_slot(i)
                return s.stack.item
        if self.task.needs_tool:
            raise fail(reason("missing_tool"), f"{self.task.name} needs one of {list(self.task.needs_tool)} in the hotbar")
        return None

    async def _decide(self, frame: Any, snap: Snapshot, instruction: str, step: int) -> tuple[list[PolicyAction], float, dict[str, Any]]:
        """One model decision -> per-tick actions (before safety), inference ms, info."""
        decide = getattr(self.policy, "decide", None)
        t0 = self._clock()
        if callable(decide):
            d = await decide(frame)
            ms = float(getattr(d, "infer_ms", (self._clock() - t0) * 1000.0))
            return [d.action], ms, dict(getattr(d, "info", {}) or {})
        from rsg.motor.policy.protocol import PolicyInput  # noqa: PLC0415

        out = await self.policy.act(PolicyInput(observation=snap.obs, frame=frame, instruction=instruction, step=step, tick=snap.tick))
        ms = (self._clock() - t0) * 1000.0
        return list(out.chunk.actions), ms, dict(out.info or {})

    # -- the run ---------------------------------------------------------------------------------------------------------
    async def _run(self, mc: MotorContext, params: LearnedParams) -> MotorResult:
        ctx = mc.ctx
        task = self.task
        frames = FrameFeed(ctx)
        if getattr(self.policy, "needs_frames", True) and not frames.available:
            raise NotConfigured("motor.policy", "the learned controller needs pixels: run it on a PixelBody (body.last_frame) or pass extras['frame_source']")
        mode = self._mode(mc)
        chunk = self._chunk(mode, params)
        budget = min(int(params.max_ticks or task.default_ticks), int(ctx.call.tick_budget or task.max_ticks), task.max_ticks)
        snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
        if snap.dimension is not None and snap.dimension is not Dimension.OVERWORLD and task.safety.overworld_only:
            raise fail(reason("wrong_dimension"), f"{task.name} runs only in the Overworld (in {snap.dimension.value})")
        tool = await self._select_tool(mc, snap)
        goal = task.make_goal(params, snap)
        fov_now = fov_in_force(mc, snap)
        settings_mode = params.settings
        if settings_mode == "auto":
            settings_mode = "switch" if mc.pause_tier else "require"
        fov_ok = abs(fov_now - task.required_fov) < 0.5
        if not fov_ok and settings_mode == "require":
            raise fail(reason("settings_mismatch"), f"FOV {fov_now:g} in force; the policy was trained at {task.required_fov} (settings='switch' in the pause tier, or 'ignore')")
        run = _Run()
        shield = ActionShield(mc)
        filt = TaskActionFilter(mc, task.safety)
        watch = AbortWatch(snap, task.safety, self.abort_cfg)
        monitor = self._monitor(mc)
        instruction = params.prompt or task.prompt
        self.stats = {"mode": mode, "chunk_ticks": chunk.ticks, "chunk_camera": chunk.camera, "budget_ticks": budget, "tool": tool, "model": getattr(self.policy, "name", "?")}
        stepper = Stepper(mc, need=(ObsChannel.F3, ObsChannel.HUD)) if mode == "pause_chunked" else None
        ticker = ctx.extras.get("tick_stepper") if mode == "tick_stepped" else None
        outcome: MotorResult | None = None
        async with contextlib.AsyncExitStack() as stack:
            fov_info: dict[str, Any] = {"in_force": fov_now, "mode": settings_mode}
            if not fov_ok and settings_mode == "switch":
                fov_info = await stack.enter_async_context(fov_for(mc, task.required_fov))
                fov_info["mode"] = "switch"
                snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
            self.stats["fov"] = fov_info
            self.stats["setup"] = self._setup_diff(mc, task.required_fov if (fov_ok or settings_mode == "switch") else fov_now)
            await self.policy.reset(instruction)
            self.stats["goal_source"] = getattr(self.policy, "goal_source", None)
            if ticker is not None:
                await ticker.freeze()
                stack.push_async_callback(ticker.unfreeze)
            if stepper is not None:
                stack.push_async_callback(stepper.finish)
            stack.push_async_callback(mc.release)
            frame = frames.paired_frame(snap) or await frames.grab()
            if stepper is not None:
                # think while paused from the very first decision
                async def _grab() -> None:
                    nonlocal frame
                    frame = await frames.grab() if frames.source is not None else None

                snap = await stepper.step(_grab)
                frame = frames.paired_frame(snap) or frame
                run.pauses = stepper.pauses
            prev_target: tuple[Any, str | None] | None = None
            alarm_ms = monitor.budgets.get(Layer.MOTOR_E2E).alarm_ms
            tick_s = ticks_to_seconds(1)
            exact = bool(mc.body.capabilities.exact_ticks)
            while run.ticks < budget:
                mc.check_cancel()
                stop = watch.check(snap)
                if stop is not None:
                    outcome = MotorResult.failure(stop[0], stop[1], data={})
                    break
                ev = goal.evidence(snap)
                if ev is not None:
                    outcome = MotorResult.success([ev])
                    break
                if frame is None:
                    raise NotConfigured("motor.policy", "no frame for this capture (the body keeps no last_frame and there is no frame_source)")
                t_obs = self._clock()
                world_running = not ctx.clock.paused
                acts, infer_ms, _info = await self._decide(frame, snap, instruction, run.steps)
                run.steps += 1
                run.infer_ms.append(infer_ms)
                monitor.record(Layer.MOTOR_INFERENCE, infer_ms)
                if world_running and mode == "pause_chunked":
                    run.unpaused_infer_ms += infer_ms
                ticks: list[PolicyAction] = []
                for a in acts:
                    ticks.extend(expand(a, chunk) if len(acts) == 1 else [a])
                ticks = ticks[: max(1, budget - run.ticks)]
                safe = filt.guard_chunk([self._safe(shield, filt, snap, a) for a in ticks])
                if mode == "realtime":
                    e2e = (self._clock() - t_obs) * 1000.0
                    if e2e > alarm_ms:
                        monitor.record(Layer.MOTOR_E2E, e2e)
                        run.alarms += 1
                        run.stale += 1
                        await self.safe_idle(ctx)
                        if run.stale >= self.max_consecutive_alarms:
                            self._finish_stats(run, shield, filt, goal, snap, frames)
                            raise fail("policy.latency_alarm", f"{run.stale} consecutive decisions over {alarm_ms:g} ms (last {e2e:.0f} ms)", data=dict(self.stats))
                        snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
                        frame = frames.paired_frame(snap) or await frames.grab()
                        continue
                    run.stale = 0
                    await self._play(mc, safe, run, exact, tick_s, monitor=monitor, t_obs=t_obs)
                    snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
                    frame = frames.paired_frame(snap) or await frames.grab()
                elif mode == "tick_stepped":
                    await mc.ensure_running()
                    for a in safe:
                        mc.check_cancel()
                        await PolicySkill._apply(mc, a)
                        await ticker.step(1)
                        self._count(run, a)
                    snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
                    frame = frames.paired_frame(snap) or await frames.grab()
                else:  # pause_chunked
                    grabbed: list[Any] = []

                    async def _act(safe: list[PolicyAction] = safe) -> None:
                        await self._play(mc, safe, run, exact, tick_s)
                        if frames.source is not None:
                            grabbed.append(await frames.grab())

                    if safe[-1].keys.attack:
                        # mining: the pause would release the attack and reset the break progress
                        await mc.ensure_running()
                        await _act()
                        held = safe[-1].keys
                        if held.forward or held.back or held.left or held.right or held.jump or held.sprint:
                            # the next inference runs with the world going: keep the attack, but do not
                            # keep walking on a hazard check made before this chunk
                            keep = KeyState(attack=True, sneak=held.sneak)
                            await mc.body.set_keys(keep)
                            mc.keys = keep
                        snap = await mc.snap(ObsChannel.F3, ObsChannel.HUD)
                    else:
                        snap = await stepper.step(_act)  # type: ignore[union-attr]
                        run.pauses = stepper.pauses  # type: ignore[union-attr]
                    frame = frames.paired_frame(snap) or (grabbed[-1] if grabbed else None)
                prev_target = self._track_breaks(run, prev_target, safe[-1], snap)
            final = snap  # the last capture: in the pause tier it was taken before the pause menu covered the HUD
            self._finish_stats(run, shield, filt, goal, final, frames)
            if outcome is None:
                ev = goal.evidence(final)
                if ev is not None:
                    outcome = MotorResult.success([ev])
                else:
                    part = goal.partial(final)
                    outcome = MotorResult.failure(reason("budget_exhausted"), f"{run.ticks} of {budget} ticks; {goal.progress(final)}", evidence=[part] if part else (), partial=part is not None)
        return outcome.model_copy(update={"data": {**dict(outcome.data), **self.stats}})

    def _safe(self, shield: ActionShield, filt: TaskActionFilter, snap: Snapshot, a: PolicyAction) -> PolicyAction:
        x = shield.apply(snap, a)
        x = filt.apply(x, snap)
        return shield.apply(snap, x)

    @staticmethod
    def _count(run: _Run, a: PolicyAction) -> None:
        run.ticks += 1
        if a.keys.attack:
            run.attack_ticks += 1
        run.camera_deg += abs(a.d_yaw) + abs(a.d_pitch)

    async def _play(self, mc: MotorContext, safe: list[PolicyAction], run: _Run, exact: bool, tick_s: float, *, monitor: LatencyMonitor | None = None, t_obs: float | None = None) -> None:
        for i, a in enumerate(safe):
            mc.check_cancel()
            t_step = self._clock()
            await PolicySkill._apply(mc, a)
            if i == 0 and monitor is not None and t_obs is not None:
                monitor.record(Layer.MOTOR_E2E, (self._clock() - t_obs) * 1000.0)
            if exact:
                await mc.body.wait_ticks(1)
            else:
                remaining = tick_s - (self._clock() - t_step)
                if remaining > 0:
                    await self._sleep(remaining)
            self._count(run, a)

    @staticmethod
    def _track_breaks(run: _Run, prev: tuple[Any, str | None] | None, last: PolicyAction, snap: Snapshot) -> tuple[Any, str | None] | None:
        """Count F3-visible breaks: the attacked block changed id, or vanished with the camera still."""
        tb, tid = snap.targeted_block, snap.targeted_block_id
        if prev is not None and last.keys.attack:
            same_view = abs(last.d_yaw) < 0.5 and abs(last.d_pitch) < 0.5
            if (tb == prev[0] and tid != prev[1]) or (tb != prev[0] and same_view and not (last.keys.forward or last.keys.back or last.keys.left or last.keys.right)):
                run.breaks_seen += 1
        return (tb, tid) if last.keys.attack and tb is not None else None

    def _finish_stats(self, run: _Run, shield: ActionShield, filt: TaskActionFilter, goal: TaskGoal, snap: Snapshot | None, frames: FrameFeed) -> None:
        vetoes = {f"shield.{k}": v for k, v in shield.vetoes.items()}
        vetoes.update({f"task.{k}": v for k, v in filt.vetoes.items()})
        self.stats.update(
            steps=run.steps,
            ticks=run.ticks,
            pauses=run.pauses,
            alarms=run.alarms,
            infer_ms=_pct(run.infer_ms),
            unpaused_infer_ms=round(run.unpaused_infer_ms, 1),
            attack_ticks=run.attack_ticks,
            camera_deg=round(run.camera_deg, 1),
            breaks_seen=run.breaks_seen,
            vetoes=vetoes,
            progress=goal.progress(snap),
            frames={"paired": frames.paired, "grabbed": frames.grabbed},
        )


def build_task_skills(policy: Any, **kw: Any) -> list[LearnedTaskSkill]:
    return [LearnedTaskSkill(policy, t, **kw) for t in TASKS]


def register_task_skills(registry: Any, policy: Any, **kw: Any) -> list[str]:
    names = []
    for s in build_task_skills(policy, **kw):
        registry.register(s)
        names.append(s.spec.name)
    return names
