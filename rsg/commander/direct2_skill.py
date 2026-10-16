"""Direct v2's block actions and scan as registered skills (docs/DIRECT_V2.md section 3).

``direct.block`` runs ``mine_at`` and ``clear_path_to``; ``direct.scan`` runs ``scan``. They are skills so
``run_skill_call``, the body lease, abort polling, cancellation, key release, alarms / reflexes and the
Commander's interrupt apply as to any skill. Registered only for ``granularity: direct2`` (v1 Direct and
the Commander keep their registry, so their OFFERED line is unchanged).

* **mine_at**: turn exactly to the (yaw, pitch) the planner resolved from the model's pixel / cell / mark
  (``motor.look_to``, closed loop on the F3 facing) and read the F3 targeted block. Out of reach (4.5 b) ->
  FAILED ``direct.out_of_reach``. The expected block -> ``motor.break_block`` with ``expect_id`` (never
  underfoot or overhead, lava checks, F3-verified) holding the best hotbar tool. A soft block in front
  (leaves, grass, dirt, sand, gravel, snow ...) -> broken, re-aim, up to ``max_blocks``. A hard block that
  is not the expected one -> FAILED ``direct.target_mismatch``.
* **clear_path_to**: the same aim; the aim point becomes the targeted block (F3 shows it up to 20 blocks
  away), then repeat: the expected block in reach -> OK (the crosshair is left on it); a soft block in
  reach -> broken; nothing in reach -> one walking step (about 1 block) toward the aim point, hazard-gated
  like ``direct.prims`` moves (visible lava, known deep drops; damage releases the keys), with one
  jump-step retry when blocked; re-aim at the aim point.
* **scan**: the views come back as thumbnails on the next turn. It uses the motor-fixes instant frozen
  sweep (``instant_sweep(mc, yaws, pitch) -> [(yaw, pitch, frame, f3)]``) when that exists; until it
  lands, a temporary sweep through ``motor.look_to`` (move-pause-check: the world pauses between aim
  corrections in the pause tier) with a frame per view, then the facing is restored.
  TODO(motor-fixes): drop the temporary sweep once ``instant_sweep`` is published (live/notes.md).
"""

from __future__ import annotations

import importlib
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import KeyState
from rsg.core.outcome import Outcome, OutcomeStatus, register_reason_codes
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.core.units import Vec3, wrap_degrees

from .direct_skill import hazard_block, hurt
from .macros import delegate, poll_aborts

BLOCK_SKILL = "direct.block"
SCAN_SKILL = "direct.scan"
PIE_SKILL = "direct.pie_scan"
SCAN_EXTRAS_KEY = "direct2.scan_buffer"

REASONS = {
    "out_of_reach": "the targeted block is beyond reach (clear_path_to it first)",
    "nothing_targeted": "the crosshair names no block in this direction",
    "hard_block": "a hard block that is not the expected one is in the way",
    "blocked": "the walking step made no progress (a wall or a hole edge)",
    "too_many_blocks": "max_blocks soft blocks broken and the target is still not reached",
    "no_facing": "target=crosshair needs an F3 facing reading",
}
register_reason_codes("direct", REASONS)

SOFT_EXACT = frozenset(
    "minecraft:" + n
    for n in (
        "grass", "tall_grass", "fern", "large_fern", "dead_bush", "vine", "dirt", "coarse_dirt", "grass_block", "podzol", "mycelium",
        "sand", "red_sand", "gravel", "snow", "snow_block", "clay", "farmland", "grass_path", "sweet_berry_bush", "sugar_cane",
        "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip", "orange_tulip", "white_tulip", "pink_tulip",
        "oxeye_daisy", "cornflower", "lily_of_the_valley", "sunflower", "lilac", "rose_bush", "peony", "brown_mushroom", "red_mushroom",
        "seagrass", "tall_seagrass", "kelp", "kelp_plant", "cobweb", "soul_sand", "soul_soil",
    )
)
TOOL_TIERS = ("netherite", "diamond", "iron", "stone", "golden", "wooden")
SHOVEL_IDS = frozenset(n for n in SOFT_EXACT if any(k in n for k in ("dirt", "grass_block", "podzol", "mycelium", "sand", "gravel", "snow", "clay", "farmland", "grass_path", "soul_")))


def is_soft(block_id: str | None) -> bool:
    b = str(block_id or "")
    return b in SOFT_EXACT or b.endswith("_leaves")


