"""The fortress leg: INV-C banking at the portal, the covered approach and the spawner bunker.

``nether.bank_at_portal`` (INV-C before the fortress): pearls, rods and every spare potion go
into a sealed chest beside the Nether portal of the respawn base, one fire resistance kept
(the survival module's bank chest, reused).

``nether.fortress_approach``: walk to the bunker site in short legs while counting how long
each blaze has been in view (:class:`~rsg.skills.nether.reading.SightTracker`): before any blaze
holds line of sight for its full charge (fact ``blaze.attack_cycle``) the shield goes up
toward it; with no shield, or with two or more charging and no potion that stops fireballs, the
player steps back along the path walked until out of every blaze's view (a blaze's charge
resets the moment sight breaks). A blaze that comes within attack reach is answered with a
full-cooldown axe swing (self-defence: blazes melee at close range, and in the simulator a
shield-only approach died on every regression seed). That is blaze combat outside the bunker,
so the approach and the bunker declare ``fight_blaze_open`` (with ``melee``/``combat``): under
the gate catalog as written (``gate.blaze.doorway_only``) the generator removes them outside a
verified 1-2-block bunker, which no route can reach; the conflict is filed as a core change
request in docs/modules/skills_nether.md. The spec's "under 2-high cover" is approximated (no
roofed corridor is built; see the deviations there).

``nether.spawner_bunker`` (scenario ``spawner_bunker_site``): the bunker of
:class:`~rsg.skills.nether.geometry.BunkerPlan` - a 2-high fighting cell and a hidden side nook
outside the spawner's spawn volume, a 1-high firing tunnel and a head-height window. Blazes
cannot enter or spawn inside, none outside the window is within its melee range, and the window
is narrow, so only a blaze right in front of it sees the player.

* the site (:func:`choose_site`): the closest one already under cover (a corridor roof), else the
  gate policy's 1-2-block gap; chosen from outside the spawner's activation radius;
* the build: sealed (the window filled) and front first, so blazes lose sight of the builder
  early; the sight guard between placements (shield, out of view, and a self-defence swing at a
  blaze within reach: ``fight_blaze_open``, declared);
  health under the retreat threshold sends the player out of the activation radius to heal,
  facing the blazes (:func:`retreat_and_recover`);
* the fight: shield up toward the tunnel; a blaze in reach through the window is swung at with a
  full-cooldown axe swing (3 per blaze); the player steps into the nook when two or more blazes
  in view are charging, or with no raised shield before any one completes its charge (fact
  ``blaze.attack_cycle``), unless a validated fact says fire resistance stops fireballs and the
  potion is active; fire resistance is drunk at the first sighting; low health or hunger: hide in
  the nook and eat (the fortress deadline's "seal the cell and eat");
* rods are collected through the opened tunnel floor when no blaze is in view, at least every
  ``rod_collect_every_ticks`` (items despawn) and when the observed kills should have dropped
  enough; the fight ends before the call's tick budget;
* the count that decides success is an inventory read: never a kill tally;
* leaving (``leave`` / ``leave_after_bunker``): back out along the covered route walked in
  (reversed, under the sight guard), published in ``nether.bunker_left``; a resumed bunker
  without a recorded route leaves straight back along the approach axis.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordKind
from rsg.core.observation import Detection
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor.primitives.blocks import CellState, probe_cell
from rsg.motor.reflexes.skills import estimate_position
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.chests import build_bank
from rsg.skills.survival.common import read_inventory, travel_to
from rsg.skills.survival.events import ItemsBanked
from rsg.skills.survival.items import irreplaceables_in, labels, objectives_to_bank
from rsg.skills.survival.signals import active_respawn, portal_pair

from .base import DETECTIONS, F3, HUD, IN_NETHER, NetherRun, NetherSkill, make_spec, patient
from .cells import GuardedBuilder, PlanBuilder, bunker_structure, open_window
from .combat import FightState, best_weapon, cooldown_left, has_shield, lower_shield, raise_shield, swing_at, swing_facing
from .events import BunkerBuilt, BunkerLeft, FightProgress
from .geometry import BunkerPlan, StructurePlan, bunker_plan, heading_toward, slit_aim
from .reading import BLAZE, SightTracker

SPAWNER_BLOCK = "minecraft:spawner"
SPAWNER_DET = "block.minecraft.spawner"
BLAZE_ROD = "minecraft:blaze_rod"
POTION = "minecraft:potion"
FIRE_RES = "fire_resistance"
FIRE_RES_EFFECT = "minecraft:fire_resistance"
ROD_ITEM_DET = "item.minecraft.blaze_rod"

NAME_BANK = "nether.bank_at_portal"
NAME_APPROACH = "nether.fortress_approach"
NAME_BUNKER = "nether.spawner_bunker"


# --- shared: locating the spawner --------------------------------------------------------------------------------


async def locate_spawner(run: NetherRun, given: tuple[int, int, int] | None) -> BlockPos:
    """The spawner block: the given cell, a recorded BLAZE_SPAWNER entry, or a spawner detection
    turned to and read off the F3 targeted-block line (exact cell, never estimated)."""
    if given is not None:
        return BlockPos(*given)
    s, pos = await run.position()
    entries = run.view.coords.query(CoordKind.BLAZE_SPAWNER, Dimension.NETHER)
    if entries:
        e = min(entries, key=lambda e: e.pos.horizontal_distance(pos))
        if e.pos.horizontal_distance(pos) <= run.nf.spawner_activation_radius + 16:
            return e.pos.block()
    base = s.facing.yaw if s.facing is not None else 0.0
    for k in range(8):
        if k:
            r = await run.m.aim.look_to(Facing(base + 45.0 * k, 10.0), tol_deg=4.0, stepping=False)
            run.keep(r)
        s = await run.snap(F3, DETECTIONS)
        dets = s.detections_of(SPAWNER_DET)
        if not dets:
            continue
        d = min(dets, key=lambda d: d.distance_est if d.distance_est is not None else 1e9)
        f = s.facing
        if f is None or d.yaw_offset_deg is None or d.pitch_offset_deg is None:
            continue
        r = await run.m.aim.look_to(Facing(f.yaw + d.yaw_offset_deg, f.pitch + d.pitch_offset_deg), tol_deg=1.0, stepping=False)
        run.keep(r)
        s = await run.snap(F3)
        if s.targeted_block_id == SPAWNER_BLOCK and s.targeted_block is not None:
            cell = s.targeted_block
            run.add_evidence([s.f3_evidence(f"spawner at {cell.x},{cell.y},{cell.z}")])
            run.propose(s, CoordKind.BLAZE_SPAWNER, cell.center(), confidence=1.0, attrs={"block": SPAWNER_BLOCK, "located_by": "f3_targeted_block"})
            return cell
    raise SkillFailure("nether.no_spawner", "no spawner seen around here and none recorded nearby", partial=bool(run.evidence))


# --- shared: exposure discipline -------------------------------------------------------------------------------------


class Exposure:
    """Line-of-sight timing for blazes: the limit is the charge time (fact) minus a margin."""

    def __init__(self, run: NetherRun, limit_ticks: int | None = None) -> None:
        self.run = run
        self.tracker = SightTracker(BLAZE)
        charge = run.nf.blaze_charge_ticks
        self.limit = limit_ticks if limit_ticks is not None else max(1, charge - run.ncfg.peek_margin_ticks)

    def update(self, snap) -> int:  # noqa: ANN001 - a motor Snapshot
        """Feed one read; the longest continuous exposure (ticks). A blaze in view whose exposure
        cannot be timed (no track id and no bearing) counts as at the limit (fail closed)."""
        tick = self.run.now_tick()
        f = snap.facing
        self.tracker.update(tick, snap.detections, f.yaw if f is not None else None)
        longest = self.tracker.longest(tick)
        return max(longest, self.limit) if self.tracker.blind else longest

    def over(self, longest: int) -> bool:
        return longest >= self.limit or self.tracker.blind


def fire_res_active(snap) -> bool | None:  # noqa: ANN001 - a motor Snapshot
    hud = snap.hud
    if hud is None or hud.effects is None:
        return None
    return any(e.effect == FIRE_RES_EFFECT for e in hud.effects)


async def drink_fire_resistance(run: NetherRun) -> bool:
    """Drink a fire resistance potion when carried and not active; verified by the HUD effect."""
    s = await run.snap(HUD)
    if fire_res_active(s):
        return True
    if s.hotbar_index_of(POTION, FIRE_RES) is None and (run.view.inventory.count(POTION, FIRE_RES) or 0) <= 0:
        return False
    r = await run.m.items.select(POTION, variant=FIRE_RES)
    run.keep(r)
    if not r.ok:
        return False
    r = await run.m.items.use(run.mc.facts.use_ticks("drink") + 2)
    run.keep(r)
    s = await run.snap(HUD)
    ok = fire_res_active(s) is True
    if ok:
        run.add_evidence([s.hud_evidence("fire resistance active")])
    return ok


# --- nether.bank_at_portal ---------------------------------------------------------------------------------------


class BankAtPortalParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    keep_fire_resistance: int | None = Field(None, ge=0, le=4)


async def _bank_at_portal(run: NetherRun, p: BankAtPortalParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    bed = active_respawn(run.view)
    if bed is None:
        raise SkillFailure("survival.no_respawn_point", "no message-confirmed respawn point to bank beside")
    _, np_ = portal_pair(run.view, bed.pos)
    if np_ is None:
        raise SkillFailure("nether.no_home_portal", "no Nether portal linked to the respawn base is recorded")
    if pos.horizontal_distance(np_.pos) > run.cfg.nether_bank_portal_blocks - 3.0:
        run.require(await travel_to(run, np_.pos, tol=3.0))
    counts = await read_inventory(run)
    keep_n = p.keep_fire_resistance if p.keep_fire_resistance is not None else run.cfg.keep_fire_resistance
    deposit, keep = objectives_to_bank(counts, keep_fire_resistance=keep_n)
    run.data.update({"deposit": labels(deposit), "keep": labels(keep)})
    if not deposit:
        return run.succeeded("nothing to bank: no pearls, rods or spare potions carried")
    built = await patient(run, lambda: build_bank(run, deposit))
    after = await read_inventory(run)
    left = {k: n for k, n in irreplaceables_in(after).items() if k not in keep or n > keep[k]}
    run.publish(ItemsBanked(skill=run.name, chest=(built.shell.chest.x, built.shell.chest.y, built.shell.chest.z), deposited=labels(built.contents), kept=labels(keep)))
    if left:
        raise SkillFailure("survival.items_missing", f"still carrying {labels(left)}", partial=True)
    return run.succeeded(f"banked {labels(built.contents)} at the Nether portal; kept {labels(keep)}")


BANK_AT_PORTAL = NetherSkill(
    make_spec(
        NAME_BANK,
        "INV-C: bank pearls, rods and spare potions in a sealed chest at the Nether portal (keep one fire resistance)",
        BankAtPortalParams,
        6000,
        12_000,
        tags=("open_chest",),
        risk=RiskClass.LOW,
        phases=("pearls", "fortress"),
        preconditions=(IN_NETHER,),
        milestones=("fortress.objectives_banked",),
    ),
    _bank_at_portal,
)


# --- covered walking --------------------------------------------------------------------------------------------------

STOP_REASONS = frozenset({"core.death", "motor.fell", "motor.lava_ahead", "motor.void_ahead", "motor.drop_ahead", "motor.f3_unreadable"})
"""Walk failures that end a covered walk (damage does not: the guard answers it)."""


async def shield_wait(run: NetherRun, st: FightState, exposure: Exposure, *, max_ticks: int, may_swing: bool = False) -> bool:
    """Defend until no blaze charges in view and none is within attack reach (or ``max_ticks``
    game ticks have passed, whatever happens in between):

    * with ``may_swing`` (only a skill that declares ``fight_blaze_open`` may pass it; none here
      does), a blaze within reach is swung at whenever the axe cooldown allows;
    * otherwise the shield is held toward the most dangerous blaze: the nearest one within the
      blaze melee range (fact), else the nearest charging one.

    Returns False when nothing could be done (no shield, and no swing allowed or no weapon)."""
    reach = run.mc.facts.entity_reach + run.nf.blaze_width / 2.0
    melee = run.nf.blaze_melee_range + run.nf.blaze_width
    start = run.now_tick()
    raised = False
    while run.now_tick() - start < max_ticks:
        s = await run.snap(F3, HUD, DETECTIONS)
        run.raise_if_dead(s)
        exposure.update(s)
        blazes = s.detections_of(BLAZE)
        close = [d for d in blazes if d.distance_est is not None and d.distance_est <= reach]
        charging = [b for b in blazes if "charging" in b.tags]
        if not charging and not close:
            break
        if may_swing and close and st.weapon is not None and cooldown_left(run, st) == 0:
            t = min(close, key=lambda d: d.distance_est or 9.0)
            await swing_at(run, st, t)
            raised = False
            continue
        near = [d for d in close if d.distance_est is not None and d.distance_est <= melee]
        t = min(near or charging or close, key=lambda d: d.distance_est if d.distance_est is not None else 1e9)
        f = s.facing
        face = Facing(f.yaw + (t.yaw_offset_deg or 0.0), max(-40.0, min(40.0, f.pitch + (t.pitch_offset_deg or 0.0)))) if f is not None else None
        if await raise_shield(run, st, face):
            raised = True
        elif not (may_swing and st.weapon is not None):
            return False
        await run.mc.wait(3)
    if raised or st.shield_up:
        await lower_shield(run, st)
    return True


def shield_facing(snap: Snapshot, blazes: list[Detection]) -> Facing | None:
    """Where to hold the shield: the circular mean bearing of the charging blazes (the shield
    covers the half-space in front), else the nearest blaze; pitch toward that blaze, bounded."""
    f = snap.facing
    if f is None or not blazes:
        return None
    charging = [b for b in blazes if "charging" in b.tags] or blazes
    yaws = [f.yaw + (b.yaw_offset_deg or 0.0) for b in charging]
    sx = sum(math.sin(math.radians(y)) for y in yaws)
    cx = sum(math.cos(math.radians(y)) for y in yaws)
    yaw = math.degrees(math.atan2(sx, cx)) if (sx or cx) else f.yaw
    near = min(charging, key=lambda b: b.distance_est if b.distance_est is not None else 1e9)
    pitch = max(-40.0, min(40.0, f.pitch + (near.pitch_offset_deg or 0.0)))
    return Facing(yaw, pitch)


class SightGuard:
    """The exposure discipline while walking or building near a spawner, outside the bunker.

    Blaze combat outside the bunker is what ``gate.blaze.doorway_only`` removes, so by default
    the guard never swings; ``may_swing`` (passed only by skills that declare
    ``fight_blaze_open``: ``nether.fortress_approach`` and ``nether.spawner_bunker``) adds a
    self-defence swing at a blaze within attack reach:

    * the first blaze sighting drinks fire resistance (when carried);
    * a blaze in view that charges, or that has been in view for the charge time minus the
      margin (or whose exposure cannot be timed: fail closed), is answered with the shield held
      toward the charging blazes (their mean bearing: the shield covers the front half-space)
      until none charges in view; with no shield to raise, by breaking line of sight: the player
      steps back along the path walked (:attr:`trail`) until no blaze is in view and stays out of
      view ``break_sight_ticks``. (Stepping back with the shield lowered when two or more charge,
      the research's rule in the bunker's nook, was measured worse in the open: blazes follow,
      and the player is hit on the way; inside the bunker the nook rule applies unchanged);
    * health under the risk policy's retreat threshold is reported (the caller retreats).
    """

    def __init__(self, run: NetherRun, st: FightState, limit_ticks: int | None = None, *, may_swing: bool = False) -> None:
        self.run = run
        self.st = st
        self.exposure = Exposure(run, limit_ticks)
        self.drank = False
        self.shield_waits = 0
        self.sight_breaks = 0
        self.may_swing = may_swing
        self.trail: list[Vec3] = []
        """Positions the covered walk passed (oldest first): the way back out of a blaze's view."""

    def mark(self, pos: Vec3) -> None:
        """Remember a position the walk reached (the step-back path)."""
        if not self.trail or self.trail[-1].horizontal_distance(pos) >= 0.75:
            self.trail.append(pos)

    async def fight_close(self, max_rounds: int = 40) -> int:
        """Only with ``may_swing``: blazes within attack reach (they melee at close range) are
        swung at with the full axe cooldown, the shield raised toward them between swings, until
        none is in reach. Returns the swings made (0 without ``may_swing``)."""
        run = self.run
        if not self.may_swing:
            return 0
        reach = run.mc.facts.entity_reach + run.nf.blaze_width / 2.0
        swings = 0
        for _ in range(max_rounds):
            s = await run.snap(F3, HUD, DETECTIONS)
            run.raise_if_dead(s)
            close = [d for d in s.detections_of(BLAZE) if d.distance_est is not None and d.distance_est <= reach]
            if not close or self.st.weapon is None:
                break
            t = min(close, key=lambda d: d.distance_est or 9.0)
            f = s.facing
            face = Facing(f.yaw + (t.yaw_offset_deg or 0.0), max(-40.0, min(40.0, f.pitch + (t.pitch_offset_deg or 0.0)))) if f is not None else None
            if cooldown_left(run, self.st) > 0:
                await raise_shield(run, self.st, face)
                await run.mc.wait(min(cooldown_left(run, self.st), 5))
                continue
            if await swing_at(run, self.st, t):
                swings += 1
            await raise_shield(run, self.st, face)
        await lower_shield(run, self.st)
        return swings

    async def break_sight(self, *, max_steps: int = 4) -> bool:
        """Step back along :attr:`trail` (at most ``max_steps`` points) until no blaze is in view,
        then stay there ``break_sight_ticks`` (stepping farther back if one comes into view).
        True when the player ended out of every blaze's view."""
        run = self.run
        await lower_shield(run, self.st)
        _, here = await run.position()
        back = [p for p in reversed(self.trail) if p.horizontal_distance(here) >= 0.75][:max_steps]
        for p in back:
            r = await run.m.move.walk_to(p, 0.4, sneak=True)
            run.keep(r)
            if not r.ok and r.reason in STOP_REASONS:
                run.raise_if_dead(await run.snap())
                if r.reason in ("core.death", "motor.f3_unreadable"):
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                break
            s = await run.snap(F3, HUD, DETECTIONS)
            run.raise_if_dead(s)
            if s.detections is None or s.detections_of(BLAZE):
                continue
            waited = 0
            seen_again = False
            while waited < run.ncfg.break_sight_ticks:
                await run.mc.wait(5)
                waited += 5
                s = await run.snap(DETECTIONS, HUD)
                run.raise_if_dead(s)
                if s.detections is None or s.detections_of(BLAZE):
                    seen_again = True
                    break
            if not seen_again:
                self.sight_breaks += 1
                self.exposure.tracker.reset()
                return True
        return False

    async def check(self) -> None:
        run = self.run
        if self.may_swing and self.st.weapon is not None:
            await self.fight_close()
        s = await run.snap(F3, HUD, DETECTIONS)
        run.raise_if_dead(s)
        longest = self.exposure.update(s)
        blazes = s.detections_of(BLAZE)
        if blazes and not self.drank:
            self.drank = True
            if await drink_fire_resistance(run):
                run.data["fire_resistance_drunk_tick"] = run.now_tick()
            if self.st.weapon is not None:
                run.keep(await run.m.items.select(self.st.weapon, any_variant=True))
            s = await run.snap(F3, HUD, DETECTIONS)
            blazes = s.detections_of(BLAZE)
        charging = [d for d in blazes if "charging" in d.tags]
        if self.exposure.over(longest) or charging:
            self.shield_waits += 1
            if not has_shield(s) and await self.break_sight():
                return
            if not await shield_wait(run, self.st, self.exposure, max_ticks=self.exposure.limit + run.nf.blaze_volley_ticks, may_swing=self.may_swing):
                run.note("blaze charging, no shield and no way out of its view")
            self.exposure.tracker.reset()

    async def engage(self, *, max_ticks: int, quiet_ticks: int, retreat_on_low_health: bool = True) -> bool:
        """Hold position, shield first: between (optional, ``may_swing``) swings the shield is
        held toward the blazes (the circular mean bearing of the charging ones, else the
        nearest); with no shield, or with ``hide_when_charging`` charging, the guard breaks line
        of sight instead. Returns True once no blaze has been in view for ``quiet_ticks``, False
        after ``max_ticks``. Health under the risk policy's retreat threshold raises
        ``nether.health_low``."""
        run = self.run
        start = run.now_tick()
        last_seen = start
        reach = run.mc.facts.entity_reach + run.nf.blaze_width / 2.0 - run.ncfg.reach_margin_blocks
        try:
            while run.now_tick() - start < max_ticks:
                s = await run.snap(F3, HUD, DETECTIONS)
                run.raise_if_dead(s)
                if retreat_on_low_health and s.health is not None and s.health < run.risk.retreat_health_hp:
                    raise SkillFailure("nether.health_low", "health under the retreat threshold while blazes were about", partial=bool(run.evidence))
                self.exposure.update(s)
                blazes = s.detections_of(BLAZE)
                if not blazes:
                    if run.now_tick() - last_seen >= quiet_ticks:
                        return True
                    await lower_shield(run, self.st)
                    await run.mc.wait(5)
                    continue
                last_seen = run.now_tick()
                if not self.drank:
                    self.drank = True
                    await lower_shield(run, self.st)
                    if await drink_fire_resistance(run):
                        run.data["fire_resistance_drunk_tick"] = run.now_tick()
                    if self.st.weapon is not None:
                        run.keep(await run.m.items.select(self.st.weapon, any_variant=True))
                    continue
                close = [d for d in blazes if d.distance_est is not None and d.distance_est <= reach]
                if self.may_swing and close and self.st.weapon is not None and cooldown_left(run, self.st) == 0:
                    if await swing_at(run, self.st, min(close, key=lambda d: d.distance_est or 9.0)):
                        continue
                if not has_shield(s) and self.trail:
                    if await self.break_sight():
                        continue
                face = shield_facing(s, blazes)
                if not self.st.shield_up or face is not None:
                    await raise_shield(run, self.st, face)
                await run.mc.wait(3)
            return False
        finally:
            await lower_shield(run, self.st)

    async def low_health(self) -> bool:
        s = await self.run.snap(HUD)
        return s.health is not None and s.health < self.run.risk.retreat_health_hp


