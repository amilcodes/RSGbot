"""``nether.enderman_cell_hunt``: pearls from endermen, from inside a 2-high roofed cell.

Endermen are 2.9 blocks tall (fact ``enderman.height``) and cannot enter a space under 3 blocks
high; they cannot pick up cobblestone or netherrack. The cell is the two-column plan of
:func:`~rsg.skills.nether.geometry.two_cell_plan` with a 1x2 doorway and its diagonal corners
filled (``cell_blocks``, ghast-proof cobblestone first). The player fights from the back column,
pressed against the back wall: an enderman can come no nearer than the doorway mouth (the front
column's roof stops it), which keeps it beyond a melee mob's reach (fact
``melee.mob_reach_blocks``, conservative until validated); with the corners filled no mob can
stand diagonally next to the player and hit across a block corner (MC-2310).

This skill is the gate exception of ``gate.enderman.never_look_at_head``
(``gates.in_two_high_roofed_cell``): only from inside the verified cell (published as a
``survival.shelter_built`` event with a 2-block interior height, the ``survival.enclosure``
signal) does it hold the crosshair on an enderman's head, for the provoke time (fact
``enderman.provoke_look``) and no longer. Swings go to the legs (``enderman_leg_fraction`` of the
body height) with the full axe cooldown (fact). An angry enderman that cannot come to the
doorway (it stands behind a wall) is waited out for ``enderman_stuck_ticks`` and then ignored.

Pearls drop where the enderman died, which is the doorway mouth: they are picked up from the
front column (item pick-up reaches one block beyond the hitbox) only while no angry enderman is
in view, and walked out for only when no enderman is in view at all. A kill is counted only on
positive evidence (the death subtitle, or the target gone right after a swing that its health
needed); the count that decides success is an inventory read.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import LookMode
from rsg.core.observation import Detection
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3
from rsg.motor import run_primitive
from rsg.motor.geometry import Heading
from rsg.motor.primitives import aim as maim
from rsg.motor.reflexes.skills import estimate_position
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.common import collect_items, read_inventory
from rsg.skills.survival.events import ShelterBuilt, ShelterOpened

from .base import DETECTIONS, F3, HUD, IN_NETHER, REFUSED_LOOK, SUBTITLES, NetherRun, NetherSkill, make_spec
from .cells import BuildResult, GuardedBuilder, PlanBuilder, build_plan_retrying
from .combat import PROTECTED_CONE_DEG, FightState, best_weapon, cooldown_left, lower_shield, other_on_line, protected_near_line
from .events import FightProgress
from .geometry import StructurePlan, two_cell_plan
from .reading import ENDERMAN, GHAST, GHAST_FIREBALL, TAG_AGGRO, WARPED_BIOME_ID

NAME = "nether.enderman_cell_hunt"
PEARL = "minecraft:ender_pearl"
PEARL_ITEM_DET = "item.minecraft.ender_pearl"
DEATH_SUBTITLE = "subtitles.entity.enderman.death"
FATAL = frozenset({"core.death", "motor.f3_unreadable"})


class HuntParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_pearls: int | None = Field(None, ge=1, le=64)
    max_kills: int | None = Field(None, ge=1, le=200)
    require_forest: bool = True


@dataclass
class _Target:
    """Bookkeeping for one tracked enderman (track id from perception)."""

    first_seen: int
    hits: int = 0
    last_hit: int | None = None
    provoked_at: int | None = None
    angry_since: int | None = None
    ignored: bool = False


@dataclass
class Hunt:
    """One hunting session from one verified cell."""

    run: NetherRun
    plan: StructurePlan
    st: FightState = field(default_factory=FightState)
    kills: int = 0
    provoked: int = 0
    collections: int = 0
    targets: dict[int, _Target] = field(default_factory=dict)
    pearls: int = 0
    door_closed: bool = False
    door_closes: int = 0
    checks: int = 0

    @property
    def front(self):  # noqa: ANN201 - BlockPos
        return self.plan.frame.origin

    @property
    def back(self):  # noqa: ANN201 - BlockPos
        return self.plan.stands[1]

    @property
    def forward(self) -> Heading:
        return self.plan.frame.forward

    def post(self) -> Vec3:
        """The back column, against its back wall: the farthest point from the doorway mouth."""
        f = self.forward
        half = self.run.mc.facts.player_width / 2.0
        off = 0.5 - half - 0.01
        return Vec3(self.back.x + 0.5 - f.dx * off, float(self.back.y), self.back.z + 0.5 - f.dz * off)

    def front_point(self) -> Vec3:
        """The front column, toward the doorway: pearls in the doorway mouth are within pick-up range."""
        f = self.forward
        return Vec3(self.front.x + 0.5 + f.dx * 0.15, float(self.front.y), self.front.z + 0.5 + f.dz * 0.15)

    async def move(self, point: Vec3, tol: float) -> bool:
        """Walk inside the verified cell (walls all round: no edge, so no sneak needed)."""
        r = await self.run.m.move.walk_to(point, tol, sneak=False, allow_jump=False)
        self.run.keep(r)
        if not r.ok and r.reason in FATAL:
            raise SkillFailure.from_motor(r, partial=bool(self.run.evidence))
        return r.ok

    async def to_post(self) -> None:
        await self.move(self.post(), 0.08)

    async def look(self, facing: Facing) -> None:
        """Turn inside the cell (the gate exception: no enderman look guard here)."""
        r = await run_primitive(maim.look_to(self.run.mc, facing, 2.0, stepping=False, enderman_check=False))
        self.run.keep(r)

    async def look_out(self, k: int = 0) -> None:
        """Face out through the doorway, sweeping a little to either side."""
        await self.look(Facing(self.forward.yaw + ((k % 3) - 1) * 20.0, 5.0))

    # -- provoking -------------------------------------------------------------------------------
    async def provoke(self, d: Detection) -> bool:
        """Hold the crosshair on a calm enderman's head until it turns hostile (at most a little over
        the provoke time, fact), correcting the aim every tick; then look back out low. The head
        is placed from the detection's box (or, without one, from its distance)."""
        run = self.run
        if d.track_id is not None:
            t = self.targets.setdefault(d.track_id, _Target(run.now_tick()))
            t.provoked_at = run.now_tick()
        self.provoked += 1
        limit = 3 * (run.nf.provoke_ticks + run.ncfg.enderman_provoke_margin_ticks) + 10
        cur: Detection | None = d
        angry = False
        await run.mc.ensure_running()
        for _ in range(limit):
            s = await run.snap(F3, DETECTIONS)
            run.raise_if_dead(s)
            cur = maim.match_detection(s, cur) if cur is not None else None
            if cur is None:
                break
            if TAG_AGGRO in cur.tags:
                angry = True
                break
            off = head_offsets(cur, maim.degrees_per_pixel(run.mc, s), run.nf.enderman_height)
            if off is None:
                break
            yo, po = off
            if math.hypot(yo, po) > 0.3:
                await run.ctx.body.look(yo, po, LookMode.REL)
            await run.mc.wait(1)
        await self.look(Facing(self.forward.yaw, 35.0))
        return angry

    # -- swinging ---------------------------------------------------------------------------------
    def reach(self) -> float:
        run = self.run
        return run.mc.facts.entity_reach + run.nf.enderman_width / 2.0 - run.ncfg.reach_margin_blocks

    async def swing_legs(self, d: Detection) -> bool:
        """Aim at the enderman's legs and attack once at full cooldown. True when a swing was made."""
        run = self.run
        if cooldown_left(run, self.st) > 0:
            return False
        s = await run.snap(F3, DETECTIONS)
        pos = estimate_position(run.mc, s, d)
        if pos is None or s.position is None:
            return False
        eye = run.mc.eye(s.position)
        legs_y = pos.y - run.nf.enderman_height * (0.5 - run.ncfg.enderman_leg_fraction)
        legs = Vec3(pos.x, legs_y, pos.z)
        if eye.distance(legs) > run.mc.facts.entity_reach + run.nf.enderman_width / 2.0:
            return False
        if self.st.weapon is not None:
            run.keep(await run.m.items.select(self.st.weapon, any_variant=True))
        dx, dy, dz = legs.x - eye.x, legs.y - eye.y, legs.z - eye.z
        await self.look(Facing(math.degrees(math.atan2(-dx, dz)), -math.degrees(math.atan2(dy, math.hypot(dx, dz)))))
        s2 = await run.snap(F3, DETECTIONS)
        if not s2.detections_of(ENDERMAN):
            return False
        # the attack goes to the first entity on the crosshair line: never a (zombified) piglin,
        # and nothing but the enderman (zombified piglins wander into warped forests)
        dist = eye.distance(legs)
        blocker = protected_near_line(s2.detections, 0.0, 0.0, dist, PROTECTED_CONE_DEG) or other_on_line(s2.detections, ENDERMAN, dist, PROTECTED_CONE_DEG)
        if blocker is not None:
            self.st.blocked.append(blocker.cls)
            return False
        run.add_evidence([s2.detection_evidence("enderman legs centred for a swing")])
        await run.mc.ensure_running()
        await run.ctx.body.attack(1)
        self.st.last_swing_tick = run.now_tick()
        self.st.swings += 1
        if d.track_id is not None:
            t = self.targets.setdefault(d.track_id, _Target(run.now_tick()))
            t.hits += 1
            t.last_hit = run.now_tick()
        return True

    def count_kills(self, dets: list[Detection], heard_death: bool) -> int:
        """Credit a kill for a hit target gone from view right after its last swing (or the death
        subtitle while one was being fought). Returns the kills credited now."""
        now = self.run.now_tick()
        visible = {d.track_id for d in dets if d.track_id is not None}
        need = self.run.nf.swings_to_kill(self.run.nf.enderman_health, self.st.weapon)
        credited = 0
        for tid, t in list(self.targets.items()):
            if tid in visible or t.last_hit is None:
                continue
            recent = now - t.last_hit <= 40
            if recent and (heard_death or t.hits >= need):
                credited += 1
                del self.targets[tid]
            elif not recent:
                del self.targets[tid]
        self.kills += credited
        return credited

    # -- collecting -------------------------------------------------------------------------------
    async def pick_up_at_door(self) -> None:
        """Step to the front column for a moment (pearls in the doorway mouth are picked up)."""
        run = self.run
        await self.move(self.front_point(), 0.1)
        await run.mc.wait(6)
        await self.to_post()

    async def walk_out_for_pearls(self) -> None:
        """No enderman in view at all: collect pearls lying beyond the doorway, then come back."""
        run = self.run
        out = self.plan.frame.at(2, 0)
        try:
            await collect_items(run, out.feet_center(), radius=5.0, rounds=3, wanted=frozenset({PEARL}))
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            run.note(f"collect: {f.reason}")
        for wp in (self.plan.frame.at(1, 0).feet_center(), self.front.feet_center()):
            await self.move(wp, 0.3)
        await self.to_post()

    async def scan_front(self) -> list[Detection]:
        """From the front column (the wide view through the doorway), look across the doorway for
        calm endermen within the provoke range. Only called with no angry enderman about."""
        run = self.run
        await self.move(self.front_point(), 0.1)
        found: dict[object, Detection] = {}
        for dyaw in (0.0, -25.0, 25.0, -50.0, 50.0):
            for pitch in (0.0, 20.0):
                await self.look(Facing(self.forward.yaw + dyaw, pitch))
                s = await run.snap(F3, DETECTIONS)
                for d in s.detections_of(ENDERMAN):
                    if TAG_AGGRO in d.tags:
                        return [d]  # one is already angry: back to the post (the caller re-reads)
                    if d.distance_est is not None and d.distance_est > run.nf.provoke_range:
                        continue
                    t = self.targets.get(d.track_id) if d.track_id is not None else None
                    if t is not None and t.ignored:
                        continue
                    found[d.track_id if d.track_id is not None else (round(d.world_yaw or 0.0), d.distance_est)] = d
                if found:
                    return sorted(found.values(), key=lambda d: d.distance_est or 99.0)
        return []

    async def check_cell(self) -> bool | None:
        """Look at every wall and roof cell again and fill any found open (a ghast fireball breaks
        blocks). True when the cell verifies afterwards, False when a breach could not be
        repaired, None when an enderman kept crossing the line of the look (try again soon)."""
        pb = PlanBuilder(self.run, self.plan, materials=self.run.ncfg.cell_blocks)
        try:
            res = await pb.verify()
            if res.leaks:
                res = await pb.repair(res)
        except SkillFailure as f:
            if f.reason != REFUSED_LOOK:
                raise
            return None
        self.checks += 1
        return not res.leaks

    # -- ghasts ----------------------------------------------------------------------------------
    def door(self) -> list:  # noqa: ANN201 - list[BlockPos]
        d = self.plan.frame.at(1, 0)
        return [d, d.offset(0, 1, 0)]

    async def close_door(self) -> bool:
        """A ghast looks in: fill the doorway (lower cell first) from inside. True when closed."""
        run = self.run
        b = GuardedBuilder(run, materials=run.ncfg.cell_blocks)
        ok = True
        for c in self.door():
            try:
                await b.place(c, stands=[self.back, self.front])
            except SkillFailure as f:
                if f.reason in FATAL:
                    raise
                run.note(f"close door {c}: {f.reason}")
                ok = False
        self.door_closed = ok
        if ok:
            self.door_closes += 1
        await self.to_post()
        return ok

    async def open_door(self) -> None:
        """Break the doorway blocks again (upper first)."""
        run = self.run
        b = GuardedBuilder(run, materials=run.ncfg.cell_blocks)
        for c in reversed(self.door()):
            try:
                if await b.probe(c, refresh=True) is True:
                    await b.clear(c)
            except SkillFailure as f:
                if f.reason in FATAL:
                    raise
                run.note(f"open door {c}: {f.reason}")
        self.door_closed = False
        await self.to_post()
        if self.st.weapon is not None:
            run.keep(await run.m.items.select(self.st.weapon, any_variant=True))

    async def pearls_held(self) -> int:
        """Pearls carried, from a full inventory read (pearls picked up into the main inventory
        count too); the hotbar count, then the last known count, when the read fails."""
        try:
            return (await read_inventory(self.run)).get((PEARL, None), 0)
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            self.run.note(f"pearl count: {f.reason}")
        s = await self.run.snap(HUD)
        n = s.hotbar_count(PEARL)
        return int(n) if n is not None else self.pearls