def tool_kind(block_id: str | None) -> str | None:
    """axe | pickaxe | shovel | None (hand) for a block id (a rough 1.16 harvest table; never a plan input)."""
    b = str(block_id or "").removeprefix("minecraft:")
    if not b or b.endswith("_leaves"):
        return None
    if any(k in b for k in ("_log", "_wood", "_planks", "_stem", "hyphae", "crafting_table", "chest", "bookshelf", "_fence", "barrel", "pumpkin", "melon")):
        return "axe"
    if "minecraft:" + b in SHOVEL_IDS:
        return "shovel"
    if any(k in b for k in ("stone", "cobble", "_ore", "andesite", "diorite", "granite", "netherrack", "basalt", "blackstone", "obsidian", "terracotta", "brick", "deepslate", "furnace", "end_stone", "quartz", "iron_block", "gold_block", "magma")):
        return "pickaxe"
    return None


def best_tool(hotbar: Any, block_id: str | None) -> str | None:
    """The best tool of the right kind in the hotbar (an item id), or None (break with whatever is held)."""
    kind = tool_kind(block_id)
    if kind is None or not hotbar:
        return None
    have: dict[str, str] = {}
    for r in hotbar:
        st = getattr(r, "stack", None)
        item = str(getattr(st, "item", "") or "")
        if item.endswith("_" + kind):
            have[item.removeprefix("minecraft:").split("_")[0]] = item
    for tier in TOOL_TIERS:
        if tier in have:
            return have[tier]
    return None


class BlockParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["mine", "clear"]
    yaw: float | None = Field(None, ge=-180.0, le=180.0)  # None (target=crosshair): the facing when the action starts
    pitch: float | None = Field(0.0, ge=-90.0, le=90.0)
    expect: str | None = None  # an item id or a group (#logs ...); None (mine only): the first block
    max_blocks: int = Field(3, ge=1, le=12)
    max_steps: int = Field(12, ge=0, le=40)  # walking steps (clear only)
    hazard_gate: bool = True
    drop_limit: int = Field(3, ge=1, le=10)
    step_ticks: int = Field(5, ge=2, le=20)  # one walking step (~1 block at walking speed)


@dataclass
class _Run:
    broken: list[str] = field(default_factory=list)
    steps: int = 0
    aims: int = 0
    aim_ticks: int = 0

    def text(self) -> str:
        parts = []
        if self.broken:
            parts.append("broke " + ", ".join(self.broken))
        if self.steps:
            parts.append(f"{self.steps} step(s) walked")
        if self.aims:
            parts.append(f"{self.aims} aim(s) {self.aim_ticks} ticks")
        return "; ".join(parts)


def _members(expect: str | None) -> frozenset[str]:
    if not expect:
        return frozenset()
    from .dsl import item_members

    return frozenset(item_members(expect))


def _short(b: str | None) -> str:
    return str(b or "none").removeprefix("minecraft:")