async def covered_walk(run: NetherRun, goal: Vec3, guard: SightGuard, *, tol: float, leg_blocks: float = 2.5, engage_first: bool = False) -> None:
    """Walk to ``goal`` in short legs with the :class:`SightGuard` between legs (``fortress_approach``).
    Every position reached is added to the guard's :attr:`~SightGuard.trail` (the way back out of
    a blaze's view, and the covered route out of the bunker later).

    With ``engage_first`` the walk does not advance while a blaze is in view: the guard holds
    position (shield, break line of sight) until it has been quiet (:meth:`SightGuard.engage`).

    Damage taken on a leg does not end the walk (the guard answers the shooter); a fall, lava,
    a void or a drop ahead, or an unreadable F3, does."""
    hits = 0
    _, start = await run.position()
    guard.mark(start)
    for _ in range(300):
        await guard.check()
        s, pos = await run.position()
        guard.mark(pos)
        d = pos.horizontal_distance(goal)
        if d <= tol:
            return
        if engage_first and (await run.snap(DETECTIONS)).detections_of(BLAZE):
            # never walk into blazes: hold here (shield up, out of view) until quiet
            await guard.engage(max_ticks=run.ncfg.engage_max_ticks, quiet_ticks=run.ncfg.collect_quiet_ticks)
            continue
        k = min(1.0, leg_blocks / d)
        leg = Vec3(pos.x + (goal.x - pos.x) * k, goal.y, pos.z + (goal.z - pos.z) * k)
        r = await run.m.move.walk_to(leg, tol if k >= 1.0 else 0.4)
        run.keep(r)
        if r.ok:
            continue
        if r.reason in STOP_REASONS:
            run.raise_if_dead(await run.snap())
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason == "motor.took_damage":
            hits += 1
            if await guard.low_health():
                raise SkillFailure("nether.health_low", "health under the retreat threshold on the approach", partial=bool(run.evidence))
            continue
        if r.reason in ("motor.blocked", "motor.no_progress") and hits == 0:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    raise SkillFailure("nether.travel_blocked", f"did not reach {goal.x:.1f},{goal.z:.1f}", partial=bool(run.evidence))


