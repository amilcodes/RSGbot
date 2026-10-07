"""Gold: ``nether.gold_boots`` and the gold-block mining shared with the bastion skills.

``nether.gold_boots``: one gold armour piece keeps adult piglins neutral (fact
``piglin.gold_armour_neutral``), so boots come before any piglin is approached
(``gate.piglin.gold_before_view``). The ingots come from, in order: ingots carried, gold
blocks (2x2 grid, fact ``recipe.gold_ingot_from_gold_block``), nuggets carried, and nether gold
ore mined at least ``piglin.gold_anger_radius`` blocks from every piglin in view (mining it
angers piglins within that radius, sight or not; fact ``nether_gold_ore.mining_angers_piglins``).
Nuggets and boots need a 3x3 grid: a carried crafting table is placed, used and taken back
(one is crafted from planks or stems when none is carried). The boots are equipped and the
armour slot is read back from the inventory screen (the evidence).

:func:`mine_gold_cell` is the single place where a gold-type block is broken: it refuses while
a piglin is in view within the anger radius (the gate's rule, enforced in code) and breaks with
``allow_guarded`` only after that check.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.observation import Detection, ScreenType
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Facing
from rsg.motor.geometry import Heading, feet_block
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.common import collect_items, read_inventory

from .base import DETECTIONS, F3, IN_NETHER, NetherRun, NetherSkill, make_spec
from .events import GoldMined
from .reading import piglins_within

NAME = "nether.gold_boots"
GOLD_INGOT = "minecraft:gold_ingot"
GOLD_BLOCK = "minecraft:gold_block"
GOLD_NUGGET = "minecraft:gold_nugget"
GOLD_ORE = "minecraft:nether_gold_ore"
GOLD_ORE_DET = "block.minecraft.nether_gold_ore"
BOOTS = "minecraft:golden_boots"
TABLE = "minecraft:crafting_table"
GOLD_ARMOUR = ("minecraft:golden_boots", "minecraft:golden_helmet", "minecraft:golden_chestplate", "minecraft:golden_leggings")
PLANK_SOURCES = ("minecraft:crimson_planks", "minecraft:warped_planks", "minecraft:oak_planks", "minecraft:spruce_planks", "minecraft:birch_planks")
STEMS = {"minecraft:crimson_stem": "minecraft:crimson_planks", "minecraft:warped_stem": "minecraft:warped_planks"}


async def piglin_clear(run: NetherRun) -> list[Detection] | None:
    """Piglins in view within the gold-anger radius (None: the detection channel is unknown)."""
    s = await run.snap(DETECTIONS)
    return piglins_within(s.detections, run.nf.gold_anger_radius)


class PiglinSweep:
    """The full look-round that must precede every gold break.

    Breaking a gold-type block angers piglins within the radius whether they see it or not, and
    while mining the camera faces the gold: a piglin behind the player is never in that view. So
    a break needs a full turn (:func:`piglins_around`) that showed no piglin within the radius,
    taken at most ``piglin_sweep_ticks`` ago and since the last walk (:meth:`invalidate`). A turn
    that shows one raises ``nether.piglin_near``; an unreadable detection channel raises
    ``nether.perception_unknown``."""

    def __init__(self, run: NetherRun) -> None:
        self.run = run
        self.last_tick: int | None = None
        self.sweeps = 0

    def invalidate(self) -> None:
        """The player moved (or something else made the last turn stale): turn again first."""
        self.last_tick = None

    async def ensure_clear(self) -> None:
        run = self.run
        now = run.now_tick()
        if self.last_tick is not None and now - self.last_tick < run.ncfg.piglin_sweep_ticks:
            return
        near = await piglins_around(run)
        self.sweeps += 1
        if near:
            raise SkillFailure("nether.piglin_near", f"{len(near)} piglins within {run.nf.gold_anger_radius:g} blocks (a full look-round): no gold is broken", partial=bool(run.evidence))
        self.last_tick = run.now_tick()


async def mine_gold_cell(run: NetherRun, cell: BlockPos, *, tool: str | None, sweep: PiglinSweep | None = None) -> bool:
    """Break one gold-type block: only after a fresh full look-round (``sweep``) and a check of
    the current view showed no piglin within the anger radius."""
    if sweep is not None:
        await sweep.ensure_clear()
    near = await piglin_clear(run)
    if near is None:
        raise SkillFailure("nether.perception_unknown", "detections unknown: no gold is broken blind", partial=bool(run.evidence))
    if near:
        raise SkillFailure("nether.piglin_near", f"{len(near)} piglins within {run.nf.gold_anger_radius:g} blocks", partial=bool(run.evidence))
    r = await run.m.blocks.break_target(cell, tool=tool, allow_guarded=True)
    run.keep(r)
    if not r.ok:
        if r.reason in ("core.death", "motor.lava_exposed"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        return False
    return True


SWEEP_PITCHES = (0.0, 55.0)
"""The look-round's two rings: level, and steeply down (a piglin at the foot of a pillar or a
ledge is below a level view)."""


async def piglins_around(run: NetherRun, radius: float | None = None) -> list[Detection]:
    """Turn round (eight looks level, eight looking down) and return the piglins seen within
    ``radius`` (default the gold-anger radius, fact). Fails closed: an unreadable detection
    channel raises ``nether.perception_unknown``."""
    rad = run.nf.gold_anger_radius if radius is None else radius
    s = await run.snap(F3)
    base = s.facing.yaw if s.facing is not None else 0.0
    found: dict[object, Detection] = {}
    for pitch in SWEEP_PITCHES:
        for k in range(8):
            r = await run.m.aim.look_to(Facing(base + 45.0 * k, pitch), tol_deg=4.0, stepping=False)
            run.keep(r)
            s = await run.snap(DETECTIONS)
            near = piglins_within(s.detections, rad)
            if near is None:
                raise SkillFailure("nether.perception_unknown", "detections unknown: no gold is touched blind", partial=bool(run.evidence))
            for d in near:
                found[d.track_id if d.track_id is not None else (pitch, k, d.distance_est)] = d
    if found:
        run.add_evidence([s.detection_evidence(f"{len(found)} piglins within {rad:g} blocks")])
    return list(found.values())


async def locate_block(run: NetherRun, det: Detection, block_id: str) -> BlockPos | None:
    """Turn to a block detection and read its exact cell off the F3 targeted-block line."""
    s = await run.snap(F3)
    f = s.facing
    if f is None or det.yaw_offset_deg is None or det.pitch_offset_deg is None:
        return None
    r = await run.m.aim.look_to(Facing(f.yaw + det.yaw_offset_deg, f.pitch + det.pitch_offset_deg), tol_deg=1.0, stepping=False)
    run.keep(r)
    s = await run.snap(F3)
    if s.targeted_block_id == block_id and s.targeted_block is not None:
        return s.targeted_block
    return None


async def find_blocks(run: NetherRun, det_cls: str, block_id: str, *, pitches: tuple[float, ...] = (20.0, 45.0), limit: int = 12) -> list[BlockPos]:
    """Look round for block detections of ``det_cls`` and return their exact cells (nearest first)."""
    s, pos = await run.position()
    base = s.facing.yaw if s.facing is not None else 0.0
    cells: list[BlockPos] = []
    for pitch in pitches:
        for k in range(8):
            r = await run.m.aim.look_to(Facing(base + 45.0 * k, pitch), tol_deg=4.0, stepping=False)
            run.keep(r)
            s = await run.snap(F3, DETECTIONS)
            for d in sorted(s.detections_of(det_cls), key=lambda d: d.distance_est or 99.0)[:3]:
                cell = await locate_block(run, d, block_id)
                if cell is not None and cell not in cells:
                    cells.append(cell)
                    run.add_evidence([(await run.snap(F3)).f3_evidence(f"{block_id} at {cell.x},{cell.y},{cell.z}")])
            if len(cells) >= limit:
                break
    return sorted(cells, key=lambda c: c.center().distance(pos))


async def best_pickaxe(run: NetherRun) -> str | None:
    return await Builder(run).best_tool()


async def ensure_table(run: NetherRun) -> BlockPos:
    """Place a crafting table beside the player (crafting one from planks or stems if needed)."""
    counts = await read_inventory(run)
    if counts.get((TABLE, None), 0) <= 0:
        planks = sum(counts.get((p, None), 0) for p in PLANK_SOURCES)
        if planks < 4:
            for stem, plank in STEMS.items():
                if counts.get((stem, None), 0) > 0:
                    run.keep(await run.m.gui.craft(plank, 4))
                    break
        r = await run.m.gui.craft(TABLE, 1)
        run.keep(r)
        if not r.ok:
            raise SkillFailure("nether.no_crafting_table", "no crafting table carried and none could be crafted (planks or stems)", partial=bool(run.evidence))
    b = Builder(run, materials=(TABLE,))
    s, pos = await run.position()
    here = feet_block(pos)
    yaw = s.facing.yaw if s.facing is not None else 0.0
    h = Heading.from_yaw(yaw)
    for cand in (h, h.left, h.right, h.opposite):
        cell = here.offset(cand.dx, 0, cand.dz)
        try:
            await b.place(cell, stands=[here], item=TABLE)
            return cell
        except SkillFailure as f:
            if f.reason in ("core.death",):
                raise
    raise SkillFailure("nether.no_crafting_table", "no free cell beside the player for the crafting table", partial=bool(run.evidence))


async def craft_at_table(run: NetherRun, table: BlockPos, item: str, n: int) -> None:
    r = await run.m.gui.open_block(table, (ScreenType.CRAFTING_TABLE,))
    run.keep(r)
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    r = await run.m.gui.craft(item, n)
    run.keep(r)
    await run.m.gui.close()
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))


async def take_table_back(run: NetherRun, table: BlockPos) -> None:
    axe = None
    for a in run.ncfg.axes:
        if (run.view.inventory.count(a) or 0) > 0:
            axe = a
            break
    r = await run.m.blocks.break_target(table, tool=axe)
    run.keep(r)
    if r.ok:
        try:
            await collect_items(run, table.feet_center(), radius=2.5, rounds=2, wanted=frozenset({TABLE}))
        except SkillFailure as f:
            run.note(f"table pick-up: {f.reason}")


async def equip(run: NetherRun, item: str) -> bool:
    """Wear an armour piece (use with it in hand) and read the armour slots back."""
    r = await run.m.items.select(item)
    run.keep(r)
    if not r.ok:
        return False
    r = await run.m.items.use(1, expect_count_delta=-1)
    run.keep(r)
    inv = run.require(await run.m.gui.read_full_inventory())
    return item in inv.data.get("worn", ())


class GoldBootsParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allow_ore: bool = True
    max_ore: int = Field(16, ge=1, le=64)


async def _gold_boots(run: NetherRun, p: GoldBootsParams) -> Outcome:
    await run.require_nether()
    inv = run.require(await run.m.gui.read_full_inventory())
    worn = [w for w in inv.data.get("worn", ()) if w in GOLD_ARMOUR]
    if worn:
        return run.succeeded(f"already wearing {worn[0]}")
    counts = {k: v for k, v in (await read_inventory(run)).items()}
    if counts.get((BOOTS, None), 0) > 0:
        if await equip(run, BOOTS):
            return run.succeeded("golden boots equipped (armour slot read back)")
        raise SkillFailure("nether.equip_failed", "the boots did not show in the armour slot", partial=bool(run.evidence))
    need = run.nf.boots_ingots
    per_nugget = run.nf.nuggets_per_ingot
    ingots = counts.get((GOLD_INGOT, None), 0)
    if ingots < need and counts.get((GOLD_BLOCK, None), 0) > 0:
        run.keep(await run.m.gui.craft(GOLD_INGOT, run.nf.ingots_per_block))
        counts = await read_inventory(run)
        ingots = counts.get((GOLD_INGOT, None), 0)
    nuggets = counts.get((GOLD_NUGGET, None), 0)
    mined = 0
    if ingots + nuggets // per_nugget < need and p.allow_ore:
        sweep = PiglinSweep(run)
        await sweep.ensure_clear()  # nothing is looked for while a piglin is within the radius
        tool = await best_pickaxe(run)
        tried: dict[BlockPos, int] = {}
        _, origin = await run.position()
        for rnd in range(run.ncfg.ore_search_rounds):
            if mined >= p.max_ore or ingots + nuggets // per_nugget >= need:
                break
            if rnd:
                # look again from where the ore was first seen (the pick-ups walked away from it)
                run.keep(await run.m.move.walk_to(origin, 0.5, sneak=True))
            sweep.invalidate()  # every round turns round again (piglins wander in)
            cells = [c for c in await find_blocks(run, GOLD_ORE_DET, GOLD_ORE, pitches=(0.0, 20.0, 45.0), limit=p.max_ore) if tried.get(c, 0) < 2]
            if not cells:
                break
            _, before = await run.position()
            for cell in cells:
                if mined >= p.max_ore or ingots + nuggets // per_nugget >= need:
                    break
                tried[cell] = tried.get(cell, 0) + 1
                walked = False
                try:
                    if await mine_gold_cell(run, cell, tool=tool, sweep=sweep):
                        mined += 1
                        tried[cell] = 2  # gone: never again
                        walked = True
                        await collect_items(run, cell.feet_center(), radius=3.0, rounds=2, wanted=frozenset({GOLD_NUGGET}))
                except SkillFailure as f:
                    if f.reason in ("core.death", "nether.perception_unknown", "nether.piglin_near"):
                        raise
                    run.note(f"ore {cell}: {f.reason}")
                # the pick-up (or the break's own approach) may have walked: turn round again
                _, now_pos = await run.position()
                if walked or feet_block(now_pos) != feet_block(before):
                    sweep.invalidate()
                before = now_pos
                nuggets = (await read_inventory(run)).get((GOLD_NUGGET, None), 0)
        run.publish(GoldMined(skill=run.name, source="ore", gold_blocks=0, nuggets=nuggets, ingots_remaining_est=None, exhausted=False))
    if ingots + nuggets // per_nugget < need:
        raise SkillFailure("nether.not_enough_gold", f"{ingots} ingots + {nuggets} nuggets after {mined} ore; boots need {need} ingots", partial=bool(run.evidence))
    table = await ensure_table(run)
    try:
        if ingots < need:
            await craft_at_table(run, table, GOLD_INGOT, need - ingots)
        await craft_at_table(run, table, BOOTS, 1)
    finally:
        await take_table_back(run, table)
    if not await equip(run, BOOTS):
        raise SkillFailure("nether.equip_failed", "the boots did not show in the armour slot", partial=bool(run.evidence))
    run.data.update({"ore_mined": mined})
    return run.succeeded(f"golden boots crafted and equipped ({mined} ore mined)")


GOLD_BOOTS = NetherSkill(
    make_spec(
        NAME,
        "Gold boots on before any piglin: ingots, blocks, nuggets or nether gold ore mined away from piglins; craft and equip",
        GoldBootsParams,
        3600,
        12_000,
        tags=("mine_nether_gold",),
        risk=RiskClass.LOW,
        phases=("nether_search", "pearls"),
        preconditions=(IN_NETHER,),
        milestones=("nether.gold_boots_on",),
    ),
    _gold_boots,
)

__all__ = ["GOLD_BOOTS", "GoldBootsParams", "PiglinSweep", "craft_at_table", "ensure_table", "equip", "find_blocks", "locate_block", "mine_gold_cell", "piglin_clear", "piglins_around"]