class DirectBlock:
    spec = SkillSpec(
        name=BLOCK_SKILL,
        summary="Direct v2 block actions: mine_at (break exactly the aimed block, soft blocks in front first) and clear_path_to (break soft blocks and step until a target block is in reach)",
        params_model=BlockParams,
        default_tick_budget=1200,
        max_tick_budget=2400,
        risk=RiskClass.LOW,
    )

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def safe_idle(self, ctx: SkillContext) -> None:
        await ctx.body.release_all()

    async def run(self, ctx: SkillContext) -> Outcome:
        from rsg.motor.context import MotorAbort, MotorContext

        p = BlockParams(**ctx.call.params)
        mc = MotorContext(ctx)
        run = _Run()
        try:
            s0 = await mc.snap_motor()
            hp: dict[str, float | None] = {"ref": s0.health}
            if p.yaw is None or p.pitch is None:  # target=crosshair: keep the facing the earlier actions left
                if s0.facing is None:
                    return Outcome.failed(ctx.call, "direct.no_facing", "target=crosshair needs an F3 facing reading")
                p = p.model_copy(update={"yaw": float(wrap_degrees(s0.facing.yaw)), "pitch": float(s0.facing.pitch)})
            out = await (self._mine(ctx, mc, p, run, hp) if p.mode == "mine" else self._clear(ctx, mc, p, run, hp))
        except MotorAbort as abort:
            r = abort.result
            if r.reason in ("core.cancelled", "core.aborted", "core.preempted"):
                return Outcome.cancelled(ctx.call, r.reason, f"{run.text()}: {r.detail}"[:300])
            out = Outcome.failed(ctx.call, r.reason, r.detail[:300])
        except (ValueError, RuntimeError) as exc:
            out = Outcome.failed(ctx.call, "direct.primitive_error", f"{type(exc).__name__}: {exc}"[:300])
        finally:
            try:
                await mc.release()
            except Exception:  # noqa: BLE001
                pass
        done = run.text()
        detail = (out.detail or "") + (f" ({done})" if done else "")
        warn = mc.warnings_text()  # MotorConfig.safety "minimal": refusals that went ahead as warnings
        if warn:
            detail = f"{warn}; {detail}" if detail else warn
        return out.model_copy(update={"skill": ctx.call.skill, "call_id": ctx.call.call_id, "detail": detail[:400]})

    # -- pieces ---------------------------------------------------------------------------------------------
    async def _aim(self, ctx: SkillContext, mc: Any, yaw: float, pitch: float, run: _Run) -> Outcome | None:
        t0 = ctx.clock.igt_ticks()
        out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(wrap_degrees(yaw)), "pitch": float(max(-90.0, min(90.0, pitch))), "tol_deg": 1.0})
        run.aims += 1
        run.aim_ticks += max(0, ctx.clock.igt_ticks() - t0)
        return None if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) else out

    async def _break(self, ctx: SkillContext, mc: Any, s: Any, run: _Run) -> Outcome | None:
        tb, bid = s.targeted_block, s.targeted_block_id
        tool = best_tool(s.hotbar, bid)
        params: dict[str, Any] = {"x": tb.x, "y": tb.y, "z": tb.z, "expect_id": bid}
        if tool is not None:
            params["tool"] = tool
        out = await delegate(ctx, self.registry, "motor.break_block", params)
        if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
            return out
        run.broken.append(f"{_short(bid)} at {tb.x} {tb.y} {tb.z}" + (f" ({_short(tool)})" if tool else ""))
        return None

    @staticmethod
    def _reach(mc: Any, s: Any) -> tuple[float | None, float]:
        from rsg.motor.geometry import distance_to_block, hit_face

        reach = float(mc.facts.block_reach)
        if s.position is None or s.targeted_block is None:
            return None, reach
        eye = mc.eye(s.position)
        # where the crosshair ray meets the block, as the break measures it (aim_at_block: F3 names blocks up to 20 b out,
        # the attack reaches only block_reach along the ray); the nearest corner when the ray misses the box
        hit = hit_face(eye, s.facing, s.targeted_block) if getattr(s, "facing", None) is not None else None
        return (hit[0] if hit is not None else distance_to_block(eye, s.targeted_block)), reach

    async def _mine(self, ctx: SkillContext, mc: Any, p: BlockParams, run: _Run, hp: dict[str, float | None]) -> Outcome:
        want = _members(p.expect)
        for _ in range(p.max_blocks + 1):
            out = await self._aim(ctx, mc, p.yaw, p.pitch, run)
            if out is not None:
                return out
            s = await mc.snap_motor()
            bid = s.targeted_block_id
            if s.targeted_block is None or not bid or bid.endswith(":air"):
                return Outcome.failed(ctx.call, "direct.nothing_targeted", f"no block under the crosshair at yaw {p.yaw:.1f} pitch {p.pitch:.1f}")
            d, reach = self._reach(mc, s)
            tb = s.targeted_block
            if d is not None and d > reach:
                return Outcome.failed(ctx.call, "direct.out_of_reach", f"target is {_short(bid)} at {tb.x} {tb.y} {tb.z}, {d:.1f} b away (reach {reach:g}): clear_path_to it first")
            if not want or bid in want:
                out = await self._break(ctx, mc, s, run)
                if out is not None:
                    return out
                return await self._done(ctx, mc, hp, f"mined {_short(bid)} at {tb.x} {tb.y} {tb.z}")
            if not is_soft(bid) and not getattr(mc, "no_safety", False):  # safety none: the block in the way is mined
                return Outcome.failed(ctx.call, "direct.target_mismatch", f"target is {_short(bid)} at {tb.x} {tb.y} {tb.z}, not {p.expect} (hard block)")
            if len(run.broken) >= p.max_blocks:
                break
            out = await self._break(ctx, mc, s, run)  # a soft block in front: break it, re-aim the same ray
            if out is not None:
                return out
            stop = await hurt(ctx, mc, await mc.snap_motor(), hp, "mine_at", stop=not getattr(mc, "no_safety", False))
            if stop is not None:
                return stop
        return Outcome.failed(ctx.call, "direct.too_many_blocks", f"{len(run.broken)} soft blocks broken and {p.expect} not reached")

    async def _clear(self, ctx: SkillContext, mc: Any, p: BlockParams, run: _Run, hp: dict[str, float | None]) -> Outcome:
        from rsg.motor.geometry import facing_toward

        want = _members(p.expect)
        aim_pt: Vec3 | None = None  # the world point the crosshair keeps (the target once seen)
        yaw, pitch = p.yaw, p.pitch
        for _ in range(p.max_blocks + p.max_steps + 2):
            if aim_pt is not None:
                s = await mc.snap_motor()
                if s.position is not None:
                    try:
                        f = facing_toward(mc.eye(s.position), aim_pt, yaw)
                        yaw, pitch = f.yaw, f.pitch
                    except ValueError:
                        pass
            out = await self._aim(ctx, mc, yaw, pitch, run)
            if out is not None:
                return out
            s = await mc.snap_motor()
            bid, tb = s.targeted_block_id, s.targeted_block
            hit = tb is not None and bool(bid) and not str(bid).endswith(":air")
            d, reach = self._reach(mc, s) if hit else (None, float(mc.facts.block_reach))
            if hit and bid in want:
                aim_pt = Vec3(tb.x + 0.5, tb.y + 0.5, tb.z + 0.5)
                if d is not None and d <= reach - 0.25:
                    return await self._done(ctx, mc, hp, f"{_short(bid)} at {tb.x} {tb.y} {tb.z} in reach ({d:.1f} b) under the crosshair")
            elif hit and aim_pt is None:
                aim_pt = Vec3(tb.x + 0.5, tb.y + 0.5, tb.z + 0.5)  # the first block on the ray: keep heading for it
            if hit and bid not in want and d is not None and d <= reach - 0.1:  # the break's own margin (aim_at_block: reach - 0.05)
                if not is_soft(bid) and not getattr(mc, "no_safety", False):  # safety none: the block in the way is mined
                    return Outcome.failed(ctx.call, "direct.hard_block", f"{_short(bid)} at {tb.x} {tb.y} {tb.z} ({d:.1f} b) is in the way of {p.expect}")
                if len(run.broken) >= p.max_blocks:
                    return Outcome.failed(ctx.call, "direct.too_many_blocks", f"{len(run.broken)} soft blocks broken and {p.expect} not in reach")
                out = await self._break(ctx, mc, s, run)
                if out is not None:
                    return out
                if aim_pt is not None and tb is not None and (math.floor(aim_pt.x), math.floor(aim_pt.y), math.floor(aim_pt.z)) == (tb.x, tb.y, tb.z):
                    aim_pt = None  # the aim point was that soft block: aim along the original ray again
                    yaw, pitch = p.yaw, p.pitch
                continue
            if run.steps >= p.max_steps:
                where = f"{_short(bid)} {d:.1f} b away" if hit and d is not None else "nothing in reach"
                return Outcome.failed(ctx.call, "direct.out_of_reach", f"{p.expect} not in reach after {run.steps} steps ({where})")
            out = await self._step(ctx, mc, p, run, hp, yaw)
            if out is not None:
                return out
        return Outcome.failed(ctx.call, "direct.out_of_reach", f"{p.expect} not in reach ({run.steps} steps, {len(run.broken)} blocks)")

    async def _step(self, ctx: SkillContext, mc: Any, p: BlockParams, run: _Run, hp: dict[str, float | None], yaw: float) -> Outcome | None:
        """One walking step toward ``yaw`` (look level first so the keys walk the bearing), hazard-gated."""
        s = await mc.snap_motor()
        if s.facing is not None and abs(wrap_degrees(s.facing.yaw - yaw)) > 3.0:
            out = await self._aim(ctx, mc, yaw, s.facing.pitch, run)
            if out is not None:
                return out
            s = await mc.snap_motor()
        before = s.position
        for keys in (("forward",), ("forward", "jump")):
            if p.hazard_gate and not getattr(mc, "no_safety", False):
                blk = hazard_block(s, mc, keys, p.step_ticks, p.drop_limit)
                if blk is not None:
                    return Outcome.failed(ctx.call, blk[0], blk[1])
            async with mc.holding(KeyState(**{k: True for k in keys})):
                await mc.wait(p.step_ticks)
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
            s = await mc.snap_motor()
            stop = await hurt(ctx, mc, s, hp, "clear_path_to step", stop=not getattr(mc, "no_safety", False))
            if stop is not None:
                return stop
            run.steps += 1
            if before is None or s.position is None or math.hypot(s.position.x - before.x, s.position.z - before.z) >= 0.3:
                await mc.wait(2)  # land a jump before the next aim reads the F3
                return None
        return Outcome.failed(ctx.call, "direct.blocked", f"the step toward yaw {yaw:.0f} made no progress at {before.x:.1f} {before.y:.1f} {before.z:.1f}" if before is not None else "no progress")

    async def _done(self, ctx: SkillContext, mc: Any, hp: dict[str, float | None], what: str) -> Outcome:
        s = await mc.snap_motor()
        stop = await hurt(ctx, mc, s, hp, "block action", stop=not getattr(mc, "no_safety", False))
        if stop is not None:
            return stop
        ev = s.f3_evidence(what) or s.hud_evidence(what)
        return Outcome.succeeded(ctx.call, [ev], detail=what) if ev is not None else Outcome.unverified(ctx.call, what + "; no F3 / HUD reading after")