async def walk_route_covered(run: NetherRun, route: list[Vec3], guard: SightGuard, *, tol: float) -> list[Vec3]:
    """:func:`covered_walk` through the waypoints in order (the last to ``tol``). Returns the
    waypoints reached."""
    done: list[Vec3] = []
    for i, wp in enumerate(route):
        await covered_walk(run, wp, guard, tol=tol if i == len(route) - 1 else 1.5)
        done.append(wp)
    return done


def thin_route(points: list[Vec3], spacing: float) -> list[Vec3]:
    """Every point at least ``spacing`` blocks (horizontally) after the last one kept, and the end."""
    out: list[Vec3] = []
    for p in points:
        if not out or out[-1].horizontal_distance(p) >= spacing:
            out.append(p)
    if points and out[-1] is not points[-1]:
        out.append(points[-1])
    return out


async def retreat_and_recover(run: NetherRun, guard: SightGuard, away: Vec3, *, heal_to: float, face_yaw: float | None = None) -> None:
    """Walk to ``away`` (out of the spawner's activation radius), wait until no blaze is in view,
    eat to the pre-fight hunger and wait for natural regeneration (bounded)."""
    try:
        await covered_walk(run, away, guard, tol=1.5)
    except SkillFailure as f:
        if f.reason == "core.death":
            raise
        run.note(f"retreat: {f.reason}")
    if face_yaw is not None:
        # face the way the blazes come from: a shield only covers the front
        r = await run.m.aim.look_to(Facing(face_yaw, 0.0), tol_deg=5.0, stepping=False)
        run.keep(r)
    for _ in range(120):
        s = await run.snap(HUD, DETECTIONS)
        run.raise_if_dead(s)
        if s.detections_of(BLAZE):
            # out of the spawner's range but still in view: shield toward them, out of view if need be
            await guard.engage(max_ticks=100, quiet_ticks=20, retreat_on_low_health=False)
            continue
        if s.hunger is not None and s.hunger < run.risk.pre_fight_min_hunger:
            r = await run.m.items.eat(until_hunger=run.risk.pre_fight_min_hunger, before_fight=True)
            run.keep(r)
            if not r.ok:
                run.note(f"eat: {r.reason}")
        if s.health is not None and s.health >= heal_to:
            return
        await run.mc.wait(20)


