"""``overworld.enderman_cell_hunt``: the Overworld pearl fallback (night, a 2-high roofed cell).

The cell is the survival module's verified box shelter (3x3 interior, 2 blocks high, roofed;
``survival.shelter_built`` feeds the ``survival.enclosure`` signal) with one 1-wide, 2-high
doorway: an enderman (fact ``enderman.height`` 2.9) cannot pass a 2-high opening, so it stands in
the doorway's mouth where its legs can be hit. The skill is the ``gate.enderman.never_look_at_head``
exception (``look_at_enderman``; ``gates.in_two_high_roofed_cell``): it looks at a head only from
inside the cell, long enough to provoke (fact ``enderman.provoke_look``), and swings an axe at leg
height through the doorway at full cooldown. Other hostiles that come to the doorway end the
hunt: the doorway is closed again (``survival.hostile_near``). Pearls (fact
``enderman.pearl_drop_chance``) are picked up at the doorway when the hunt ends.

A kill is counted only on positive evidence: the enderman's death subtitle, or a pearl item
seen at the doorway. An enderman that merely left the view (they teleport when hit, or step
out of the narrow look) is counted as lost, and an unreadable look as nothing at all. The hunt
is bounded by its swing budget and wait time, not by the kill count alone; the result is the
pearl count read from the inventory. The doorway is closed again on the way out only while the
body may still be driven (not after cancellation or a lost lease).
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.observation import Detection, ObsChannel
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor import run_primitive
from rsg.motor.context import F3
from rsg.motor.primitives import aim as maim
from rsg.motor.geometry import estimate_position
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.events import ShelterOpened
from rsg.skills.survival.shelter import build_box_shelter

from .base import FieldRun, FieldSkill, field_spec
from .common import collect, count_of, sweep, sweep_checked, weapon

ENDERMAN = "entity.minecraft.enderman"
PEARL = "minecraft:ender_pearl"
HOSTILES = ("entity.minecraft.zombie", "entity.minecraft.skeleton", "entity.minecraft.creeper", "entity.minecraft.spider", "entity.minecraft.witch")
DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
ENDERMAN_DEATH_SUBTITLE = "subtitles.entity.enderman.death"
PEARL_ITEM_CLASS = "item.minecraft.ender_pearl"


def is_night(day_time: int | None, start: int, end: int) -> bool | None:
    """Night for the hunt: between the first outdoor spawns and the end of monster spawning."""
    if day_time is None:
        return None
    t = day_time % 24000
    return start <= t <= end


def doorway_cells(center: BlockPos, side: tuple[int, int], half_width: int = 1) -> tuple[BlockPos, BlockPos]:
    """The 1-wide, 2-high doorway in the box wall on ``side`` of the interior centre."""
    dx, dz = side
    d = half_width + 1
    base = BlockPos(center.x + dx * d, center.y, center.z + dz * d)
    return base, base.offset(0, 1, 0)


class EndermanHuntParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pearls: int | None = Field(None, ge=1, le=32)
    """Stop after this many pearls are picked up (default: until the kill budget or dawn)."""
    max_kills: int | None = Field(None, ge=1, le=64)


async def _provoke(run: FieldRun, det: Detection, pos: Vec3) -> None:
    """Hold the crosshair on the enderman's head long enough to provoke it (inside the cell only)."""
    s, feet = await run.feet()
    eye = run.mc.eye(feet)
    head = Vec3(pos.x, pos.y + run.ff.enderman_height / 2.0 - 0.25, pos.z)
    dx, dy, dz = head.x - eye.x, head.y - eye.y, head.z - eye.z
    yaw = math.degrees(math.atan2(-dx, dz))
    pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
    r = await run_primitive(maim.look_to(run.mc, Facing(yaw, pitch), 0.5, stepping=None, enderman_check=False))
    run.keep(r)
    look = run.ff.value("enderman.provoke_look")
    secs = float(look["seconds"]) if isinstance(look, dict) else float(look)
    await run.mc.wait(int(math.ceil(secs * TICKS_PER_SECOND)) + 2)


async def _swing_legs(run: FieldRun, axe: str, det: Detection) -> bool:
    """Aim at the enderman's legs and swing once at full cooldown. True when a swing was made."""
    s, feet = await run.feet()
    pos = estimate_position(run.mc, s, det)
    if pos is None:
        return False
    eye = run.mc.eye(feet)
    legs = Vec3(pos.x, pos.y - run.ff.enderman_height / 4.0, pos.z)
    if eye.distance(legs) > run.ff.entity_reach + 0.5:
        return False
    run.require(await run.m.items.select(axe))
    dx, dy, dz = legs.x - eye.x, legs.y - eye.y, legs.z - eye.z
    yaw = math.degrees(math.atan2(-dx, dz))
    pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
    r = await run_primitive(maim.look_to(run.mc, Facing(yaw, pitch), 1.0, stepping=None, enderman_check=False))
    run.keep(r)
    await run.mc.wait(run.ff.axe_cooldown_ticks)
    await run.mc.ensure_running()
    await run.mc.body.attack(1)
    return True


async def kill_evidence(run: FieldRun, out_yaw: float) -> str | None:
    """Positive evidence that the enderman just fought died: its death subtitle, or a pearl
    item at the doorway. None when neither shows (it may have teleported)."""
    s = await run.snap(F3, SUBTITLES)
    if s.subtitle(ENDERMAN_DEATH_SUBTITLE) is not None:
        return "death subtitle"
    res = await sweep_checked(run, pitches=(35.0, 60.0), step_deg=30.0, prefixes=(PEARL_ITEM_CLASS,), center_yaw=out_yaw, span_deg=90.0)
    near = [x for x in res.seen if (x.det.distance_est or 99.0) <= run.ff.entity_reach + 2.0]
    if near:
        return "pearl at the doorway"
    return None


