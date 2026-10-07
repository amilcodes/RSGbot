"""``nether.booth_barter`` (V12): bartering from a roofed cell with one head-height window.

The booth is the research team's synthesis (untested in the real game, fact
``booth.barter_throughput`` conservative until V12): a 2-high, roofed cell of two columns
(:func:`~rsg.skills.nether.geometry.two_cell_plan`, ``opening="window"``) built from
non-netherrack blocks near three or more adult piglins, the window toward the group.

Procedure:

1. gold armour verified worn (an inventory read of the armour slots), else nothing is done;
2. the piglins are found by turning round; the window faces the adults' mean bearing (else the
   next cardinal heading toward them);
3. the site is checked first (:func:`site_safe`): the floor under both columns and an apron
   ``booth_apron_blocks`` out in front of the window, three wide, must be seen solid with no
   lava (thrown items land there; an item over lava or a ledge is lost); no safe heading is
   ``nether.booth_site``. The booth is built and verified (every wall and roof cell seen solid,
   the window seen open);
4. batches: gold blocks are converted to ingots when the ingots run low (2x2 grid), ``batch``
   ingots are dropped one at a time through the window (hotbar count verified), then the
   player waits the examine time (fact ``barter.examine_seconds``) plus a margin while watching
   for the "admiring" subtitle and piglin aggro;
5. collection: the sill under the window is broken (only with no piglin on the crosshair line,
   so the attack press can never hit one), the player walks out wearing gold, collects what was
   thrown, walks back in and closes the sill again; every ``collect_every_ingots`` and at the end;
6. after every batch the pearl items in view outside the window are counted (each stack at least
   one pearl): when the pearls known plus that lower bound reach the target, the player collects
   at once; the exact count is the inventory read after each collection. The skill stops at the
   target or when the gold is gone (``nether.gold_exhausted``, which also feeds the
   ``nether.bastion_gold`` signal).

Never: an attack aimed at a piglin, a chest opened or broken, a gold block broken. A piglin seen
aggro closes the window (one block) and waits out the anger (fact ``piglin.anger_seconds``).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.evidence import EvidenceKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, wrap_degrees, yaw_to
from rsg.motor.geometry import Heading
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.common import collect_items, read_inventory

from .base import DETECTIONS, F3, HUD, IN_NETHER, SUBTITLES, NetherRun, NetherSkill, make_spec
from .cells import GuardedBuilder, PlanBuilder
from .events import BarterProgress, BoothBuilt
from .geometry import StructurePlan, two_cell_plan
from .reading import TAG_ADMIRING, TAG_AGGRO, is_piglin, piglin_group

NAME = "nether.booth_barter"
GOLD_INGOT = "minecraft:gold_ingot"
GOLD_BLOCK = "minecraft:gold_block"
PEARL = "minecraft:ender_pearl"
GOLD_ARMOUR = ("minecraft:golden_boots", "minecraft:golden_helmet", "minecraft:golden_chestplate", "minecraft:golden_leggings")
ADMIRING_SUBTITLE = "subtitles.entity.piglin.admiring_item"
PEARL_ITEM_DET = "item.minecraft.ender_pearl"


class BoothParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_pearls: int | None = Field(None, ge=1, le=64)
    batch: int | None = Field(None, ge=1, le=16)
    max_ingots: int | None = Field(None, ge=1, le=2304)
    min_piglins: int | None = Field(None, ge=1, le=16)


async def gold_worn(run: NetherRun) -> tuple[bool, dict]:
    """(a gold armour piece is in an armour slot, the inventory read's data). Evidence: INVENTORY_READ."""
    r = run.require(await run.m.gui.read_full_inventory())
    worn = [w for w in r.data.get("worn", ()) if w in GOLD_ARMOUR]
    return bool(worn), r.data


async def find_piglins(run: NetherRun, max_distance: float) -> tuple[list, float | None, float | None]:
    """Turn round in 45-degree steps; adult piglins seen (by track), their mean bearing and median distance."""
    s, _ = await run.position()
    base = s.facing.yaw if s.facing is not None else 0.0
    seen: dict[object, object] = {}
    for k in range(8):
        r = await run.m.aim.look_to(Facing(base + 45.0 * k, 5.0), tol_deg=4.0, stepping=False)
        run.keep(r)
        s = await run.snap(F3, DETECTIONS)
        for d in s.detections or ():
            if is_piglin(d):
                key = d.track_id if d.track_id is not None else (round((d.world_yaw or 0.0) / 10.0), round((d.distance_est or 0.0) / 2.0))
                seen[key] = d
    g = piglin_group(seen.values(), max_distance=max_distance)  # type: ignore[arg-type]
    if g.adults:
        run.add_evidence([s.detection_evidence(f"{len(g.adults)} adult piglins, {len(g.babies)} babies near the booth site")])
    return list(g.adults), g.bearing_yaw, g.distance


def apron_cells(plan: StructurePlan, depth: int) -> tuple[list[BlockPos], list[BlockPos]]:
    """(floor cells that must be solid, landing cells that must hold no lava) for a booth plan:
    the floor under both columns and ``depth`` cells out in front of the window, three wide, and
    the cells above that apron floor where thrown items land."""
    fr = plan.frame
    floor = [c.offset(0, -1, 0) for c in plan.stands]
    landing: list[BlockPos] = []
    for f in range(1, depth + 1):
        for r in (-1, 0, 1):
            floor.append(fr.at(f, r, -1))
            if f >= 2:
                landing.append(fr.at(f, r, 0))
    return floor, landing


async def site_safe(run: NetherRun, plan: StructurePlan) -> str | None:
    """None when the booth site is safe to throw items onto (see :func:`apron_cells`), else why
    not. Every cell is looked at (F3 targeted block); an unseen floor cell is not safe."""
    b = GuardedBuilder(run, materials=run.ncfg.booth_blocks)
    floor, landing = apron_cells(plan, run.ncfg.booth_apron_blocks)
    for c in floor:
        st = await b.probe(c)
        if c in b.lava:
            return f"lava in the floor at {c}"
        if st is not True:
            return f"floor {c} {'open' if st is False else 'not seen'}"
    for c in landing:
        await b.probe(c)
        if c in b.lava:
            return f"lava where items land at {c}"
    return None


def site_headings(bearing: float) -> list[Heading]:
    """The cardinal heading toward the group first, then the two beside it (nearer the bearing first)."""
    h = Heading.from_yaw(bearing)
    side = sorted((h.left, h.right), key=lambda c: abs(wrap_degrees(c.yaw - bearing)))
    return [h, *side]


class Booth:
    """One booth session (see the module docstring)."""

    def __init__(self, run: NetherRun, plan: StructurePlan, batch: int) -> None:
        self.run = run
        self.plan = plan
        self.batch = batch
        self.front = plan.frame.origin
        self.forward = plan.frame.forward
        self.sill = plan.frame.at(1, 0, 0)
        self.window = plan.frame.at(1, 0, 1)
        self.dropped = 0
        self.admiring_seen = 0
        self.stalled = 0
        self.since_collect = 0
        self.pearls: int | None = None
        self.collections = 0
        self.stacks_left = 0
        """Pearl stacks still seen outside right after the last collection (not picked up: they
        never count toward the target again)."""

    async def stand_at_window(self) -> None:
        run = self.run
        goal = self.front.feet_center()
        r = await run.m.move.walk_to(goal, 0.15, sneak=True, allow_jump=False)
        run.keep(r)

    async def ingots_ready(self) -> int:
        """Ingots in the hotbar after converting a gold block when they run low. 0: gold gone."""
        run = self.run
        s = await run.snap(HUD)
        n = s.hotbar_count(GOLD_INGOT) or 0
        inv = run.view.inventory
        total = inv.count(GOLD_INGOT) if inv.known else None
        blocks = inv.count(GOLD_BLOCK) if inv.known else None
        if n < self.batch and (total is None or total < self.batch) and blocks:
            r = await run.m.gui.craft(GOLD_INGOT, run.nf.ingots_per_block)
            run.keep(r)
            if not r.ok:
                run.note(f"gold block conversion: {r.reason}")
        r = await run.m.items.select(GOLD_INGOT)
        if not r.ok:
            return 0
        run.keep(r)
        s = await run.snap(HUD)
        return s.hotbar_count(GOLD_INGOT) or 0

    async def drop_batch(self, n: int) -> int:
        """Face the window (unsneaked: the item leaves from just under the eye) and drop ``n`` ingots
        one at a time. Returns the ingots that left the hotbar (verified count)."""
        run = self.run
        await run.mc.set_keys(run.mc.keys.model_copy(update={"sneak": False}))
        r = await run.m.aim.look_to(Facing(self.forward.yaw, run.ncfg.booth_throw_pitch_deg), tol_deg=1.5, stepping=False)
        run.keep(r)
        s = await run.snap(HUD, F3)
        before = s.hotbar_count(GOLD_INGOT)
        if s.held_item() != GOLD_INGOT or before is None:
            return 0
        for _ in range(n):
            await run.mc.ensure_running()
            await run.ctx.body.drop(False)
            await run.mc.wait(2)
        s = await run.snap(HUD)
        after = s.hotbar_count(GOLD_INGOT)
        if after is None:
            return 0
        gone = max(0, before - after)
        if gone:
            run.add_evidence([s.hud_evidence(f"dropped {gone} gold ingots through the window: {before} -> {after}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)])
        return gone

    async def pearls_in_view(self) -> int:
        """Pearl item stacks seen outside the window (a lower bound of one pearl each)."""
        run = self.run
        r = await run.m.aim.look_to(Facing(self.forward.yaw, 30.0), tol_deg=4.0, stepping=False)
        run.keep(r)
        s = await run.snap(DETECTIONS)
        return len(s.detections_of(PEARL_ITEM_DET))

    async def watch(self, ticks: int) -> tuple[int, bool]:
        """Wait ``ticks`` watching the piglins: (admiring cues seen, a piglin turned aggro)."""
        run = self.run
        waited = 0
        cues = 0
        while waited < ticks:
            step = min(10, ticks - waited)
            await run.mc.wait(step)
            waited += step
            s = await run.snap(DETECTIONS, SUBTITLES)
            run.raise_if_dead(s)
            for d in s.detections or ():
                if is_piglin(d) and TAG_AGGRO in d.tags:
                    return cues, True
                if is_piglin(d) and TAG_ADMIRING in d.tags:
                    cues = max(cues, 1)
            if s.subtitle(ADMIRING_SUBTITLE) is not None:
                cues += 1
        return cues, False

    async def calm_down(self) -> None:
        """A piglin turned hostile: close the window with one block, wait out the anger, reopen."""
        run = self.run
        b = Builder(run, materials=run.ncfg.booth_blocks)
        await self.place_back(b, self.window)
        await run.mc.wait(run.nf.anger_ticks)
        await self.safe_break(b, self.window)

    async def safe_break(self, b: Builder, cell: BlockPos) -> None:
        """Break a booth block only when no piglin stands on the line to the block within the
        player's attack reach (fact) plus a margin, beyond the block too: the attack press goes to the first thing on the
        crosshair line, and the press held for the break can reach a piglin pressed against the
        far side the moment the block goes (measured: booth_barter_site seed 1, a piglin hit and
        the player killed)."""
        run = self.run
        for _ in range(30):
            s = await run.snap(F3, DETECTIONS)
            pos = s.position
            if pos is None:
                run.raise_if_dead(s)
                raise SkillFailure("motor.f3_unreadable", "position unknown")
            eye = run.mc.eye(pos)
            c = cell.center()
            dist = eye.distance(c)
            bearing = yaw_to(eye, c)
            blocking = []
            for d in s.detections or ():
                if not is_piglin(d) or d.world_yaw is None:
                    continue
                inside = d.distance_est is None or d.distance_est <= max(dist, run.mc.facts.entity_reach) + 0.5
                if inside and abs(wrap_degrees(d.world_yaw - bearing)) <= 25.0:
                    blocking.append(d)
            if not blocking:
                break
            await run.mc.wait(10)
        else:
            raise SkillFailure("nether.piglin_near", "a piglin stays on the line to the booth block; it is not broken")
        if await b.probe(cell) is True:
            await b.clear(cell)

    async def go_inside(self) -> bool:
        """Walk back into the booth's front column (a piglin in the doorway: wait and retry)."""
        run = self.run
        outside = self.plan.frame.at(2, 0).feet_center()
        door = self.sill.feet_center()
        for _ in range(10):
            s = await run.snap(F3)
            run.raise_if_dead(s)
            if s.position is not None and s.position.block() in self.plan.stands:
                return True
            # no path finding in the walk primitive: line up in front of the doorway first
            for goal, tol in ((outside, 0.3), (door, 0.25), (self.front.feet_center(), 0.2)):
                if s.position is not None and s.position.block() in (self.sill, *self.plan.stands) and goal is outside:
                    continue
                r = await run.m.move.walk_to(goal, tol, sneak=True, allow_jump=False)
                run.keep(r)
                if not r.ok:
                    break
            s = await run.snap(F3)
            if s.position is not None and s.position.block() in self.plan.stands:
                return True
            await run.mc.wait(10)
        return False

    async def piglin_inside(self) -> bool:
        """A piglin is seen within the booth's two columns (closer than the walls around the player)."""
        run = self.run
        base = (await run.snap(F3)).facing
        yaw0 = base.yaw if base is not None else self.forward.yaw
        for k in range(4):
            r = await run.m.aim.look_to(Facing(yaw0 + 90.0 * k, 35.0), tol_deg=5.0, stepping=False)
            run.keep(r)
            s = await run.snap(DETECTIONS)
            if any(is_piglin(d) and (d.distance_est is None or d.distance_est <= 1.6) for d in s.detections or ()):
                return True
        return False

    async def place_back(self, b: Builder, cell: BlockPos) -> bool:
        """Put a booth block back (a piglin standing in the cell blocks it: wait and retry)."""
        run = self.run
        last = ""
        for _ in range(12):
            try:
                await b.place(cell, stands=self.plan.stands)
                return True
            except SkillFailure as f:
                last = f"{f.reason} {f.detail}"[:160]
                if f.reason == "core.death":
                    raise
                if f.reason not in ("survival.cell_unplaceable", "motor.place_unverified", "motor.place_blocked_by_player"):
                    run.note(f"reclose {cell}: {f.reason}")
                    return False
            await run.mc.wait(20)
            b.cells.forget(cell)
        run.note(f"reclose {cell}: still blocked ({last})")
        return False

    async def collect(self) -> None:
        """Open the sill, walk out, collect the thrown items, walk back in, close the sill."""
        run = self.run
        b = Builder(run, materials=run.ncfg.booth_blocks)
        await self.stand_at_window()
        try:
            await self.safe_break(b, self.sill)
            out = self.plan.frame.at(2, 0)
            await collect_items(run, out.feet_center(), radius=run.ncfg.collect_radius_blocks, rounds=8)
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"collect: {f.reason}")
        closed = False
        for _ in range(6):
            if not await self.go_inside():
                run.note("could not get back into the booth (a piglin in the doorway?)")
                break
            if not await self.piglin_inside():
                closed = await self.place_back(b, self.sill)
                break
            # a piglin wandered in while the doorway was open: step out and let it leave
            r = await run.m.move.walk_to(self.plan.frame.at(3, 0).feet_center(), 0.4, sneak=True, allow_jump=False)
            run.keep(r)
            await run.mc.wait(60)
        if not closed:
            run.note("booth left open")
        self.collections += 1
        self.since_collect = 0
        counts = await read_inventory(run)
        self.pearls = counts.get((PEARL, None), 0)
        self.stacks_left = await self.pearls_in_view()


async def _booth(run: NetherRun, p: BoothParams) -> Outcome:
    await run.require_nether()
    run.data["start_tick"] = run.now_tick()
    target = p.target_pearls or run.ncfg.pearl_target
    batch = p.batch or run.ncfg.batch_ingots
    worn, inv = await gold_worn(run)
    if not worn:
        raise SkillFailure("nether.no_gold_armour", "no gold armour piece in the armour slots: piglins would attack")
    counts = await read_inventory(run)
    pearls0 = counts.get((PEARL, None), 0)
    gold0 = counts.get((GOLD_INGOT, None), 0) + counts.get((GOLD_BLOCK, None), 0) * run.nf.ingots_per_block
    run.data.update({"pearls_start": pearls0, "gold_start_ingots": gold0})
    if pearls0 >= target:
        return run.succeeded(f"already holding {pearls0} pearls")
    if gold0 <= 0:
        raise SkillFailure("nether.gold_exhausted", "no gold ingots or blocks carried")
    adults, bearing, dist = await find_piglins(run, run.ncfg.booth_max_piglin_distance)
    need = p.min_piglins or run.ncfg.booth_min_piglins
    run.data.update({"piglins_seen": len(adults), "group_bearing": bearing, "group_distance": dist})
    if len(adults) < need or bearing is None:
        raise SkillFailure("nether.too_few_piglins", f"{len(adults)} adult piglins within {run.ncfg.booth_max_piglin_distance:g} blocks (need {need})", partial=bool(run.evidence))
    s, pos = await run.position()
    here = pos.block()
    plan: StructurePlan | None = None
    why: list[str] = []
    for h in site_headings(bearing):
        # the floor is checked by looking (site_safe) before anything is built; it is not added
        # to the plan's cells (measured: listing it slowed the build enough on booth_barter_site
        # seed 2 for the group to wander off: stalled both attempts)
        cand = two_cell_plan(here, h, "back", "window")
        reason = await site_safe(run, cand)
        if reason is None:
            plan = cand
            break
        why.append(f"{h.name.lower()}: {reason}")
    if plan is None:
        raise SkillFailure("nether.booth_site", "; ".join(why), partial=bool(run.evidence))
    run.data["booth_heading"] = plan.frame.forward.name.lower()
    builder = PlanBuilder(run, plan, materials=run.ncfg.booth_blocks)
    res = await builder.build()
    if not res.verified:
        raise SkillFailure("nether.booth_incomplete", f"leaks {res.leaks[:3]}, unverified {res.unverified[:3]}", partial=bool(run.evidence))
    s = await run.snap(F3)
    run.add_evidence([s.f3_evidence(f"booth built at {here.x},{here.y},{here.z}, window {plan.frame.at(1, 0, 1)}")])
    w = plan.frame.at(1, 0, 1)
    run.publish(BoothBuilt(skill=run.name, dimension=Dimension.NETHER.value, cell=(here.x, here.y, here.z), nook=(plan.stands[1].x, plan.stands[1].y, plan.stands[1].z), window=(w.x, w.y, w.z), placed=res.placed))
    booth = Booth(run, plan, batch)
    booth.pearls = pearls0
    max_ingots = p.max_ingots or 10_000
    wait_ticks = run.nf.examine_ticks + run.ncfg.batch_wait_margin_ticks
    exhausted = False
    await booth.stand_at_window()
    while booth.dropped < max_ingots:
        have = await booth.ingots_ready()
        if have <= 0:
            exhausted = True
            break
        gone = await booth.drop_batch(min(batch, have, max_ingots - booth.dropped))
        if gone <= 0:
            raise SkillFailure("motor.use_unverified", "no ingot left the hotbar", partial=bool(run.evidence))
        booth.dropped += gone
        booth.since_collect += gone
        cues, angry = await booth.watch(wait_ticks)
        booth.admiring_seen += cues
        booth.stalled = 0 if cues else booth.stalled + 1
        run.publish(BarterProgress(skill=run.name, ingots_dropped=gone, ingots_total=booth.dropped, admiring_seen=booth.admiring_seen, pearls_known=booth.pearls, gold_left=None))
        if angry:
            run.note("a piglin turned hostile: window closed for the anger time")
            await booth.calm_down()
            await booth.stand_at_window()
        if booth.stalled >= run.ncfg.stalled_batches:
            await booth.collect()
            if booth.pearls is not None and booth.pearls >= target:
                break
            raise SkillFailure("nether.barter_stalled", f"{booth.stalled} batches without a piglin picking up", partial=True)
        # count after each batch: the stacks thrown out (a lower bound) can already make the target
        seen = max(0, await booth.pearls_in_view() - booth.stacks_left)
        run.data["pearl_stacks_seen"] = seen
        if seen and booth.pearls is not None and booth.pearls + seen >= target:
            await booth.collect()
            if booth.pearls is not None and booth.pearls >= target:
                break
            await booth.stand_at_window()
            continue
        if booth.since_collect >= run.ncfg.collect_every_ingots:
            await booth.collect()
            if booth.pearls is not None and booth.pearls >= target:
                break
            await booth.stand_at_window()
    await run.mc.wait(wait_ticks)
    await booth.collect()
    counts = await read_inventory(run)
    pearls = counts.get((PEARL, None), 0)
    gold_left = counts.get((GOLD_INGOT, None), 0) + counts.get((GOLD_BLOCK, None), 0) * run.nf.ingots_per_block
    run.data.update({"pearls": pearls, "ingots_dropped": booth.dropped, "admiring_seen": booth.admiring_seen, "collections": booth.collections, "gold_left_ingots": gold_left, "ticks": run.ctx.ticks_used(run.data.get("start_tick", run.now_tick()))})
    run.publish(BarterProgress(skill=run.name, ingots_dropped=0, ingots_total=booth.dropped, admiring_seen=booth.admiring_seen, pearls_known=pearls, gold_left=gold_left, exhausted=gold_left <= 0 and pearls < target))
    if pearls >= target:
        return run.succeeded(f"{pearls} pearls after {booth.dropped} ingots")
    if exhausted or gold_left <= 0:
        raise SkillFailure("nether.gold_exhausted", f"{pearls}/{target} pearls when the gold ran out ({booth.dropped} ingots)", partial=True)
    raise SkillFailure("core.partial_progress", f"{pearls}/{target} pearls after {booth.dropped} ingots", partial=True)


BOOTH_BARTER = NetherSkill(
    make_spec(
        NAME,
        "Barter from a roofed cobblestone booth with one head-height window: small ingot batches, collect wearing gold",
        BoothParams,
        12_000,
        36_000,
        tags=("barter", "approach_piglins"),
        risk=RiskClass.MEDIUM,
        phases=("pearls",),
        preconditions=(IN_NETHER,),
        milestones=("pearls.booth_built", "pearls.pearls_12", "pearls.pearls_14", "pearls.pearls_16", "pearls.fire_resistance"),
    ),
    _booth,
)

__all__ = ["BOOTH_BARTER", "Booth", "BoothParams", "apron_cells", "find_piglins", "gold_worn", "site_headings", "site_safe"]

