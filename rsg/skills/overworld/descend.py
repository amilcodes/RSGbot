"""``overworld.staircase_down``: the ``ow.iron_deadline`` fallback and the cave-lava route's descent.

Never straight down (``gate.dig.never_straight_down``): the motor's 1-wide diagonal staircase,
in segments. A cave opening, exposed lava or an unbreakable block turns the heading by 90
degrees (twice at most before giving up); ore in view within reach is mined on the way (iron
only at or below its height range, fact ``ore.iron_y_range``), and at the target level a
2-wide trench is driven for ``strip_mine_blocks`` while scanning for ore. The default target
band is the phase table's fallback parameters (``ow.staircase_y40_50``: Y 40-50).

The portal's cave route (``portal.cave_lava``) passes ``cave_lava: true``: the band is then
:func:`cave_band`, the two levels just *above* the 1.16 lava-flooded cave layer (fact
``caves.lava_flood_y_range``, Y 1-10: feet at Y 11-12). The descent stops above the flood
layer, never level with it, and ``portal.find_lava(cave=True)`` looks down into it from there
(it accepts exactly that band).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.knowledge import load_phase_table
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Vec3
from rsg.motor import MotorResult
from rsg.motor.geometry import Heading, feet_block
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure

from .base import FieldRun, FieldSkill, field_spec
from .common import best_tool, break_block, collect, count_of, look_for_block
from .events import DescentDone
from .wear import STAIRCASE_STEP_COST, STRIP_BLOCK_COST, wear_steps
from .kit import staircase_receipt

FALLBACK_ID = "ow.staircase_y40_50"
COBBLESTONE = "minecraft:cobblestone"  # what the stone of the staircase and the trench drops


def ore_drops(run: FieldRun) -> dict[str, str]:
    """Overworld ore block -> the item mining it gives, from the goal graph's gather rules
    (``acquire.<item>`` facts with method ``mine`` and an ``*_ore`` source)."""
    from .kit import goal_graph

    g = goal_graph(run)
    out: dict[str, str] = {}
    for item, rules in g.acquisition.items():
        for _, rule in rules:
            if rule.method == "mine" and rule.source.endswith("_ore") and rule.dimension in (None, "overworld"):
                out.setdefault(rule.source, item)
    return out


TURN_REASONS = frozenset({"motor.opening_found", "motor.lava_exposed", "motor.lava_ahead", "motor.water_ahead", "motor.unbreakable", "motor.no_support", "motor.hazards_unreadable"})


def stop_diagnostics(data: dict[str, Any]) -> dict[str, Any]:
    """The JSON-friendly part of a motor stop's data (an aim failure's facing, error, gain, refusals)."""
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, (list, tuple)) and len(v) <= 8 and all(isinstance(x, (str, int, float, bool)) or x is None for x in v):
            out[k] = list(v)
    return out


def default_band() -> tuple[int, int]:
    """(target_y_min, target_y_max) from the phase table's staircase fallback."""
    fb = load_phase_table().fallback(FALLBACK_ID)
    return int(fb.params["target_y_min"]), int(fb.params["target_y_max"])


def cave_band(cave_lava_y_max: int) -> tuple[int, int]:
    """Feet levels for the cave-lava route: the two levels just above the lava-flooded cave layer
    (``cave_lava_y_max`` from fact ``caves.lava_flood_y_range``), so the staircase never opens a
    flooded cave at feet height; the lava is found by looking down from there."""
    return cave_lava_y_max + 1, cave_lava_y_max + 2


class StaircaseParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_y_min: int | None = Field(None, ge=1, le=255)
    target_y_max: int | None = Field(None, ge=1, le=255)
    heading: str | None = None
    mine_ores: bool = True
    strip_mine: bool = True
    cave_lava: bool = False
    """The portal's cave-lava route: the band is :func:`cave_band` (just above the flooded cave
    layer, from facts); no explicit band may be given with it."""

    @model_validator(mode="after")
    def _band(self) -> "StaircaseParams":
        if self.target_y_min is not None and self.target_y_max is not None and self.target_y_min > self.target_y_max:
            raise ValueError("target_y_min above target_y_max")
        if self.cave_lava and (self.target_y_min is not None or self.target_y_max is not None):
            raise ValueError("cave_lava takes its band from fact caves.lava_flood_y_range; give no target_y_min/target_y_max with it")
        return self


def target_band(p: StaircaseParams, cave_lava_y_max: int, default: tuple[int, int]) -> tuple[int, int]:
    """(y_min, y_max) of a staircase call: the cave band, the explicit band, or the default band
    with a one-sided override."""
    if p.cave_lava:
        return cave_band(cave_lava_y_max)
    lo, hi = default
    y_min = p.target_y_min if p.target_y_min is not None else (lo if p.target_y_max is None else min(lo, p.target_y_max))
    y_max = p.target_y_max if p.target_y_max is not None else max(hi, y_min)
    return y_min, y_max


async def mine_ores_in_view(run: FieldRun, *, max_blocks: int = 6) -> dict[str, int]:
    """Mine visible ores within reach (iron only at or below its height range). Returns gains."""
    gains: dict[str, int] = {}
    ores = ore_drops(run)
    if not ores:
        return gains
    s, feet = await run.feet()
    cells = await look_for_block(run, list(ores), near=feet, radius=run.ff.block_reach, pitches=tuple(run.ocfg.ore_scan_pitches))
    for cell in cells[:max_blocks]:
        p = await run.m.blocks.probe(cell)
        bid = p.block_id
        if bid not in ores:
            continue
        if bid == "minecraft:iron_ore" and cell.y > run.ff.iron_y_max:
            continue
        if Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5).distance(run.mc.eye(feet)) > run.ff.block_reach - run.ocfg.ore_reach_margin_blocks:
            continue
        drop = ores[bid]
        before = await count_of(run, drop) or 0
        r = await break_block(run, cell, bid)
        if not r.ok:
            if r.reason in DEADLY_OR_BLIND or r.reason == "motor.lava_exposed":
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            continue
        await collect(run, Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5), wanted=[drop], radius=3.0)
        after = await count_of(run, drop) or 0
        if after > before:
            gains[drop] = gains.get(drop, 0) + after - before
    return gains