# -- scan -----------------------------------------------------------------------------------------------------


class ScanParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    views: int = Field(4, ge=2, le=8)
    pitch: float = Field(0.0, ge=-60.0, le=60.0)


@dataclass
class ScanView:
    yaw: float
    pitch: float
    frame: Any
    f3: str = ""


@dataclass
class ScanBuffer:
    """Views of the last scan, read (and cleared) by the planner on the next turn."""

    views: list[ScanView] = field(default_factory=list)
    method: str = ""
    ticks: int = 0

    def take(self) -> tuple[list[ScanView], str, int]:
        v, m, t = self.views, self.method, self.ticks
        self.views, self.method, self.ticks = [], "", 0
        return v, m, t


def instant_sweep_fn() -> Callable[..., Any] | None:
    """The motor-fixes instant frozen sweep, when it has landed (contract in docs/DIRECT_V2.md section 3)."""
    for mod, name in (("rsg.motor.primitives.aim", "instant_sweep"), ("rsg.motor.sweep", "instant_sweep"), ("rsg.motor", "instant_sweep")):
        try:
            fn = getattr(importlib.import_module(mod), name, None)
        except Exception:  # noqa: BLE001
            fn = None
        if callable(fn):
            return fn
    return None


class DirectScan:
    spec = SkillSpec(
        name=SCAN_SKILL,
        summary="Direct v2 scan: one frame in each of 4 or 8 directions (instant frozen sweep when the motor has it), facing restored",
        params_model=ScanParams,
        default_tick_budget=200,
        max_tick_budget=600,
        risk=RiskClass.LOW,
    )

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def safe_idle(self, ctx: SkillContext) -> None:
        await ctx.body.release_all()

    async def run(self, ctx: SkillContext) -> Outcome:
        from rsg.motor.context import MotorAbort, MotorContext

        p = ScanParams(**ctx.call.params)
        mc = MotorContext(ctx)
        buf = ctx.extras.get(SCAN_EXTRAS_KEY)
        t0 = ctx.clock.igt_ticks()
        try:
            s0 = await mc.snap_motor()
            if s0.facing is None:
                return Outcome.failed(ctx.call, "direct.primitive_error", "scan needs an F3 facing")
            y0, p0 = s0.facing.yaw, s0.facing.pitch
            yaws = [wrap_degrees(y0 + k * 360.0 / p.views) for k in range(p.views)]
            fn = instant_sweep_fn()
            views: list[ScanView] = []
            if fn is not None:
                method = "instant_sweep"
                for row in await fn(mc, yaws, p.pitch):
                    yaw, pitch, frame, f3 = row
                    views.append(ScanView(float(yaw), float(pitch), frame, _f3_line(f3)))
            else:
                # TODO(motor-fixes): temporary sweep through motor.look_to; switch to instant_sweep when it lands
                method = "look_to_sweep"
                for yaw in yaws:
                    out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(yaw), "pitch": float(p.pitch), "tol_deg": 3.0})
                    if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                        break
                    s = await mc.snap()
                    frame = getattr(ctx.body, "last_frame", None)
                    fac = s.facing
                    views.append(ScanView(fac.yaw if fac else yaw, fac.pitch if fac else p.pitch, frame, _f3_line(s.f3() if callable(getattr(s, "f3", None)) else None) or (f"{_short(s.targeted_block_id)}" if s.targeted_block_id else "")))
                await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(y0), "pitch": float(p0), "tol_deg": 1.0})
        except MotorAbort as abort:
            r = abort.result
            if r.reason in ("core.cancelled", "core.aborted", "core.preempted"):
                return Outcome.cancelled(ctx.call, r.reason, r.detail[:300])
            return Outcome.failed(ctx.call, r.reason, r.detail[:300])
        finally:
            try:
                await mc.release()
            except Exception:  # noqa: BLE001
                pass
        ticks = max(0, ctx.clock.igt_ticks() - t0)
        if isinstance(buf, ScanBuffer):
            buf.views, buf.method, buf.ticks = views, method, ticks
        what = f"scan {len(views)}/{p.views} views by {method}, {ticks} game ticks" + ("" if method == "instant_sweep" else " (temporary sweep until the motor's instant sweep lands)")
        if not views:
            return Outcome.failed(ctx.call, "direct.primitive_error", what)
        s = await mc.snap_motor()
        ev = s.f3_evidence(what) or s.hud_evidence(what)
        return Outcome.succeeded(ctx.call, [ev], detail=what) if ev is not None else Outcome.unverified(ctx.call, what)