async def survey_bearing(run: NetherRun, default_yaw: float) -> float:
    """The cardinal bearing with the most endermen in view (looked for with the camera pitched
    down, so no head comes under the crosshair outside the cell); ``default_yaw`` when none."""
    counts: dict[Heading, float] = {}
    for h in (Heading.SOUTH, Heading.WEST, Heading.NORTH, Heading.EAST):
        r = await run.m.aim.look_to(Facing(h.yaw, 25.0), tol_deg=4.0, stepping=False)
        run.keep(r)
        if not r.ok:
            continue  # refused (an enderman near the crosshair): the camera was pitched down
        s = await run.snap(F3, DETECTIONS)
        if s.facing is None:
            continue
        for d in s.detections_of(ENDERMAN):
            if d.distance_est is not None and d.distance_est > run.nf.provoke_range:
                continue
            yaw = d.world_yaw if d.world_yaw is not None else s.facing.yaw + (d.yaw_offset_deg or 0.0)
            best = Heading.from_yaw(yaw)
            counts[best] = counts.get(best, 0.0) + 1.0 / max(4.0, d.distance_est or 16.0)
    if not counts:
        return default_yaw
    return max(counts, key=lambda h: counts[h]).yaw


def head_offsets(d: Detection, deg_per_px: float, height: float, *, below_top: float = 0.25) -> tuple[float, float] | None:
    """(yaw, pitch) offsets of an enderman's head from the crosshair: the box top less
    ``below_top`` blocks (the eyes), from the detection box; without a box, from the estimated
    distance to the body centre. None when neither is known."""
    if d.yaw_offset_deg is None or d.pitch_offset_deg is None:
        return None
    if d.bbox_px is not None and d.center_px is not None and height > 0:
        y0, y1 = d.bbox_px[1], d.bbox_px[3]
        head_y = y0 + (y1 - y0) * (below_top / height)
        return d.yaw_offset_deg, d.pitch_offset_deg + (head_y - d.center_px[1]) * deg_per_px
    if d.distance_est is not None and d.distance_est > 0:
        rise = height / 2.0 - below_top
        return d.yaw_offset_deg, d.pitch_offset_deg - math.degrees(math.atan2(rise, d.distance_est))
    return None