# --- nether.fortress_approach -------------------------------------------------------------------------------------------


class ApproachParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spawner: tuple[int, int, int] | None = None
    gap: int | None = Field(None, ge=1, le=2)
    depth: int | None = Field(None, ge=0, le=2)


def plan_ok(run: NetherRun, plan: BunkerPlan) -> bool:
    """Interior outside the spawn volume, no blaze at the window within melee range, window in reach (facts)."""
    h, v = run.nf.spawn_volume
    return plan.outside_spawn_volume(h, v) and plan.melee_clear(run.nf.blaze_melee_range, run.nf.blaze_width / 2.0) and plan.reach_ok(run.mc.facts.entity_reach, run.ncfg.reach_margin_blocks)


def choose_plan(run: NetherRun, spawner: BlockPos, here: Vec3, gap: int, depth: int) -> BunkerPlan:
    """The bunker plan from the side the player is on; the nook goes right unless only left fits."""
    approach = heading_toward(here, spawner.center())
    for side in (1, -1):
        plan = bunker_plan(spawner, approach, gap=gap, depth=depth, nook_side=side)
        if plan_ok(run, plan):
            return plan
    raise SkillFailure("nether.bunker_site", f"no bunker geometry (gap {gap}, depth {depth}) is outside the spawn volume, out of blaze melee range and within reach")