def _f3_line(f3: Any) -> str:
    """The view's label extras: the targeted block, and F3's ``E: rendered/loaded`` (the E-ray: a bastion's piglins and
    hoglins raise the rendered count in its direction)."""
    try:
        bid = getattr(f3, "targeted_block_id", None)
        bits = [_short(bid)] if bid else []
        er, el = getattr(f3, "entities_rendered", None), getattr(f3, "entities_loaded", None)
        if er is not None and el is not None:
            bits.append(f"E {er}/{el}")
        return " ".join(bits)
    except Exception:  # noqa: BLE001
        return ""


# --- pie_scan: which block entities tick in the loaded chunks --------------------------------------------------------
PIE_TICK_PATH = ("tick", "level", "entities", "blockEntities")
PIE_MEANING = {
    "minecraft:mob_spawner": "a spawner: in the Nether a fortress blaze spawner (or a treasure bastion's magma-cube spawner)",
    "minecraft:chest": "chests: in the Nether a bastion (many chests), a fortress or a ruined portal",
    "minecraft:trapped_chest": "a trapped chest",
    "minecraft:furnace": "a furnace",
}
"""How the model should read each ticking block-entity type the chart can list."""


class PieScanParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reads: int = Field(2, ge=1, le=4)
    directions: int = Field(0, ge=0, le=12)
    """Directions for the bearing sweep (0: presence only, the default: live 2026-10-16 the sweep's step back to root
    failed 2 of 3 times and its peak followed striders over a lava sea, while scan's per-view E counts are free)."""
    settle_ticks: int = Field(24, ge=8, le=60)


