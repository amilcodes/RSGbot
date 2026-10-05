"""``nether.enderman_cell_hunt``: pearls from endermen, from inside a 2-high roofed cell.

Endermen are 2.9 blocks tall (fact ``enderman.height``) and cannot enter a space under 3 blocks
high; they cannot pick up netherrack or cobblestone. The cell is the two-column plan of
:func:`~rsg.skills.nether.geometry.two_cell_plan` with a 1x2 doorway (``cell_blocks``), and the
player fights from the back column, beyond a melee mob's reach of the doorway (fact
``melee.mob_reach_blocks``, conservative until validated).

This skill is the gate exception of ``gate.enderman.never_look_at_head``
(``gates.in_two_high_roofed_cell``): only from inside the verified cell (published as a
``survival.shelter_built`` event with a 2-block interior height, the ``survival.enclosure``
signal) does it hold the crosshair on an enderman's head, for the provoke time (fact
``enderman.provoke_look``) and no longer. Swings go to the legs (``enderman_leg_fraction`` of the
body height), with the full axe cooldown. Pearls are collected through the doorway only while
no angry enderman is in view; the count that decides success is an inventory read.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import LookMode
from rsg.core.observation import Detection
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3
from rsg.motor.geometry import Heading
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.common import collect_items, read_inventory
from rsg.skills.survival.events import ShelterBuilt, ShelterOpened

from .base import DETECTIONS, F3, HUD, IN_NETHER, NetherRun, NetherSkill, make_spec
from .cells import PlanBuilder
from .combat import FightState, best_weapon, swing_at
from .events import FightProgress
from .geometry import StructurePlan, two_cell_plan
from .reading import ENDERMAN, TAG_AGGRO, WARPED_BIOME_ID

NAME = "nether.enderman_cell_hunt"
PEARL = "minecraft:ender_pearl"


class HuntParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_pearls: int | None = Field(None, ge=1, le=64)
    max_kills: int | None = Field(None, ge=1, le=200)
    require_forest: bool = True


class Hunt:
    """One hunting session from one cell."""

    def __init__(self, run: NetherRun, plan: StructurePlan) -> None:
        self.run = run
        self.plan = plan
        self.front = plan.frame.origin
        self.back = plan.stands[1]
        self.forward = plan.frame.forward
        self.st = FightState()
        self.kills = 0
        self.provoked = 0
        self.recent_hit: dict[int, int] = {}

    def fight_point(self) -> Vec3:
        """The back column, toward its back wall: out of a melee mob's reach of the doorway."""
        f = self.forward
        return Vec3(self.back.x + 0.5 - f.dx * 0.2, float(self.back.y), self.back.z + 0.5 - f.dz * 0.2)

    async def to_post(self) -> None:
        r = await self.run.m.move.walk_to(self.fight_point(), 0.1, sneak=True, allow_jump=False)
        self.run.keep(r)

    def head_pitch(self, f: Facing, d: Detection) -> float | None:
        """Pitch that puts the crosshair on the head: the detection centre is mid-body."""
        if d.pitch_offset_deg is None or d.distance_est is None or d.distance_est <= 0:
            return None
        rise = self.run.nf.enderman_height / 2.0 - 0.25
        return f.pitch + d.pitch_offset_deg - math.degrees(math.atan2(rise, d.distance_est))

    async def provoke(self, d: Detection) -> bool:
        """Hold the crosshair on a calm enderman's head for the provoke time (gate exception), then look down."""
        run = self.run
        s = await run.snap(F3, DETECTIONS)
        f = s.facing
        if f is None or d.yaw_offset_deg is None:
            return False
        pitch = self.head_pitch(f, d)
        if pitch is None:
            return False
        await run.mc.ensure_running()
        await run.ctx.body.look(d.yaw_offset_deg, pitch - f.pitch, LookMode.REL)
        await run.mc.wait(run.nf.provoke_ticks + run.ncfg.enderman_provoke_margin_ticks)
        s = await run.snap(F3, DETECTIONS)
        if s.facing is not None:
            await run.ctx.body.look(0.0, max(0.0, 35.0 - s.facing.pitch), LookMode.REL)
        self.provoked += 1
        return any(TAG_AGGRO in e.tags for e in s.detections_of(ENDERMAN))

    def _count_kills(self, dets: list[Detection]) -> None:
        now = self.run.now_tick()
        visible = {d.track_id for d in dets if d.track_id is not None}
        for tid, t in list(self.recent_hit.items()):
            if tid not in visible and now - t <= 40:
                self.kills += 1
                del self.recent_hit[tid]
            elif now - t > 80:
                del self.recent_hit[tid]

    async def collect(self) -> int:
        """Walk out through the doorway, pick up pearls in view, walk back to the post."""
        run = self.run
        out = self.plan.frame.at(2, 0)
        try:
            await collect_items(run, out.feet_center(), radius=6.0, rounds=4, wanted=frozenset({PEARL}))
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"collect: {f.reason}")
        r = await run.m.move.walk_to(self.plan.frame.at(1, 0).feet_center(), 0.3, sneak=True)
        run.keep(r)
        await self.to_post()
        counts = await read_inventory(run)
        return counts.get((PEARL, None), 0)