async def covered(run: NetherRun, cell: BlockPos) -> bool:
    """Is there a roof over ``cell`` (a solid block seen within the two cells above its 2-high
    space)? Cover is a preference for the site, never a safety assumption: the bunker builds its
    own roof and verifies it."""
    for dy in (2, 3):
        c = cell.offset(0, dy, 0)
        # aim just inside the block's bottom face: a ceiling seen from below along a corridor is
        # met at its underside, not through its nearer neighbours (a grazing ray to the centre is)
        p = await probe_cell(run.mc, c, Vec3(c.x + 0.5, c.y + 0.05, c.z + 0.5))
        if p.state is CellState.SOLID:
            return True
    return False


async def choose_site(run: NetherRun, spawner: BlockPos, here: Vec3, depth: int, *, min_gap: int, max_gap: int) -> BunkerPlan:
    """The bunker site: the 1-2-block gap of the gate policy when the way there is quiet; while
    blazes are about, the closest site whose fighting cell is already under cover (a fortress
    corridor roof), so the build is never done in the open under fire. Falls back to the
    closest valid site."""
    s = await run.snap(F3, DETECTIONS)
    quiet = not s.detections_of(BLAZE)
    plans = []
    for gap in range(min_gap, max_gap + 1):
        try:
            plans.append(choose_plan(run, spawner, here, gap, depth))
        except SkillFailure:
            continue
    if not plans:
        raise SkillFailure("nether.bunker_site", f"no valid bunker site between gap {min_gap} and {max_gap}")
    in_policy = [pl for pl in plans if pl.spawner_distance <= run.ncfg.bunker_window_gap]
    first = in_policy[0] if in_policy else plans[0]
    if quiet and run.ncfg.prefer_policy_gap:
        return first
    for pl in plans:
        cols = [pl.fight, pl.nook, *(c.offset(0, -1, 0) for c in pl.tunnel), pl.window.offset(0, -1, 0)]
        if all([await covered(run, c) for c in cols]):
            run.data["site_covered"] = True
            return pl
    return first


async def bunker_here(run: NetherRun, spawner: BlockPos, *, depth: int | None) -> BunkerPlan | None:
    """The bunker the player is standing in, when a re-issued call finds one: a plan whose
    fighting cell or nook holds the feet, every wall and roof cell verified solid by looking and
    the window open. None otherwise (the caller chooses and builds a site)."""
    _, pos = await run.position()
    feet = pos.block()
    d = depth if depth is not None else run.ncfg.bunker_tunnel_depth
    approach = heading_toward(pos, spawner.center())
    for gap in range(1, run.ncfg.bunker_max_gap + 1):
        for side in (1, -1):
            plan = bunker_plan(spawner, approach, gap=gap, depth=d, nook_side=side)
            if feet not in (plan.fight, plan.nook) or not plan_ok(run, plan):
                continue
            if await looks_built(run, bunker_structure(plan, sealed=False)):
                run.note(f"standing in a verified bunker (gap {gap}): fighting on")
                return plan
    return None


async def looks_built(run: NetherRun, plan: StructurePlan) -> bool:
    """No solid cell of ``plan`` seen open, at least the roof seen solid, and every opening seen
    open (looking only: nothing is placed or broken). A wall cell hidden from inside (OCCLUDED)
    has a solid block between it and the interior, which closes that line anyway. The cells the
    body occupies count as open."""
    b = GuardedBuilder(run, materials=run.ncfg.building_blocks)
    _, feet, _ = await b.feet()
    body = b.body_at(feet)
    for c in plan.solid:
        st = await b.probe(c)
        if st is False or (st is None and c in plan.roof):
            return False
    for c in plan.open:
        if c not in body and await b.probe(c) is not False:
            return False
    return True


def plan_retreat_point(run: NetherRun, plan: BunkerPlan) -> Vec3:
    """A point out of the spawner's activation radius straight back along the approach."""
    back = int(run.nf.spawner_activation_radius) + 2 - (plan.depth + 2 + plan.gap)
    return plan.frame.at(-max(1, back), 0).feet_center()


async def bunker_site(run: NetherRun, spawner: BlockPos, *, gap: int | None, depth: int | None) -> tuple[BunkerPlan, Vec3]:
    """Back out of the spawner's activation radius (while no blaze is about) and choose the bunker
    plan: the given window gap, else :func:`choose_site` (a covered site preferred). Returns the
    plan and the position out of range (the retreat point)."""
    _, pos = await run.position()
    pos = await step_out_of_range(run, spawner, pos)
    d = depth if depth is not None else run.ncfg.bunker_tunnel_depth
    if gap is not None:
        return choose_plan(run, spawner, pos, gap, d), pos
    return await choose_site(run, spawner, pos, d, min_gap=1, max_gap=run.ncfg.bunker_max_gap), pos


async def _approach(run: NetherRun, p: ApproachParams) -> Outcome:
    await run.require_nether()
    spawner = await locate_spawner(run, p.spawner)
    plan, _ = await bunker_site(run, spawner, gap=p.gap, depth=p.depth)
    guard = SightGuard(run, FightState(weapon=await best_weapon(run)), run.ncfg.approach_peek_ticks, may_swing=True)
    await covered_walk(run, plan.fight.feet_center(), guard, tol=0.6)
    s, pos = await run.position()
    run.add_evidence([s.f3_evidence(f"at the bunker site {plan.fight.x},{plan.fight.y},{plan.fight.z}")])
    run.data.update({"spawner": (spawner.x, spawner.y, spawner.z), "site": (plan.fight.x, plan.fight.y, plan.fight.z), "shield_waits": guard.shield_waits, "sight_breaks": guard.sight_breaks, "approach_route": [(round(p.x, 2), round(p.y, 2), round(p.z, 2)) for p in guard.trail]})
    return run.succeeded(f"at the bunker site, the window {plan.spawner_distance:.0f} blocks from the spawner")


FORTRESS_APPROACH = NetherSkill(
    make_spec(
        NAME_APPROACH,
        "Walk to the spawner bunker site in short legs: shield up, or out of view, before any blaze completes its charge; self-defence swings only",
        ApproachParams,
        2400,
        9600,
        tags=("lava_adjacent", "melee", "combat", "fight_blaze_open"),
        risk=RiskClass.MEDIUM,
        phases=("fortress",),
        preconditions=(IN_NETHER,),
    ),
    _approach,
)


# --- nether.spawner_bunker -------------------------------------------------------------------------------------------


class BunkerParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_rods: int | None = Field(None, ge=1, le=64)
    spawner: tuple[int, int, int] | None = None
    gap: int | None = Field(None, ge=1, le=2)
    depth: int | None = Field(None, ge=0, le=2)
    max_fight_ticks: int | None = Field(None, ge=200)
    leave: bool | None = None