async def _staircase_down(run: FieldRun, p: StaircaseParams) -> Outcome:
    await run.require_overworld()
    y_min, y_max = target_band(p, run.ff.cave_lava_y_max if p.cave_lava else 0, default_band())
    s, feet = await run.feet()
    start_y = feet_block(feet).y
    target = y_max
    heading = Heading.parse(p.heading if p.heading is not None else (run.ocfg.staircase_heading or (s.facing.yaw if s.facing is not None else 0.0)))
    pick = await best_tool(run, "minecraft:stone")
    if pick is None:
        raise SkillFailure("overworld.no_tool", "no pickaxe for the staircase")
    if run.receipt is not None:
        # R1: what the descent produced (steps, blocks broken, levels down, ore), not run.data's bookkeeping numbers
        run.receipt.scope("staircase.", "broken.", "gained.", "tunnel.")
    ores: dict[str, int] = {}
    turns = 0
    stopped: str | None = None
    stop: MotorResult | None = None
    turn_log: list[dict[str, Any]] = []
    here_y = start_y
    while here_y > target:
        # the only pickaxe is never dug below its wear floor without a replacement path (:mod:`.wear`)
        steps, worn = await wear_steps(run, pick, COBBLESTONE, min(16, here_y - target), step_cost=STAIRCASE_STEP_COST)
        if worn:
            raise SkillFailure("overworld.tool_worn", f"stopped at y {here_y}: {worn}", partial=bool(run.evidence), data={"feet_y": here_y, "ores": dict(ores)})
        r = await run.m.move.staircase_down(target, heading, tool=pick, max_steps=steps)
        run.keep(r)
        staircase_receipt(run, r, here_y)
        s, feet = await run.feet()
        here_y = feet_block(feet).y
        if p.mine_ores and here_y <= run.ff.iron_y_max + 2:
            for k, v in (await mine_ores_in_view(run)).items():
                ores[k] = ores.get(k, 0) + v
            _ore_receipt(run, ores)
        if r.ok:
            continue
        if r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason == "motor.target_reached_partial":
            continue
        if r.reason in TURN_REASONS and turns < 2:
            turns += 1
            heading = heading.right if turns == 1 else heading.opposite
            turn_log.append({"y": here_y, "reason": r.reason, "detail": r.detail[:160], **stop_diagnostics(r.data)})
            run.note(f"turned {heading.name.lower()} at y {here_y} ({r.reason})")
            continue
        stopped, stop = r.reason, r
        break
    reached = here_y <= y_max
    if reached and p.strip_mine and not p.cave_lava and run.ocfg.strip_mine_blocks > 0:
        left = run.ocfg.strip_mine_blocks
        while left > 0:
            n, worn = await wear_steps(run, pick, COBBLESTONE, min(6, left), step_cost=STRIP_BLOCK_COST)
            if worn:
                break  # the wear floor (:mod:`.wear`) ends the strip mine; the descent itself reached the band
            r = await run.m.move.tunnel(heading, n, tool=pick)
            run.keep(r)
            if run.receipt is not None:
                run.receipt.count("tunnel.cells", int((r.data or {}).get("cells", 0) or 0), "cells")
            left -= n
            if p.mine_ores:
                for k, v in (await mine_ores_in_view(run)).items():
                    ores[k] = ores.get(k, 0) + v
                _ore_receipt(run, ores)
            if not r.ok:
                if r.reason in DEADLY_OR_BLIND:
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                run.note(f"strip mine stopped ({r.reason})")
                break
    # the stop keeps its motor detail and data (live S1b 2026-10-07, I3: an aim failure on the snowy peak
    # could not be diagnosed because the staircase result kept only the reason)
    diag = stop_diagnostics(stop.data) if stop is not None else {}
    stop_detail = stop.detail[:200] if stop is not None else None
    run.publish(DescentDone(skill=run.name, feet_y=here_y, target_y=target, ores=ores, stopped=stopped, stop_detail=stop_detail, stop_data=diag))
    run.data.update({"start_y": start_y, "feet_y": here_y, "band": [y_min, y_max], "ores": ores, "turns": turns, "turn_log": turn_log, "stop": {"reason": stopped, "detail": stop_detail, **diag} if stop is not None else None})
    if not reached:
        why = f"{stopped}: {stop_detail}" if stop_detail else str(stopped)
        raise SkillFailure("overworld.descend_stopped", f"stopped at y {here_y} ({why}); band {y_min}-{y_max}", partial=bool(run.evidence), data={"stop_reason": stopped, **diag})
    return run.succeeded(f"down to y {here_y} (band {y_min}-{y_max}); ores {ores}")


def _ore_receipt(run: FieldRun, ores: dict[str, int]) -> None:
    """R1: the ore mined so far on the way down (inventory-counted gains)."""
    if run.receipt is not None:
        for item, n in ores.items():
            run.receipt.gained(item, n, confirmed=True)


STAIRCASE_DOWN = FieldSkill(
    field_spec("overworld.staircase_down", "Staircase (never straight down) to the target band, mining ore in view; strip-mine at depth", StaircaseParams, 2400, 9600, tags=("lava_adjacent",), risk=RiskClass.MEDIUM),
    _staircase_down,
)

__all__ = ["STAIRCASE_DOWN", "StaircaseParams", "cave_band", "default_band", "mine_ores_in_view", "ore_drops", "target_band"]
