"""``overworld.staircase_down``: the ``ow.iron_deadline`` fallback and the cave-lava route's descent.

Never straight down (``gate.dig.never_straight_down``): the motor's 1-wide diagonal staircase,
in segments. A cave opening, exposed lava or an unbreakable block turns the heading by 90
degrees (twice at most before giving up); ore in view within reach is mined on the way (iron
only at or below its height range, fact ``ore.iron_y_range``), and at the target level a
2-wide trench is driven for ``strip_mine_blocks`` while scanning for ore. The default target
band is the phase table's fallback parameters (``ow.staircase_y40_50``: Y 40-50); the portal's
cave route passes ``target_y_max: 10`` (fact ``caves.lava_flood_y_range``).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.knowledge import load_phase_table
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import Heading, feet_block
from rsg.skills.survival.base import SkillFailure

from .base import FieldRun, FieldSkill, field_spec
from .common import DEATHLY, best_tool, break_block, collect, count_of, look_for_block
from .events import DescentDone

FALLBACK_ID = "ow.staircase_y40_50"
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
TURN_REASONS = frozenset({"motor.opening_found", "motor.lava_exposed", "motor.lava_ahead", "motor.unbreakable", "motor.no_support", "motor.hazards_unreadable"})


def default_band() -> tuple[int, int]:
    """(target_y_min, target_y_max) from the phase table's staircase fallback."""
    fb = load_phase_table().fallback(FALLBACK_ID)
    return int(fb.params["target_y_min"]), int(fb.params["target_y_max"])


class StaircaseParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_y_min: int | None = Field(None, ge=1, le=255)
    target_y_max: int | None = Field(None, ge=1, le=255)
    heading: str | None = None
    mine_ores: bool = True
    strip_mine: bool = True

    @model_validator(mode="after")
    def _band(self) -> "StaircaseParams":
        if self.target_y_min is not None and self.target_y_max is not None and self.target_y_min > self.target_y_max:
            raise ValueError("target_y_min above target_y_max")
        return self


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
            if r.reason in DEATHLY or r.reason == "motor.lava_exposed":
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            continue
        await collect(run, Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5), wanted=[drop], radius=3.0)
        after = await count_of(run, drop) or 0
        if after > before:
            gains[drop] = gains.get(drop, 0) + after - before
    return gains


async def _staircase_down(run: FieldRun, p: StaircaseParams) -> Outcome:
    await run.require_overworld()
    lo, hi = default_band()
    y_min = p.target_y_min if p.target_y_min is not None else (lo if p.target_y_max is None else min(lo, p.target_y_max))
    y_max = p.target_y_max if p.target_y_max is not None else max(hi, y_min)
    s, feet = await run.feet()
    start_y = feet_block(feet).y
    target = y_max
    heading = Heading.parse(p.heading if p.heading is not None else (run.ocfg.staircase_heading or (s.facing.yaw if s.facing is not None else 0.0)))
    pick = await best_tool(run, "minecraft:stone")
    if pick is None:
        raise SkillFailure("overworld.no_tool", "no pickaxe for the staircase")
    ores: dict[str, int] = {}
    turns = 0
    stopped: str | None = None
    here_y = start_y
    while here_y > target:
        r = await run.m.move.staircase_down(target, heading, tool=pick, max_steps=min(16, here_y - target))
        run.keep(r)
        s, feet = await run.feet()
        here_y = feet_block(feet).y
        if p.mine_ores and here_y <= run.ff.iron_y_max + 2:
            for k, v in (await mine_ores_in_view(run)).items():
                ores[k] = ores.get(k, 0) + v
        if r.ok:
            continue
        if r.reason in DEATHLY:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason == "motor.target_reached_partial":
            continue
        if r.reason in TURN_REASONS and turns < 2:
            turns += 1
            heading = heading.right if turns == 1 else heading.opposite
            run.note(f"turned {heading.name.lower()} at y {here_y} ({r.reason})")
            continue
        stopped = r.reason
        break
    reached = here_y <= y_max
    if reached and p.strip_mine and run.ocfg.strip_mine_blocks > 0:
        left = run.ocfg.strip_mine_blocks
        while left > 0:
            n = min(6, left)
            r = await run.m.move.tunnel(heading, n, tool=pick)
            run.keep(r)
            left -= n
            if p.mine_ores:
                for k, v in (await mine_ores_in_view(run)).items():
                    ores[k] = ores.get(k, 0) + v
            if not r.ok:
                if r.reason in DEATHLY:
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                run.note(f"strip mine stopped ({r.reason})")
                break
    run.publish(DescentDone(skill=run.name, feet_y=here_y, target_y=target, ores=ores, stopped=stopped))
    run.data.update({"start_y": start_y, "feet_y": here_y, "band": [y_min, y_max], "ores": ores, "turns": turns})
    if not reached:
        raise SkillFailure("overworld.descend_stopped", f"stopped at y {here_y} ({stopped}); band {y_min}-{y_max}", partial=bool(run.evidence))
    return run.succeeded(f"down to y {here_y} (band {y_min}-{y_max}); ores {ores}")


STAIRCASE_DOWN = FieldSkill(
    field_spec("overworld.staircase_down", "Staircase (never straight down) to the target band, mining ore in view; strip-mine at depth", StaircaseParams, 2400, 9600, tags=("lava_adjacent",), risk=RiskClass.MEDIUM),
    _staircase_down,
)

__all__ = ["STAIRCASE_DOWN", "StaircaseParams", "default_band", "mine_ores_in_view", "ore_drops"]