class Bunker:
    """One bunker fight (see the module docstring)."""

    def __init__(self, run: NetherRun, plan: BunkerPlan, target: int) -> None:
        self.run = run
        self.plan = plan
        self.target = target
        self.st = FightState()
        self.exposure = Exposure(run)
        self.guard = SightGuard(run, self.st, may_swing=True)
        self.facing = Facing(plan.frame.forward.yaw, -4.0)
        self.kills = 0
        self.retreats = 0
        self.hides = 0
        self.collections = 0
        self.rods_held = 0
        self.kills_at_collect = 0
        """Kills observed at the last rod collection (the drops still lying out are estimated from
        the kills since then only)."""
        self.last_collect = run.now_tick()
        self.recent_hit: dict[int, tuple[int, int]] = {}

    # -- positions -------------------------------------------------------------------------------
    def stand_point(self) -> Vec3:
        fr = self.plan.frame
        off = self.plan.fight_stand_offset
        c = self.plan.fight
        return Vec3(c.x + 0.5 + fr.forward.dx * off, float(c.y), c.z + 0.5 + fr.forward.dz * off)

    def nook_point(self) -> Vec3:
        n = self.plan.nook
        side = self.plan.frame.right if self.plan.nook_side > 0 else self.plan.frame.right.opposite
        return Vec3(n.x + 0.5 + side.dx * 0.15, float(n.y), n.z + 0.5 + side.dz * 0.15)

    def eye_above_floor(self) -> float:
        return self.run.mc.facts.eye_height_for(self.run.mc.sneak_held)

    async def go(self, point: Vec3, tol: float) -> None:
        """Move inside the verified bunker (walls all round: no edge to guard, so not sneaking)."""
        await lower_shield(self.run, self.st)
        r = await self.run.m.move.walk_to(point, tol, sneak=False, allow_jump=False)
        self.run.keep(r)
        if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
            raise SkillFailure.from_motor(r, partial=bool(self.run.evidence))

    async def to_fight(self) -> None:
        await self.go(self.stand_point(), 0.08)
        if self.st.weapon is not None:
            self.run.keep(await self.run.m.items.select(self.st.weapon, any_variant=True))
        await raise_shield(self.run, self.st, self.facing)

    async def hide(self, ticks: int, *, eat: bool = False, heal_to: float | None = None) -> None:
        """Step into the nook (out of every line through the tunnel) for ``ticks`` (longer to eat or heal)."""
        run = self.run
        self.hides += 1
        await self.go(self.nook_point(), 0.12)
        self.exposure.tracker.reset()
        waited = 0
        limit = max(ticks, 1)
        cap = max(limit, 2400) if (eat or heal_to is not None) else limit
        while waited < cap:
            await run.mc.wait(5)
            waited += 5
            s = await run.snap(F3, HUD, DETECTIONS)
            seen = s.detections_of(BLAZE)
            if seen:
                # a blaze sees into the nook (it should not): shield toward it
                f = s.facing
                if f is not None:
                    await raise_shield(run, self.st, Facing(f.yaw + (seen[0].yaw_offset_deg or 0.0), f.pitch + (seen[0].pitch_offset_deg or 0.0)))
                continue
            await lower_shield(run, self.st)
            if eat and s.hunger is not None and s.hunger < run.risk.pre_fight_min_hunger:
                r = await run.m.items.eat(until_hunger=run.risk.pre_fight_min_hunger, before_fight=True)
                run.keep(r)
                if not r.ok:
                    run.note(f"eat: {r.reason}")
                    eat = False
                continue
            if waited >= limit and (heal_to is None or (s.health is not None and s.health >= heal_to)):
                break
        if self.st.weapon is not None:
            run.keep(await run.m.items.select(self.st.weapon, any_variant=True))

    # -- the fight ----------------------------------------------------------------------------------
    def aim_for(self, snap: Snapshot, d: Detection) -> Facing | None:
        """A facing through the window that meets ``d`` within reach, or None."""
        f = snap.facing
        if f is None or d.yaw_offset_deg is None or d.pitch_offset_deg is None or d.distance_est is None:
            return None
        run = self.run
        reach = run.mc.facts.entity_reach + run.nf.blaze_width / 2.0 - run.ncfg.reach_margin_blocks
        if d.distance_est > reach:
            return None
        fwd = self.plan.frame.forward.yaw
        rel = (f.yaw + d.yaw_offset_deg - fwd + 180.0) % 360.0 - 180.0
        aim = slit_aim(
            rel,
            f.pitch + d.pitch_offset_deg,
            d.distance_est,
            eye_above_floor=self.eye_above_floor(),
            window_distance=self.plan.depth + 1.5 - self.plan.fight_stand_offset,
            target_width=run.nf.blaze_width,
            target_height=run.nf.blaze_height,
        )
        if aim is None:
            return None
        return Facing(fwd + aim[0], aim[1])

    async def fight(self, max_ticks: int) -> None:
        run = self.run
        start = run.now_tick()
        await self.to_fight()
        poll = run.ncfg.fight_poll_ticks
        rod_drop = run.nf.rod_drop_chance
        quiet = 0
        while run.now_tick() - start < max_ticks:
            await run.mc.wait(poll)
            s = await run.snap(F3, HUD, DETECTIONS)
            run.raise_if_dead(s)
            longest = self.exposure.update(s)
            blazes = s.detections_of(BLAZE)
            quiet = 0 if blazes else quiet + poll
            self._count_kills(blazes)
            if blazes and not self.guard.drank:
                self.guard.drank = True
                await self.hide(run.ncfg.hide_ticks)
                await drink_fire_resistance(run)
                await self.to_fight()
                continue
            hp, hunger = s.health, s.hunger
            if hp is not None and hp < run.risk.retreat_health_hp:
                await self.hide(run.ncfg.hide_ticks, eat=True, heal_to=min(run.facts.max_health, run.risk.retreat_health_hp + run.ncfg.heal_margin_hp))
                await self.to_fight()
                continue
            if hunger is not None and hunger < run.facts.regen_min_hunger:
                await self.hide(run.ncfg.hide_ticks, eat=True)
                await self.to_fight()
                continue
            fr_blocks = run.nf.fire_res_blocks_fireball and fire_res_active(s) is True
            charging = sum(1 for b in blazes if "charging" in b.tags)
            shielded = has_shield(s) and self.st.shield_up
            # the research rule: two or more charging (and no potion that stops the fireballs):
            # step aside; without a raised shield, also before any one blaze completes its charge
            if not fr_blocks and (charging >= run.ncfg.hide_when_charging or (not shielded and self.exposure.over(longest))):
                await self.hide(run.ncfg.hide_ticks)
                await self.to_fight()
                continue
            if not has_shield(s):
                run.data["shield_broken"] = True
            aims = [(d, self.aim_for(s, d)) for d in blazes]
            ready = [(d, a) for d, a in aims if a is not None]
            if ready:
                d, aim = min(ready, key=lambda t: t[0].distance_est or 9.0)
                if await swing_facing(run, self.st, aim, d):
                    if d.track_id is not None:
                        _, n = self.recent_hit.get(d.track_id, (0, 0))
                        self.recent_hit[d.track_id] = (run.now_tick(), n + 1)
                await raise_shield(run, self.st, self.facing)
                continue
            if not self.st.shield_up:
                await raise_shield(run, self.st, self.facing)
            due = run.now_tick() - self.last_collect >= run.ncfg.rod_collect_every_ticks
            # rods likely lying out: from the kills since the last collection only (the earlier
            # ones are in ``rods_held``, an inventory read); one likely rod is worth a quiet trip
            # (items despawn, and a late trip finds them gone)
            pending = (self.kills - self.kills_at_collect) * rod_drop
            if quiet >= run.ncfg.collect_quiet_ticks and (due or pending >= 1.0 or self.rods_held + pending >= self.target):
                await self.collect()
                if self.rods_held >= self.target:
                    return
                await self.to_fight()
        await self.collect()

    def _count_kills(self, blazes: list[Detection]) -> None:
        """An estimate for scheduling rod trips only (never credited): a blaze that took the swings
        a kill needs (fact health / axe damage) and is gone from view right after the last one."""
        now = self.run.now_tick()
        need = self.run.nf.swings_to_kill(self.run.nf.blaze_health, self.st.weapon)
        visible = {b.track_id for b in blazes if b.track_id is not None}
        for tid, (t, n) in list(self.recent_hit.items()):
            if tid not in visible and now - t <= 30 and n >= need:
                self.kills += 1
                del self.recent_hit[tid]
            elif now - t > 400:
                del self.recent_hit[tid]

    async def collect(self) -> None:
        """Open the tunnel floor, fetch the rods in view one at a time, come back, close it again.

        The trip ends the moment a blaze is in view or the player is hurt (back inside, the floor
        closed again); nothing here ends the fight."""
        run = self.run
        self.last_collect = run.now_tick()
        await lower_shield(run, self.st)
        b = Builder(run, materials=run.ncfg.building_blocks)
        opened: list[BlockPos] = []
        fr = self.plan.frame
        path = [fr.at(i, 0).feet_center() for i in range(1, self.plan.depth + 3)]
        try:
            for cell in self.plan.steps:
                if await b.probe(cell) is True:
                    await b.clear(cell)
                    opened.append(cell)
            for _ in range(run.ncfg.max_rod_trips):
                rod = await self._rod_in_view()
                if rod is None:
                    break
                ok = True
                for wp in path:
                    r = await run.m.move.walk_to(wp, 0.4, sneak=True, allow_jump=False)
                    run.keep(r)
                    if not r.ok:
                        ok = False
                        break
                if not ok or await self._threat():
                    break
                r = await run.m.move.walk_to(rod, 0.5, sneak=True, allow_jump=False)
                run.keep(r)
                await run.mc.wait(3)
                if not r.ok or await self._threat():
                    break
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"collect: {f.reason}")
        for wp in reversed([*path[:-1], self.plan.fight.feet_center()]):
            r = await run.m.move.walk_to(wp, 0.3, sneak=True, allow_jump=False)
            run.keep(r)
        s = await run.snap(F3)
        run.raise_if_dead(s)
        if s.position is None or s.position.block() != self.plan.fight:
            r = await run.m.move.walk_to(self.plan.fight.feet_center(), 0.2, sneak=True, allow_jump=False)
            run.keep(r)
        for cell in reversed(opened):
            try:
                await b.place(cell, stands=[self.plan.fight, self.plan.nook])
            except SkillFailure as f:
                if f.reason == "core.death":
                    raise
                run.note(f"reclose {cell}: {f.reason}")
        self.collections += 1
        self.kills_at_collect = self.kills
        n = await self.rods_now()
        if n is not None:
            self.rods_held = n
        run.publish(FightProgress(skill=run.name, mob="blaze", kills_observed=self.kills, swings=self.st.swings, hides=self.hides, drops_held=self.rods_held))

    async def _threat(self) -> bool:
        s = await self.run.snap(DETECTIONS, HUD)
        self.run.raise_if_dead(s)
        return bool(s.detections_of(BLAZE)) or (s.health is not None and s.health < self.run.risk.retreat_health_hp)

    async def _rod_in_view(self) -> Vec3 | None:
        """The nearest rod on the ground seen from the window line (looking out and down)."""
        run = self.run
        fwd = self.plan.frame.forward.yaw
        best: tuple[float, Vec3] | None = None
        for dyaw in (0.0, -35.0, 35.0):
            r = await run.m.aim.look_to(Facing(fwd + dyaw, 25.0), tol_deg=4.0, stepping=False)
            run.keep(r)
            s = await run.snap(F3, DETECTIONS)
            if s.detections_of(BLAZE):
                return None
            for d in s.detections_of(ROD_ITEM_DET):
                p = estimate_position(run.mc, s, d)
                if p is None or s.position is None:
                    continue
                dist = p.horizontal_distance(s.position)
                if dist <= run.ncfg.collect_radius_blocks and (best is None or dist < best[0]):
                    best = (dist, p)
        return None if best is None else best[1]

    async def rods_now(self) -> int | None:
        """Rods carried: a full inventory read (rods picked up into the main inventory count);
        the hotbar count when the read fails (None: unknown)."""
        try:
            return (await read_inventory(self.run)).get((BLAZE_ROD, None), 0)
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            self.run.note(f"rod count: {f.reason}")
        s = await self.run.snap(HUD)
        return s.hotbar_count(BLAZE_ROD)