PIE_RENDER_PATH = ("gameRenderer", "level", "entities")
COMPASS8 = ("S", "SW", "W", "NW", "N", "NE", "E", "SE")


def compass8(yaw: float) -> str:
    return COMPASS8[int(((wrap_degrees(yaw) + 22.5) % 360.0) // 45.0)]


class DirectPieScan:
    """``pie_scan``: the speedrun pie-ray. Shift+F3's profiler chart, in two parts.

    Presence: tick > level > entities > blockEntities lists every block-entity type ticking in the loaded chunks (about
    ~7 chunks, ~110 blocks, at render distance 8; ~11 chunks, ~175 blocks, at the practice profile's 12; live 2026-10-16 a
    chest at 125-167 blocks): ``mob_spawner`` (a fortress in the Nether, or a treasure bastion),
    ``chest`` (a bastion, a fortress or a ruined portal). Live 2026-10-15: a chest 125 blocks out was listed.

    Bearing: gameRenderer > level > entities, read facing each of ``directions`` bearings with the chart reopened first
    (1.16.1 averages the chart over the time since it opened: without the reopen a turning sweep only drifted). The
    share of the frame spent drawing ENTITIES peaks toward a crowd of mobs: live 2026-10-16, 92-110 blocks from a
    bastion, 2.7-2.9% facing it vs ~0.4% elsewhere (7x), while F3 rendered only 0-2 of its 47 loaded entities.

    The chart reopens on the page it was left on and its entries reorder with their percentages, so every step is
    read back and retried. The digit keys also select hotbar slots in 1.16.1: the slot is restored, and so are the
    facing and F3 (open, no chart)."""

    spec = SkillSpec(
        name=PIE_SKILL,
        summary="pie-ray: spawners / chests ticking in the loaded chunks, and the bearing where mob crowds (bastion, fortress) are drawn",
        params_model=PieScanParams,
        default_tick_budget=1600,
        max_tick_budget=2000,
        risk=RiskClass.LOW,
    )

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def safe_idle(self, ctx: SkillContext) -> None:
        await ctx.body.release_all()

    async def run(self, ctx: SkillContext) -> Outcome:
        from rsg.core.input_policy import PIE_DIGITS, Chord
        from rsg.core.observation import ObsChannel
        from rsg.motor.context import MotorAbort, MotorContext

        p = PieScanParams(**ctx.call.params)
        body = ctx.body
        chords = getattr(getattr(body, "capabilities", None), "chords", ()) or ()
        if Chord.SHIFT_F3 not in chords or Chord.F3 not in chords:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pie_scan: this body has no Shift+F3 / F3 chord")
        mc = MotorContext(ctx)
        notes: list[str] = []
        found: dict[str, float | None] = {}
        reached = False
        bearings: list[tuple[float, float | None, float | None]] = []  # yaw, entities % of frame, block entities % of frame
        slot0 = None
        y0 = p0 = None

        last_read: list[str] = []

        frozen_ok = {"v": hasattr(mc, "frozen_reads")}

        async def chart(ticks: int = 4) -> Any:
            await mc.wait(ticks)
            s = None
            if frozen_ok["v"]:
                # the read itself with the world frozen (the keys and the waits before it run the game): a pie_scan was
                # ~20 one-second reads with the world going, 26 s of game time each (live 2026-10-16: 14 % of all IGT)
                async with mc.frozen_reads():
                    s = await mc.snap(ObsChannel.PIE_CHART)
                if s.value(ObsChannel.PIE_CHART) is None:
                    s2 = await mc.snap(ObsChannel.PIE_CHART)  # no chart frozen: is there one with the world going?
                    if s2.value(ObsChannel.PIE_CHART) is not None:
                        frozen_ok["v"] = False  # the frozen frame hides the chart: read with the world going from here on
                        s = s2
            if s is None:
                s = await mc.snap(ObsChannel.PIE_CHART)
            try:
                rd = s.reading(ObsChannel.PIE_CHART)
                last_read[:] = [f"{rd.status.value}: {rd.detail or ''}"[:120]]
            except Exception:  # noqa: BLE001
                pass
            return s.value(ObsChannel.PIE_CHART)

        def path_of(pie: Any) -> tuple[str, ...] | None:
            return tuple(x.lower() for x in pie.path) if pie is not None else None

        async def changed(before: tuple[str, ...] | None, reads: int = 6) -> Any:
            """Read until the chart's page differs from ``before`` (a frame grab may be up to 200 ms old: reading once
            right after a key saw the old page, so a correct step was undone or an opened chart closed again)."""
            pie = None
            for _ in range(reads):
                pie = await chart()
                if path_of(pie) != before:
                    return pie
            return pie

        async def to_root(pie: Any) -> Any:
            for _ in range(6):  # the chart reopens on the page it was left on
                if pie is not None and path_of(pie) == ("root",):
                    break
                before = path_of(pie)
                await body.press_chord(PIE_DIGITS[0])
                pie = await changed(before)
            return pie

        async def descend(pie: Any, path: tuple[str, ...]) -> Any:
            for name in path:
                ok = False
                for _attempt in range(8):
                    idx = next((e.index for e in pie.entries if e.index is not None and e.name.lower() == name.lower()), None) if pie is not None else None
                    if idx is None or not 1 <= idx <= 9:
                        pie = await chart(6)  # just after a step the chart can hold one entry for a moment
                        continue
                    before = path_of(pie)
                    await body.press_chord(PIE_DIGITS[idx])
                    pie = await changed(before)
                    if pie is not None and pie.path and pie.path[-1].lower() == name.lower():
                        ok = True
                        break
                    if path_of(pie) != before:  # stepped into the wrong entry (the order changed): back out
                        wrong = path_of(pie)
                        await body.press_chord(PIE_DIGITS[0])
                        pie = await changed(wrong)
                if not ok:
                    seen = "none" if pie is None else ".".join(pie.path) + ": " + ", ".join(f"[{e.index}] {e.name}" for e in pie.entries[:8])
                    notes.append(f"could not step into '{name}' (chart: {seen}; {last_read[0] if last_read else ''})"[:300])
                    return None
            return pie

        heal = getattr(body, "set_f3_heal", None)  # the body's F3 auto-heal would reopen F3 without the chart
        try:
            if heal is not None:
                heal(False)
            s0 = await mc.snap_motor()
            slot0 = s0.selected_slot() if callable(getattr(s0, "selected_slot", None)) else None
            if s0.facing is not None:
                y0, p0 = float(s0.facing.yaw), float(s0.facing.pitch)
            await mc.ensure_running()
            # Shift+F3 toggles the debug screen (on with the chart, or off): with F3 open the first press closes it, so
            # press again when no chart shows (live 2026-10-15: judging F3 from its OCR failed 2 of 5 scans)
            await body.press_chord(Chord.SHIFT_F3)
            pie = await changed(None, reads=5)  # wait for a chart; None after ~1.5 s means the press closed F3
            if pie is None:
                await body.press_chord(Chord.SHIFT_F3)
                pie = await changed(None, reads=5)
            if pie is None:
                notes.append("the profiler chart could not be read" + (f" ({last_read[0]})" if last_read else ""))
            else:
                pie = await descend(await to_root(pie), PIE_TICK_PATH)
                if pie is not None:
                    reached = True
                    for r in range(p.reads):
                        if r:
                            pie = await chart()
                        if pie is None or not pie.path or pie.path[-1].lower() != "blockentities":
                            continue
                        for e in pie.entries:
                            if e.name.lower() != "unspecified":
                                found[e.name] = max(found.get(e.name) or 0.0, e.pct_of_parent or 0.0)
                    if p.directions and y0 is not None:
                        pie = await descend(await to_root(pie), PIE_RENDER_PATH)
                        if pie is not None:
                            for k in range(p.directions):
                                yaw = wrap_degrees(y0 + k * 360.0 / p.directions)
                                out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(yaw), "pitch": 0.0, "tol_deg": 4.0})
                                if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                                    notes.append(f"turn to {yaw:.0f} failed")
                                    continue
                                await body.press_chord(Chord.SHIFT_F3)  # off ...
                                await mc.wait(1)
                                await body.press_chord(Chord.SHIFT_F3)  # ... and on: the averages restart facing this way
                                pie = await chart(p.settle_ticks)
                                if pie is None or not pie.path or pie.path[-1].lower() != "entities":
                                    pie = await descend(await to_root(pie), PIE_RENDER_PATH) if pie is not None else None
                                    if pie is None:
                                        continue
                                    pie = await chart(p.settle_ticks)
                                row = {e.name.lower(): e.pct_of_total for e in (pie.entries if pie is not None else ())}
                                bearings.append((yaw, row.get("entities"), row.get("blockentities")))
        except MotorAbort as abort:
            r = abort.result
            if r.reason in ("core.cancelled", "core.aborted", "core.preempted"):
                return Outcome.cancelled(ctx.call, r.reason, r.detail[:300])
            notes.append(f"{r.reason}: {r.detail}"[:160])
        finally:
            try:
                for _ in range(3):  # F3 twice leaves debug on without the chart; check it is gone (live 2026-10-16: left on)
                    await body.press_chord(Chord.F3)  # debug off (chart off) ...
                    await mc.wait(2)
                    await body.press_chord(Chord.F3)  # ... and on again without the chart
                    if await changed(None, reads=2) is None:
                        break
                if slot0 is not None:
                    await body.select_slot(int(slot0))  # the digit keys also picked hotbar slots
                if bearings and y0 is not None:
                    await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(y0), "pitch": float(p0 or 0.0), "tol_deg": 2.0})
                await mc.release()
            except Exception:  # noqa: BLE001
                pass
            finally:
                if heal is not None:
                    heal(True)
        if not reached:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pie_scan: " + "; ".join(notes or ["no reading"]))

        def meaning(k: str) -> str:
            m = PIE_MEANING.get(k if ":" in k else f"minecraft:{k}")
            return f" ({m})" if m else ""

        if found:
            parts = [f"{k} {v:.0f}%{meaning(k)}" for k, v in sorted(found.items(), key=lambda kv: -(kv[1] or 0))]
            what = "pie_scan: ticking block entities in the loaded chunks (~11 chunks, ~175 blocks around you at render distance 12): " + "; ".join(parts)
        else:
            what = "pie_scan: no ticking block entity in the loaded chunks (~11 chunks, ~175 blocks around you at render distance 12): no spawner or chest nearby"
        ent = [(y, e) for y, e, _b in bearings if e is not None]
        if len(ent) >= 3:
            vals = sorted(e for _, e in ent)
            base = vals[len(vals) // 2] or 0.01
            ypk, epk = max(ent, key=lambda t: t[1])
            ratio = epk / max(base, 0.01)
            row = ", ".join(f"{compass8(y)}({y:.0f}) {e:.2f}" for y, e in ent)
            if ratio >= 2.5:
                what += f". Bearing sweep, % of each frame drawing mobs: {row}; PEAK {compass8(ypk)} yaw {ypk:.0f}, {ratio:.1f}x the median: a crowd of mobs that way (a bastion's piglins, or a fortress's blazes and wither skeletons)"
            else:
                what += f". Bearing sweep, % of each frame drawing mobs: {row}; no direction stands out (max {ratio:.1f}x the median)"
        if notes:
            what += " [" + "; ".join(notes) + "]"
        s = await mc.snap_motor()
        ev = s.f3_evidence(what) or s.hud_evidence(what)
        return Outcome.succeeded(ctx.call, [ev], detail=what[:900]) if ev is not None else Outcome.unverified(ctx.call, what[:900])


def install_direct2_skills(registry: SkillRegistry) -> list[str]:
    """Register ``direct.block`` and ``direct.scan`` (idempotent). Returns the names added."""
    added = []
    for cls in (DirectBlock, DirectScan, DirectPieScan):
        if cls.spec.name not in registry:
            registry.register(cls(registry))
            added.append(cls.spec.name)
    return added


__all__ = ["BLOCK_SKILL", "PIE_SKILL", "SCAN_EXTRAS_KEY", "SCAN_SKILL", "DirectPieScan", "BlockParams", "DirectBlock", "DirectScan", "ScanBuffer", "ScanParams", "ScanView", "best_tool", "install_direct2_skills", "instant_sweep_fn", "is_soft", "tool_kind"]