def cell_plan(run: NetherRun, here: Vec3, yaw: float) -> StructurePlan:
    """The hunting cell around the player's cell, doorway toward ``yaw`` (corners filled)."""
    return two_cell_plan(here.block(), Heading.from_yaw(yaw), "back", "doorway", corners=True, floor=True)


async def _hunt(run: NetherRun, p: HuntParams) -> Outcome:
    s = await run.require_nether()
    f3 = s.f3
    if p.require_forest and (f3 is None or f3.biome is None or WARPED_BIOME_ID not in f3.biome):
        raise SkillFailure("nether.not_in_warped_forest", f"biome {f3.biome if f3 else None}")
    target = p.target_pearls or run.ncfg.enderman_target_pearls
    max_kills = p.max_kills or run.ncfg.enderman_max_kills
    counts = await read_inventory(run)
    pearls0 = counts.get((PEARL, None), 0)
    if pearls0 >= target:
        return run.succeeded(f"already holding {pearls0} pearls")
    weapon = await best_weapon(run)
    if weapon is None:
        raise SkillFailure("survival.no_weapon", "no axe carried (never a sword: gate.weapon.no_sword)")
    s, pos = await run.position()
    door_yaw = await survey_bearing(run, s.facing.yaw if s.facing is not None else 0.0)
    run.data["doorway_yaw"] = door_yaw
    plan = cell_plan(run, pos, door_yaw)
    res: BuildResult = await build_plan_retrying(run, plan, materials=run.ncfg.cell_blocks)
    if not res.verified:
        raise SkillFailure("nether.cell_incomplete", f"leaks {res.leaks[:3]}, unverified {res.unverified[:3]}", partial=bool(run.evidence))
    hunt = Hunt(run, plan)
    hunt.st.weapon = weapon
    hunt.pearls = pearls0
    lo, hi = plan.interior_bounds()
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
    door = plan.frame.at(1, 0)
    run.add_evidence([s.f3_evidence(f"hunting cell built ({res.placed} blocks), doorway {door.x},{door.y},{door.z}")])
    await hunt.to_post()
    await hunt.look_out()
    poll = 4
    # the hunt ends with the call's remaining budget less a reserve (the door reopened, the last
    # pick-up and the inventory read), counted from now: the build already used part of it
    budget_end = run.now_tick() + max(0, run.budget_left() - run.ncfg.fight_reserve_ticks)
    idle = 0
    pending_pickup = False
    closed_at = 0
    last_angry_seen = -10**9
    last_hp: float | None = None
    last_check = run.now_tick()
    stuck = run.ncfg.enderman_stuck_ticks
    try:
        while run.now_tick() < budget_end and hunt.kills < max_kills:
            s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
            run.raise_if_dead(s)
            dets = s.detections_of(ENDERMAN)
            if hunt.count_kills(dets, s.subtitle(DEATH_SUBTITLE) is not None):
                pending_pickup = True
                run.publish(FightProgress(skill=run.name, mob="enderman", kills_observed=hunt.kills, swings=hunt.st.swings, hides=0, drops_held=None))
            now = run.now_tick()
            if any(TAG_AGGRO in d.tags for d in dets):
                last_angry_seen = now
            hp = s.health
            hurt = hp is not None and last_hp is not None and hp < last_hp - 0.5
            last_hp = hp if hp is not None else last_hp
            if hurt or now - last_check >= run.ncfg.cell_check_ticks:
                # a hit (a fireball can blow the cell open) or the periodic look: back to the
                # post, verify every wall and roof cell and repair what is open
                last_check = now
                await hunt.to_post()
                ok = await hunt.check_cell()
                if ok is False:
                    raise SkillFailure("nether.cell_incomplete", "the hunting cell was breached and could not be repaired", partial=True)
                if ok is None:
                    last_check = now - run.ncfg.cell_check_ticks + 100  # look again shortly
                await hunt.look_out()
                continue
            front_ok = now - last_angry_seen >= stuck
            if hunt.door_closed:
                if now - closed_at >= run.ncfg.ghast_hide_ticks:
                    await hunt.open_door()
                    await hunt.look_out()
                else:
                    await run.mc.wait(poll * 5)
                continue
            if s.detections_of(GHAST) or s.detections_of(GHAST_FIREBALL):
                if await hunt.close_door():
                    closed_at = run.now_tick()
                    continue
            if s.health is not None and s.health < run.risk.retreat_health_hp:
                # the post is out of reach of every standing spot outside: eat there
                r = await run.m.items.eat(until_hunger=run.risk.pre_fight_min_hunger, before_fight=True)
                run.keep(r)
                if hunt.st.weapon is not None:
                    run.keep(await run.m.items.select(hunt.st.weapon, any_variant=True))
            angry: list[Detection] = []
            for d in dets:
                if TAG_AGGRO not in d.tags:
                    continue
                t = hunt.targets.setdefault(d.track_id, _Target(now)) if d.track_id is not None else None
                if t is not None:
                    if t.angry_since is None:
                        t.angry_since = now
                    if t.ignored:
                        continue
                angry.append(d)
            reach = hunt.reach()
            close = [d for d in angry if d.distance_est is not None and d.distance_est <= reach]
            if close:
                idle = 0
                tgt = min(close, key=lambda d: d.distance_est or 9.0)
                if not await hunt.swing_legs(tgt):
                    await run.mc.wait(min(poll, max(1, cooldown_left(run, hunt.st))))
                continue
            if angry:
                idle = 0
                for d in angry:
                    t = hunt.targets.get(d.track_id) if d.track_id is not None else None
                    if t is not None and t.angry_since is not None and now - t.angry_since > stuck and t.last_hit is None:
                        t.ignored = True  # behind a wall: it cannot come to the doorway
                await run.mc.wait(poll)
                continue
            if not front_ok:
                # an angry one was seen lately (perhaps one ignored behind a wall): stay at the post
                await hunt.to_post()
                await hunt.look_out()
                await run.mc.wait(poll * 2)
                continue
            if pending_pickup:
                pending_pickup = False
                await hunt.pick_up_at_door()
                hunt.pearls = await hunt.pearls_held()
                hunt.collections += 1
                if hunt.pearls >= target:
                    break
                continue
            if any(t.angry_since is not None and not t.ignored and now - max(t.angry_since, t.last_hit or 0) < stuck for t in hunt.targets.values()):
                # an angry one is out of view (teleporting toward the doorway): wait at the post
                await hunt.to_post()
                await hunt.look_out()
                await run.mc.wait(poll * 2)
                continue
            calm = await hunt.scan_front()
            if calm and TAG_AGGRO not in calm[0].tags:
                idle = 0
                await hunt.provoke(calm[0])
                await hunt.to_post()
                await hunt.look_out()
                continue
            await hunt.to_post()
            idle += 1
            if hunt.kills and idle == 3 and not s.detections:
                await hunt.walk_out_for_pearls()
                hunt.pearls = await hunt.pearls_held()
                if hunt.pearls >= target:
                    break
            await hunt.look_out(idle)
            await run.mc.wait(max(poll, run.ncfg.enderman_watch_ticks // 4))
    finally:
        await lower_shield(run, hunt.st)
    if hunt.door_closed:
        await hunt.open_door()
    s = await run.snap(DETECTIONS)
    if hunt.kills and not any(TAG_AGGRO in d.tags for d in s.detections_of(ENDERMAN)):
        await hunt.pick_up_at_door()
    counts = await read_inventory(run)
    pearls = counts.get((PEARL, None), 0)
    run.publish(FightProgress(skill=run.name, mob="enderman", kills_observed=hunt.kills, swings=hunt.st.swings, hides=0, drops_held=pearls))
    run.publish(ShelterOpened(skill=run.name, dimension=Dimension.NETHER.value, center=(hunt.back.x, hunt.back.y, hunt.back.z), opening=((door.x, door.y, door.z), (door.x, door.y + 1, door.z))))
    run.data.update({"pearls": pearls, "pearls_gained": pearls - pearls0, "kills_observed": hunt.kills, "provoked": hunt.provoked, "swings": hunt.st.swings, "door_closes": hunt.door_closes})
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

__all__ = ["ENDERMAN_CELL_HUNT", "Hunt", "HuntParams", "cell_plan", "head_offsets", "survey_bearing"]