async def open_back(run: NetherRun, plan: BunkerPlan) -> None:
    """Break the back wall of the fighting cell (feet, then head level: never underfoot or
    overhead), the way out on the side away from the spawner."""
    b = GuardedBuilder(run, materials=run.ncfg.building_blocks)
    for cell in (plan.frame.at(-1, 0, 0), plan.frame.at(-1, 0, 1)):
        if await b.probe(cell, refresh=True) is True:
            await b.clear(cell)


def exit_route(run: NetherRun, plan: BunkerPlan, trail: list[Vec3]) -> list[Vec3]:
    """The covered route out of the bunker: the approach walked in (the guard's trail), reversed
    and thinned to leg-length waypoints, from the tunnel mouth back to where the walk began; a
    bunker resumed without a recorded walk leaves straight back along the approach axis to a
    point out of the spawner's activation radius."""
    mouth = plan.frame.at(-1, 0).feet_center()
    if len(trail) >= 2:
        back = [p for p in reversed(trail) if p.block() not in (plan.fight, plan.nook)]
        return thin_route([mouth, *back], 2.5)
    return [mouth, plan_retreat_point(run, plan)]


async def step_out_of_range(run: NetherRun, spawner: BlockPos, pos: Vec3) -> Vec3:
    """While no blaze is about, back out of the spawner's activation radius (fact) before planning:
    a spawner only counts down while a player is in range, so the first wave is not spawned
    while the site is surveyed. Returns the position afterwards."""
    s = await run.snap(F3, DETECTIONS)
    radius = run.nf.spawner_activation_radius
    c = spawner.center()
    if s.detections_of(BLAZE) or pos.distance(c) > radius:
        return pos
    d = pos.horizontal_distance(c) or 1.0
    k = (radius + 1.5) / d
    goal = Vec3(c.x + (pos.x - c.x) * k, pos.y, c.z + (pos.z - c.z) * k)
    r = await run.m.move.walk_to(goal, 0.6)
    run.keep(r)
    s, pos = await run.position()
    run.data["stepped_out_of_range"] = pos.distance(c) > radius
    return pos