async def _hunt(run: NetherRun, p: HuntParams) -> Outcome:
    s = await run.require_nether()
    f3 = s.f3
    if p.require_forest and (f3 is None or f3.biome is None or WARPED_BIOME_ID not in f3.biome):
        raise SkillFailure("nether.not_in_warped_forest", f"biome {f3.biome if f3 else None}")
    target = p.target_pearls or run.ncfg.enderman_target_pearls
    max_kills = p.max_kills or run.ncfg.enderman_max_kills
    counts = await read_inventory(run)
    pearls = counts.get((PEARL, None), 0)
    if pearls >= target:
        return run.succeeded(f"already holding {pearls} pearls")
    s, pos = await run.position()
    yaw = s.facing.yaw if s.facing is not None else 0.0
    plan = two_cell_plan(pos.block(), Heading.from_yaw(yaw), "back", "doorway")
    res = await PlanBuilder(run, plan, materials=run.ncfg.cell_blocks).build()
    if not res.verified:
        raise SkillFailure("nether.cell_incomplete", f"leaks {res.leaks[:3]}, unverified {res.unverified[:3]}", partial=bool(run.evidence))
    lo, hi = plan.interior_bounds()
    hunt = Hunt(run, plan)
    run.publish(
        ShelterBuilt(
            skill=run.name,
            dimension=Dimension.NETHER.value,
            center=(hunt.back.x, hunt.back.y, hunt.back.z),
            interior_min=(lo.x, lo.y, lo.z),
            interior_max=(hi.x, hi.y, hi.z),
            interior_width_blocks=1,
            interior_height_blocks=2,
            wall_thickness_blocks=1,
            roofed=True,
            walled_in=False,
            placed=res.placed,
            broken=res.broken,
            verified_tick=run.now_tick(),
        )
    )
    s = await run.snap(F3)
    run.add_evidence([s.f3_evidence(f"hunting cell built ({res.placed} blocks), doorway {plan.frame.at(1, 0)}")])
    hunt.st.weapon = await best_weapon(run)
    await hunt.to_post()
    reach = run.mc.facts.entity_reach + run.nf.enderman_width / 2.0 - run.ncfg.reach_margin_blocks
    leg_bias = None
    budget_end = run.now_tick() + run.ctx.call.tick_budget - 400
    idle = 0
    while run.now_tick() < budget_end and hunt.kills < max_kills:
        s = await run.snap(F3, HUD, DETECTIONS)
        run.raise_if_dead(s)
        dets = s.detections_of(ENDERMAN)
        hunt._count_kills(dets)
        if s.health is not None and s.health < run.risk.retreat_health_hp:
            r = await run.m.items.eat(until_hunger=run.risk.pre_fight_min_hunger, before_fight=True)
            run.keep(r)
        angry = [d for d in dets if TAG_AGGRO in d.tags]
        near = [d for d in angry if d.distance_est is not None and d.distance_est <= reach]
        if near:
            t = min(near, key=lambda d: d.distance_est or 9.0)
            if leg_bias is None and t.distance_est:
                # aim below the body centre, at the legs: never the head
                drop = run.nf.enderman_height * (0.5 - run.ncfg.enderman_leg_fraction)
                leg_bias = math.degrees(math.atan2(drop, max(t.distance_est, 0.5)))
            if await swing_at(run, hunt.st, t, pitch_bias_deg=leg_bias or 0.0, allow_enderman=True):
                if t.track_id is not None:
                    hunt.recent_hit[t.track_id] = run.now_tick()
            await run.mc.wait(2)
            continue
        if angry:
            await run.mc.wait(5)  # an angry one is coming (or teleporting): wait at the post
            continue
        calm = [d for d in dets if d.distance_est is None or d.distance_est <= run.nf.provoke_range]
        if calm:
            await hunt.provoke(min(calm, key=lambda d: d.distance_est or 99.0))
            idle = 0
            continue
        # nobody in view: collect what dropped, then look round through the doorway
        if hunt.kills and idle == 0:
            pearls = await hunt.collect()
            run.publish(FightProgress(skill=run.name, mob="enderman", kills_observed=hunt.kills, swings=hunt.st.swings, hides=0, drops_held=pearls))
            if pearls >= target:
                break
        idle += 1
        f = s.facing
        if f is not None:
            r = await run.m.aim.look_to(Facing(hunt.forward.yaw + ((idle % 3) - 1) * 25.0, 0.0), tol_deg=4.0, stepping=False)
            run.keep(r)
        await run.mc.wait(run.ncfg.enderman_watch_ticks // 4)
    pearls = await hunt.collect()
    run.publish(ShelterOpened(skill=run.name, dimension=Dimension.NETHER.value, center=(hunt.back.x, hunt.back.y, hunt.back.z), opening=((plan.frame.at(1, 0).x, plan.frame.at(1, 0).y, plan.frame.at(1, 0).z),)))
    run.data.update({"pearls": pearls, "kills_observed": hunt.kills, "provoked": hunt.provoked, "swings": hunt.st.swings})
    if pearls >= target:
        return run.succeeded(f"{pearls} pearls ({hunt.kills} kills observed)")
    if hunt.kills == 0 and hunt.provoked == 0:
        raise SkillFailure("nether.no_endermen", "no enderman came into view", partial=bool(run.evidence))
    raise SkillFailure("core.partial_progress", f"{pearls}/{target} pearls after {hunt.kills} observed kills", partial=True)


ENDERMAN_CELL_HUNT = NetherSkill(
    make_spec(
        NAME,
        "Warped-forest pearls: 2-high roofed cell, provoke from inside (gate exception), swing at the legs",
        HuntParams,
        12_000,
        36_000,
        tags=("look_at_enderman", "melee", "combat"),
        risk=RiskClass.MEDIUM,
        phases=("pearls",),
        preconditions=(IN_NETHER,),
        milestones=("pearls.pearls_12", "pearls.pearls_14", "pearls.pearls_16"),
    ),
    _hunt,
)

__all__ = ["ENDERMAN_CELL_HUNT", "Hunt", "HuntParams"]