async def _hunt(run: FieldRun, p: EndermanHuntParams) -> Outcome:
    await run.require_overworld()
    night = is_night(run.day_time(), run.ff.night_start_tick, run.ff.night_end_tick)
    if night is None:
        raise SkillFailure("overworld.perception_unknown", "day time unknown")
    if not night:
        raise SkillFailure("overworld.not_night", f"day time {run.day_time()}: Overworld endermen spawn at night")
    axe = await weapon(run)
    if axe is None:
        raise SkillFailure("overworld.no_tool", "no axe (no sword: gate.weapon.no_sword)")
    shelter = await build_box_shelter(run)
    if not shelter.sealed:
        raise SkillFailure("overworld.cell_unverified", "the 2-high roofed cell could not be verified", partial=bool(run.evidence))
    interior_h = shelter.plan.height
    if interior_h >= run.ff.enderman_height:
        raise SkillFailure("overworld.cell_unverified", f"interior {interior_h} high lets endermen in")
    center = shelter.plan.center
    b = Builder(run)
    side = (1, 0)
    door = doorway_cells(center, side, shelter.plan.half)
    for c in door:
        await b.clear(c)
    run.publish(ShelterOpened(skill=run.name, dimension=Dimension.OVERWORLD.value, center=(center.x, center.y, center.z), opening=tuple((c.x, c.y, c.z) for c in door)))
    stand = BlockPos(center.x + side[0] * shelter.plan.half, center.y, center.z + side[1] * shelter.plan.half)
    r = await run.m.move.walk_to(Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5), 0.3, sneak=True)
    run.keep(r)
    pearls0 = await count_of(run, PEARL) or 0
    kills = lost = swings = 0
    budget = p.max_kills or run.ocfg.enderman_kill_budget
    swing_cap = budget * run.ocfg.enderman_swing_budget
    waited = 0
    out_yaw = math.degrees(math.atan2(-side[0], side[1]))
    try:
        while kills < budget and swings < swing_cap and waited < run.ocfg.enderman_wait_ticks * 10:
            if not is_night(run.day_time(), run.ff.night_start_tick, run.ff.night_end_tick):
                run.note("dawn: the hunt ends")
                break
            seen = await sweep(run, pitches=(0.0, 15.0), step_deg=30.0, prefixes=(ENDERMAN,) + HOSTILES, center_yaw=out_yaw, span_deg=120.0)
            hostile = [x for x in seen if not x.det.cls.startswith(ENDERMAN) and (x.det.distance_est or 99) < 6.0]
            if hostile:
                raise SkillFailure("survival.hostile_near", f"{hostile[0].det.cls} at the doorway", partial=bool(run.evidence))
            ender = sorted((x for x in seen if x.det.cls.startswith(ENDERMAN) and x.pos is not None), key=lambda x: x.det.distance_est or 99)
            if not ender:
                await run.mc.wait(40)
                waited += 40
                continue
            target = ender[0]
            assert target.pos is not None
            if "aggro" not in target.det.tags:
                await _provoke(run, target.det, target.pos)
            fought = False
            for _ in range(run.ocfg.enderman_swing_budget):
                look = await sweep_checked(run, pitches=(15.0, 35.0), step_deg=20.0, prefixes=(ENDERMAN,), center_yaw=out_yaw, span_deg=60.0)
                if look.blind:
                    await run.mc.wait(10)  # unreadable: nothing is concluded
                    waited += 10
                    continue
                again = look.seen
                if not again:
                    if fought:
                        why = await kill_evidence(run, out_yaw)
                        if why is not None:
                            kills += 1
                            run.note(f"enderman killed ({why})")
                        else:
                            lost += 1
                    break
                if await _swing_legs(run, axe, again[0].det):
                    fought = True
                    swings += 1
                else:
                    await run.mc.wait(10)
                s = await run.snap(F3)
                if s.dead:
                    raise SkillFailure("core.death", "died in the cell")
            pearls = (await count_of(run, PEARL) or 0) - pearls0
            if p.pearls is not None and pearls >= p.pearls:
                break
    finally:
        # close the doorway again (the cell stays a shelter), only while the body is still ours
        for c in reversed(door):
            if not run.can_act():
                break
            try:
                await b.place(c, stands=())
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
    await collect(run, Vec3(door[0].x + 0.5 + side[0], float(door[0].y), door[0].z + 0.5 + side[1]), wanted=[PEARL], radius=4.0)
    pearls = (await count_of(run, PEARL) or 0) - pearls0
    run.data.update({"kills": kills, "lost": lost, "swings": swings, "pearls": pearls})
    if pearls <= 0:
        raise SkillFailure("overworld.no_enderman", f"{kills} kills seen, {lost} lost from view, no pearl picked up", partial=bool(run.evidence))
    s = await run.snap()
    run.add_evidence([s.hud_evidence(f"pearls +{pearls}")])
    return run.succeeded(f"{pearls} pearls ({kills} kills seen, {lost} lost from view, {swings} swings)")


ENDERMAN_CELL_HUNT = FieldSkill(
    field_spec("overworld.enderman_cell_hunt", "Night pearl fallback: 2-high roofed cell, provoke from inside, axe at leg height through the doorway", EndermanHuntParams, 4800, 24000, tags=("look_at_enderman", "melee", "combat"), risk=RiskClass.HIGH),
    _hunt,
)

__all__ = ["ENDERMAN_CELL_HUNT", "EndermanHuntParams", "doorway_cells", "is_night"]