BUILD_FATAL = frozenset({"core.death", "survival.not_enough_blocks", "survival.lava_in_plan", "nether.bunker_incomplete", "motor.lava_exposed", "motor.f3_unreadable"})


async def build_bunker(run: NetherRun, fight: Bunker, *, retreat_to: Vec3, attempts: int = 4) -> int:
    """Walk to the site and build, never under fire: the walk holds and fights while a blaze is
    in view (:meth:`SightGuard.engage`), and before every placement the same hold runs if a blaze
    has come into view. Health under the risk policy's retreat threshold sends the player back to
    ``retreat_to`` (out of the spawner's activation radius) to eat and heal before the next
    attempt. Returns the blocks placed."""
    plan = fight.plan
    last: SkillFailure | None = None
    g = fight.guard

    async def hook() -> None:
        if await g.low_health():
            raise SkillFailure("nether.health_low", "health under the retreat threshold while building", partial=bool(run.evidence))
        await g.check()

    for _ in range(attempts):
        try:
            await covered_walk(run, plan.fight.feet_center(), g, tol=0.3, engage_first=run.ncfg.engage_on_approach)
            pb = PlanBuilder(run, bunker_structure(plan, sealed=run.ncfg.seal_window_while_building), materials=run.ncfg.building_blocks, before_step=hook)
            res = await pb.build()
            if not res.verified:
                raise SkillFailure("nether.bunker_incomplete", f"leaks {res.leaks[:3]}, unverified {res.unverified[:3]}", partial=bool(run.evidence))
            if run.ncfg.seal_window_while_building and not await open_window(run, plan, materials=run.ncfg.building_blocks, before_step=hook):
                raise SkillFailure("nether.bunker_incomplete", f"the window {plan.window} could not be opened", partial=bool(run.evidence))
            return res.placed
        except SkillFailure as f:
            last = f
            if f.reason in BUILD_FATAL:
                raise
            run.note(f"build: {f.reason}")
            if f.reason == "nether.health_low":
                fight.retreats += 1
                await retreat_and_recover(run, g, retreat_to, heal_to=min(run.facts.max_health, run.risk.retreat_health_hp + run.ncfg.heal_margin_hp), face_yaw=plan.frame.forward.yaw)
            else:
                await g.check()
    raise last or SkillFailure("nether.bunker_incomplete", "the bunker could not be built", partial=bool(run.evidence))


async def _bunker(run: NetherRun, p: BunkerParams) -> Outcome:
    await run.require_nether()
    target = p.target_rods or run.ncfg.rod_target
    counts = await read_inventory(run)
    have = counts.get((BLAZE_ROD, None), 0)
    if have >= target:
        return run.succeeded(f"already holding {have} rods")
    spawner = await locate_spawner(run, p.spawner)
    resumed = await bunker_here(run, spawner, depth=p.depth)
    if resumed is not None:
        plan, pos = resumed, plan_retreat_point(run, resumed)
    else:
        plan, pos = await bunker_site(run, spawner, gap=p.gap, depth=p.depth)
    run.data["resumed"] = resumed is not None
    run.data.update({"spawner": (spawner.x, spawner.y, spawner.z), "gap": plan.gap, "fight_cell": (plan.fight.x, plan.fight.y, plan.fight.z), "nook": (plan.nook.x, plan.nook.y, plan.nook.z), "window": (plan.window.x, plan.window.y, plan.window.z)})
    fight = Bunker(run, plan, target)
    fight.st.weapon = await best_weapon(run)
    if fight.st.weapon is None:
        run.note("no axe: blazes are not attacked")
    # 1. approach and build (a re-issued call standing in its verified bunker fights on)
    placed = 0 if resumed is not None else await build_bunker(run, fight, retreat_to=pos)
    s = await run.snap(F3)
    run.add_evidence([s.f3_evidence(f"bunker built: {placed} blocks placed, window {plan.window.x},{plan.window.y},{plan.window.z}")])
    run.publish(
        BunkerBuilt(
            skill=run.name,
            dimension=Dimension.NETHER.value,
            spawner=(spawner.x, spawner.y, spawner.z),
            fight_cell=(plan.fight.x, plan.fight.y, plan.fight.z),
            nook=(plan.nook.x, plan.nook.y, plan.nook.z),
            window=(plan.window.x, plan.window.y, plan.window.z),
            doorway_width_blocks=1,
            doorway_height_blocks=1.0,
            spawner_distance_blocks=plan.spawner_distance,
            placed=placed,
            verified_tick=run.now_tick(),
        )
    )
    # 2. fight
    try:
        await fight.fight(max(200, min(p.max_fight_ticks or run.ncfg.max_fight_ticks, run.budget_left() - run.ncfg.fight_reserve_ticks)))
    finally:
        await lower_shield(run, fight.st)
    run.data.update({"kills_observed": fight.kills, "swings": fight.st.swings, "hides": fight.hides, "collections": fight.collections, "retreats": fight.retreats})
    counts = await read_inventory(run)
    rods = counts.get((BLAZE_ROD, None), 0)
    run.data["rods"] = rods
    leave = p.leave if p.leave is not None else run.ncfg.leave_after_bunker
    route = exit_route(run, plan, fight.guard.trail)
    run.data["exit_route"] = [(round(q.x, 2), round(q.y, 2), round(q.z, 2)) for q in route]
    if leave:
        out_guard = SightGuard(run, fight.st, may_swing=True)
        try:
            await open_back(run, plan)
            await walk_route_covered(run, route, out_guard, tol=2.0)
            run.publish(BunkerLeft(skill=run.name, dimension=Dimension.NETHER.value, fight_cell=(plan.fight.x, plan.fight.y, plan.fight.z), route=tuple((q.x, q.y, q.z) for q in route)))
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"leave: {f.reason}")
    if rods >= target:
        return run.succeeded(f"{rods} rods held (target {target}); {fight.kills} kills observed")
    raise SkillFailure("nether.rods_short", f"{rods}/{target} rods after {fight.kills} observed kills", partial=True)


SPAWNER_BUNKER = NetherSkill(
    make_spec(
        NAME_BUNKER,
        "Blaze rods from a window bunker beside the spawner: shield, full-cooldown axe swings, hide before a charge completes",
        BunkerParams,
        24_000,
        48_000,
        tags=("melee", "combat", "fight_blaze_open", "lava_adjacent"),
        risk=RiskClass.HIGH,
        phases=("fortress",),
        preconditions=(IN_NETHER,),
        milestones=("fortress.bunker_built", "fortress.rods_7", "fortress.rods_8"),
    ),
    _bunker,
)

__all__ = [
    "BANK_AT_PORTAL",
    "Bunker",
    "Exposure",
    "FORTRESS_APPROACH",
    "SPAWNER_BUNKER",
    "SightGuard",
    "build_bunker",
    "bunker_here",
    "bunker_site",
    "shield_facing",
    "step_out_of_range",
    "exit_route",
    "thin_route",
    "walk_route_covered",
    "choose_plan",
    "covered_walk",
    "drink_fire_resistance",
    "locate_spawner",
    "retreat_and_recover",
    "shield_wait",
]
