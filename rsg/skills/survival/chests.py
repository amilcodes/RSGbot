"""Chests: the spare-kit chest (INV-D) and the sealed bank chest (INV-A, INV-C).

Skills:

* ``survival.place_spare_kit``: a chest at the base (OW portal / portal room / respawn bed)
  holding a spare pickaxe, food, blocks and a spare bed (:func:`~rsg.skills.survival.items.plan_spare_kit`),
  left openable. The SPARE_KIT_CHEST entry carries the M06 ``contents`` labels.
* ``survival.bank_objectives`` (INV-C, before the fortress leg): in the Nether, beside the
  Nether-side portal of the respawn base; elsewhere beside the active respawn bed. Pearls and
  every other irreplaceable go in, one fire-resistance potion stays (config).
* ``survival.bank_or_retrieve`` (INV-A): first carry back every irreplaceable that sits in an
  unprotected place (a destroyed chest's crater, an unsealed chest or one not beside the
  active respawn point), then bank them in a sealed chest beside the active respawn point,
  or carry them when there is none.

The bank chest: a chest two cells in front of the player on solid floor. The shell material
for every open side is checked BEFORE anything goes in, and the three closed sides are
placed before the deposit; the chest is then opened through the side facing the player (its
top must be free to open it), filled, closed, and the top and access side are closed last
with cobblestone placed while sneaking (a click on the chest places instead of opening it).
If that seal fails, the deposit is taken back out (screen-verified); if even that fails, the
chest is proposed as an UNSEALED BANK_CHEST with its contents so INV-A flags it and
``bank_or_retrieve`` can find it. Irreplaceables are never left in a container no ledger
entry records. The sealed BANK_CHEST entry carries ``sealed``, ``near_respawn`` and
``respawn_entry_id`` (the gates' bank contract), ``contents`` and ``access_face`` (to reopen it).

``bank_or_retrieve`` counts what it expects to recover from what it SEES in each opened chest
(the ledger's ``contents`` may be stale after an earlier retrieval), and reports
``survival.bank_unreachable`` when an unprotected chest lies in another dimension.

The two banking skills do not declare ``store_irreplaceables``: they enforce that gate's
condition themselves (only a chest they sealed beside the active respawn point), and the
gate as written would remove them before the bank exists (see docs/modules/skills_survival.md).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import NotConfigured
from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.observation import ScreenType
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor.context import F3, SCREEN
from rsg.motor.geometry import Heading
from rsg.motor.primitives.gui import layout_for
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .builder import Builder, center
from .common import climb_toward, collect_items, read_inventory, travel_to
from .events import ChestBuilt, ItemsBanked, ItemsRetrieved
from .geometry import HORIZONTAL, ChestShell, stand_point
from .items import ItemKey, irreplaceables_in, irreplaceables_to_bank, labels, objectives_to_bank, plan_spare_kit, shortfall
from .signals import active_respawn, chest_contents, chest_entries, destroyed, portal_pair

NAME_SPARE_KIT = "survival.place_spare_kit"
NAME_BANK_OBJECTIVES = "survival.bank_objectives"
NAME_BANK_OR_RETRIEVE = "survival.bank_or_retrieve"
CHEST_ITEMS: tuple[str, ...] = ("minecraft:chest", "minecraft:trapped_chest")
CHEST_SCREENS = (ScreenType.CHEST_SMALL, ScreenType.CHEST_LARGE)


def _triple(b: BlockPos) -> tuple[int, int, int]:
    return (b.x, b.y, b.z)


@dataclass
class BuiltChest:
    shell: ChestShell
    dimension: Dimension
    contents: dict[ItemKey, int]
    sealed: bool
    entry_proposal: str | None = None


# --- sites and building ------------------------------------------------------------------------------------------------


async def chest_item(run: SurvivalRun) -> str:
    s = await run.snap(F3)
    for item in CHEST_ITEMS:
        if s.hotbar_count(item):
            return item
    inv = run.view.inventory
    for item in CHEST_ITEMS:
        if inv.count(item):
            return item
    raise SkillFailure("survival.no_chest", "no chest in the hotbar or the verified inventory", partial=False)


async def _site_ok(run: SurvivalRun, b: Builder, shell: ChestShell) -> bool:
    """Probe a chest site: chest, access and top cells free; floor solid; every other side either
    solid already or free on solid floor; and the far side reachable on foot (free, solid floor)."""
    for c in (shell.chest, shell.access_cell, shell.top):
        st = await b.probe(c)
        if st is None or st is True or c in b.lava:
            return False
    if await b.probe(shell.floor) is not True:
        return False
    for side in shell.sides[:3]:
        st = await b.probe(side)
        if st is None or side in b.lava:
            return False
        if st is False and await b.probe(side.offset(0, -1, 0)) is not True:
            return False
    far = shell.access.opposite.step(shell.chest, 2)
    if b.solid(shell.access.opposite.step(shell.chest)) is not True:
        if await b.probe(far) is not False or await b.probe(far.offset(0, -1, 0)) is not True:
            return False
    return True


async def find_chest_site(run: SurvivalRun, b: Builder, *, avoid: list[BlockPos] = (), anchor: Vec3 | None = None, max_from_anchor: float | None = None) -> ChestShell:
    """A chest cell two cells in front of the player (or of a cell next to it) that can be opened and sealed.

    Tried from where the player stands first, then from up to four neighbouring cells.
    """
    s, feet, here = await b.feet()
    yaw = s.facing.yaw if s.facing else 0.0
    first = Heading.from_yaw(yaw)
    standing = [here] + [h.step(here, 2) for h in HORIZONTAL]
    for stand in standing:
        if stand != here:
            if not b.standable(stand) or await b.probe(stand) is not False or await b.probe(stand.offset(0, -1, 0)) is not True:
                continue
        for h in sorted(HORIZONTAL, key=lambda x: (x is not first, HORIZONTAL.index(x))):
            chest = h.step(stand, 2)
            if any(max(abs(chest.x - a.x), abs(chest.z - a.z)) < run.cfg.chest_min_distance_from_bed for a in avoid):
                continue
            if anchor is not None and max_from_anchor is not None and Vec3(chest.x + 0.5, anchor.y, chest.z + 0.5).horizontal_distance(anchor) > max_from_anchor:
                continue
            shell = ChestShell(chest, h.opposite)
            if chest == here or shell.access_cell == here and stand != here:
                continue
            if not await _site_ok(run, b, shell):
                continue
            if stand != here:
                try:
                    await b.goto(stand)
                except SkillFailure as f:
                    if f.reason in ("core.death", "motor.took_damage", "motor.fell"):
                        raise
                    continue
            for c in (shell.chest, shell.access_cell, shell.top):
                if c in b.nonsolid:
                    await b.clear(c)
            return shell
    raise SkillFailure("survival.chest_site", f"no free cell with solid floor and room for a shell around {here}", partial=bool(run.evidence))


def shell_stands(shell: ChestShell) -> list[BlockPos]:
    """Standing cells two blocks from the chest on each side (the access stand first)."""
    out = [shell.stand]
    for h in HORIZONTAL:
        c = h.step(shell.chest, 2)
        if c not in out:
            out.append(c)
    for h in HORIZONTAL:
        for side in (h.left, h.right):
            c = side.step(h.step(shell.chest, 2))
            if c not in out:
                out.append(c)
    return out


async def place_chest(run: SurvivalRun, b: Builder, shell: ChestShell) -> None:
    item = await chest_item(run)
    await b.place(shell.chest, item=item)
    bid = b.cells.ids.get(shell.chest)
    if bid is not None and "chest" not in bid:
        raise SkillFailure("motor.place_unverified", f"placed {bid}, not a chest", partial=True)


PIGLIN = "entity.minecraft.piglin"
PIGLIN_RADIUS_FACT = "piglin.gold_anger_radius"


async def piglins_near(run: SurvivalRun) -> list:
    """Visible piglins (not zombified) within the gold-anger radius (unknown distances count)."""
    s = await run.snap(F3)
    r = run.facts.num(PIGLIN_RADIUS_FACT)
    return [d for d in s.detections_of(PIGLIN) if not d.cls.startswith("entity.minecraft.piglin_brute") and (d.distance_est is None or d.distance_est <= r)]


async def open_chest(run: SurvivalRun, chest: BlockPos) -> Snapshot:
    """Open a chest screen. In the Nether only with no piglin in view within the anger radius
    (the skill carries ``open_chest``, so ``gate.piglin.no_container_or_gold_near`` already
    removed it near unwalled piglins; this is the in-skill check of what perception sees now)."""
    s = await run.snap(F3)
    guarded = s.dimension is Dimension.NETHER
    if guarded:
        near = await piglins_near(run)
        if near:
            raise SkillFailure("survival.piglins_near", f"{len(near)} piglin(s) within the anger radius: no chest opening", partial=bool(run.evidence))
    r = await run.m.gui.open_block(chest, CHEST_SCREENS, allow_guarded=guarded)
    run.keep(r)
    if not r.ok:
        raise SkillFailure("survival.chest_unopened", f"{r.reason}: {r.detail}", partial=bool(run.evidence))
    return await run.snap(SCREEN)


def container_counts(run: SurvivalRun, snap: Snapshot) -> dict[ItemKey, int] | None:
    scr = snap.screen
    if scr is None or scr.screen not in CHEST_SCREENS:
        return None
    lay = layout_for(run.mc, scr.screen)
    out: dict[ItemKey, int] = {}
    for sid in lay.ids("container"):
        sl = scr.slots.get(sid)
        if sl is None:
            return None
        if sl.stack is not None:
            k = (sl.stack.item, sl.stack.variant)
            out[k] = out.get(k, 0) + sl.stack.count
    return out


async def put_items(run: SurvivalRun, items: dict[ItemKey, int]) -> dict[ItemKey, int]:
    """Move the given counts into the open chest; returns what actually moved (screen-verified)."""
    moved: dict[ItemKey, int] = {}
    for (item, variant), n in items.items():
        if n <= 0:
            continue
        r = await run.m.gui.chest_put(item, n, variant=variant)
        run.keep(r)
        got = int(r.data.get("moved", 0)) if r.ok or r.partial else 0
        if got > 0:
            moved[(item, variant)] = got
    return moved


async def take_items(run: SurvivalRun, items: dict[ItemKey, int] | None) -> dict[ItemKey, int]:
    """Take the given counts (or everything when ``items`` is None) from the open chest."""
    s = await run.snap(SCREEN)
    have = container_counts(run, s) or {}
    want = have if items is None else {k: min(n, have.get(k, 0)) for k, n in items.items()}
    taken: dict[ItemKey, int] = {}
    for (item, variant), n in want.items():
        if n <= 0:
            continue
        r = await run.m.gui.chest_take(item, n, variant=variant)
        run.keep(r)
        got = int(r.data.get("moved", 0)) if r.ok or r.partial else 0
        if got > 0:
            taken[(item, variant)] = got
    return taken


async def close_screen(run: SurvivalRun) -> None:
    r = await run.m.gui.close()
    run.keep(r)


async def seal_chest(run: SurvivalRun, b: Builder, shell: ChestShell, *, materials: tuple[str, ...]) -> bool:
    """Close all five open sides of the chest; True when every shell cell and the floor were seen solid."""
    sb = Builder(run, materials=materials, cells=b.cells, allow_guarded=b.allow_guarded)
    sb.nonsolid, sb.lava = b.nonsolid, b.lava
    stands = shell_stands(shell)
    await sb.place_all(shell.shell, stands=stands)
    b.placed.extend(sb.placed)
    return all(b.solid(c) is True for c in [*shell.shell, shell.floor])


def propose_chest(run: SurvivalRun, snap: Snapshot, kind: CoordKind, shell: ChestShell, attrs: dict[str, object]) -> str | None:
    r = snap.reading(F3)
    if not r.known or snap.dimension is None:
        return None
    pos = Vec3(shell.chest.x + 0.5, float(shell.chest.y), shell.chest.z + 0.5)
    return run.ctx.coords.propose(kind, snap.dimension, pos, confidence=r.confidence, provenance=r.provenance, stamp=r.stamp, proposer=run.name, attrs=attrs)


# --- respawn base relations ------------------------------------------------------------------------------------------


def near_respawn(run: SurvivalRun, dim: Dimension, chest: BlockPos) -> tuple[bool, CoordEntry | None, str]:
    """Is a chest at ``chest`` beside the active respawn point? (ok, bed entry, basis)."""
    bed = active_respawn(run.view)
    if bed is None:
        return False, None, "no confirmed respawn point"
    c = Vec3(chest.x + 0.5, float(chest.y), chest.z + 0.5)
    if dim is bed.dimension:
        d = bed.pos.horizontal_distance(c)
        return d <= run.cfg.near_respawn_blocks, bed, f"{d:.1f} blocks from the bed"
    if dim is Dimension.NETHER and bed.dimension is Dimension.OVERWORLD:
        ow, np_ = portal_pair(run.view, bed.pos)
        if ow is None or np_ is None or ow.pos.horizontal_distance(bed.pos) > 4 * run.cfg.base_max_blocks:
            return False, bed, "no Nether portal linked to the respawn base"
        d = np_.pos.horizontal_distance(c)
        return d <= run.cfg.nether_bank_portal_blocks, bed, f"{d:.1f} blocks from the base's Nether portal"
    return False, bed, f"respawn point in {bed.dimension.value}"


def bank_anchor(run: SurvivalRun, dim: Dimension) -> tuple[Vec3 | None, list[BlockPos], float]:
    """(anchor, cells to keep the chest away from, max chest distance from the anchor) for a bank in ``dim``."""
    bed = active_respawn(run.view)
    if bed is None:
        return None, [], 0.0
    if dim is bed.dimension:
        head = bed.attrs.get("bed_head")
        avoid = [bed.pos.block()] + ([BlockPos(*head)] if isinstance(head, (list, tuple)) and len(head) == 3 else [])
        return bed.pos, avoid, run.cfg.near_respawn_blocks
    if dim is Dimension.NETHER and bed.dimension is Dimension.OVERWORLD:
        _, np_ = portal_pair(run.view, bed.pos)
        if np_ is None:
            return None, [], 0.0
        return np_.pos, [np_.pos.block()], run.cfg.nether_bank_portal_blocks
    return None, [], 0.0


async def approach(run: SurvivalRun, anchor: Vec3, direction: tuple[float, float], climb: str | None, *, dist: float = 3.5) -> bool:
    """Stand about ``dist`` blocks from ``anchor`` along ``direction``, at the anchor's level."""
    goal = Vec3(anchor.x + direction[0] * dist, anchor.y, anchor.z + direction[1] * dist)
    try:
        await travel_to(run, goal, tol=1.0, climb_item=climb)
    except SkillFailure as f:
        if f.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise
        return False
    s = await run.snap(F3)
    if s.position is not None and s.position.y < anchor.y - 0.6 and climb is not None:
        await climb_toward(run, goal, climb)
        s = await run.snap(F3)
    return s.position is not None and abs(s.position.y - anchor.y) <= 0.6


async def site_near(run: SurvivalRun, b: Builder, anchor: Vec3, avoid: list[BlockPos], limit: float) -> ChestShell:
    """Find a chest site near ``anchor``: from here when level and close, then from each side of it."""
    s = await run.snap(F3)
    pos = s.position
    if pos is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    climb = await _block_or_none(run)
    d = anchor.horizontal_distance(pos)
    toward = ((pos.x - anchor.x) / d, (pos.z - anchor.z) / d) if d > 1e-3 else (1.0, 0.0)
    tries: list[tuple[float, float] | None] = []
    if d <= limit - 3.0 and abs(pos.y - anchor.y) <= 0.6:
        tries.append(None)
    tries += [toward] + [(float(h.dx), float(h.dz)) for h in HORIZONTAL]
    last: SkillFailure | None = None
    for direction in tries:
        if direction is not None and not await approach(run, anchor, direction, climb):
            continue
        await center(run)
        try:
            return await find_chest_site(run, b, avoid=avoid, anchor=anchor, max_from_anchor=limit)
        except SkillFailure as f:
            if f.reason != "survival.chest_site":
                raise
            last = f
    raise last or SkillFailure("survival.chest_site", "no reachable site beside the anchor", partial=bool(run.evidence))


async def _block_or_none(run: SurvivalRun) -> str | None:
    try:
        return await Builder(run).material()
    except SkillFailure:
        return None


async def build_bank(run: SurvivalRun, deposit: dict[ItemKey, int], *, purpose: str = "bank") -> BuiltChest:
    """Place a chest beside the respawn point, deposit, seal it, propose the BANK_CHEST entry."""
    s = await run.snap(F3)
    dim = s.dimension
    if dim is None:
        raise SkillFailure("survival.perception_unknown", "dimension unknown (F3)")
    anchor, avoid, limit = bank_anchor(run, dim)
    if anchor is None:
        raise SkillFailure("survival.no_respawn_point", "no message-confirmed respawn point (or no portal to it) to bank beside", partial=False)
    b = Builder(run, materials=run.cfg.bank_shell_blocks + tuple(m for m in run.cfg.building_blocks if m not in run.cfg.bank_shell_blocks))
    shell = await site_near(run, b, anchor, avoid, limit)
    if dim is Dimension.NETHER:
        # clicking a shell block against the chest is safe (sneak skips the chest's use), and the
        # skill carries open_chest: allowed only while no piglin is in view within the anger radius
        b.allow_guarded = not await piglins_near(run)
    ok, bed, basis = near_respawn(run, dim, shell.chest)
    if not ok:
        raise SkillFailure("survival.not_beside_respawn", basis, partial=bool(run.evidence))
    # enough shell material for every open side, before anything goes in
    open_cells = [c for c in shell.shell if b.solid(c) is not True]
    have = await b.stock()
    if have < len(open_cells):
        raise SkillFailure("survival.not_enough_blocks", f"{have} shell blocks held, {len(open_cells)} needed to seal the bank", partial=bool(run.evidence))
    await place_chest(run, b, shell)
    # the three closed sides first: after the deposit only the top and the access side remain
    await b.place_all(shell.sides[:3], stands=shell_stands(shell))
    await open_chest(run, shell.chest)
    moved = await put_items(run, deposit)
    s = await run.snap(SCREEN)
    contents = container_counts(run, s) or dict(moved)
    run.add_evidence([s.screen_evidence(f"bank chest holds {labels(contents)}", after=labels(contents))])
    await close_screen(run)
    try:
        sealed = await seal_chest(run, b, shell, materials=b.materials)
        if not sealed:
            raise SkillFailure("survival.seal_broken", f"the shell around {shell.chest} is not closed", partial=True)
    except SkillFailure as f:
        await _undo_deposit(run, b, shell, moved, contents, purpose=purpose, bed=bed, basis=basis)
        raise SkillFailure(f.reason, f"{f.detail} (deposit handled: {run.data.get('bank_rollback')})", partial=True, data=f.data) from f
    s = await run.snap(F3)
    attrs = {
        "purpose": purpose,
        "sealed": True,
        "near_respawn": True,
        "near_respawn_basis": basis,
        "respawn_entry_id": bed.entry_id if bed is not None else None,
        "contents": labels(contents),
        "contents_complete": True,
        "access_face": shell.access.name.lower(),
        "chest_cell": list(_triple(shell.chest)),
    }
    pid = propose_chest(run, s, CoordKind.BANK_CHEST, shell, attrs)
    run.publish(ChestBuilt(skill=run.name, purpose=purpose, dimension=dim.value, pos=_triple(shell.chest), sealed=True, contents=labels(contents), respawn_entry_id=attrs["respawn_entry_id"], access_face=attrs["access_face"]))  # type: ignore[arg-type]
    return BuiltChest(shell, dim, contents, True, pid)


async def _undo_deposit(run: SurvivalRun, b: Builder, shell: ChestShell, moved: dict[ItemKey, int], contents: dict[ItemKey, int], *, purpose: str, bed: CoordEntry | None, basis: str) -> None:
    """The seal failed after the deposit: take the deposit back out (screen-verified). If that
    fails too, propose the chest as an UNSEALED bank with its contents, so INV-A sees it and
    ``bank_or_retrieve`` can recover it. Records ``run.data["bank_rollback"]``."""
    left: dict[ItemKey, int] = dict(contents)
    try:
        for c in (shell.top, shell.access_cell):
            if b.solid(c) is True:
                await b.clear(c)
        try:
            await b.goto(shell.stand)
        except SkillFailure as f:
            if f.reason in ("core.death", "motor.took_damage", "motor.fell"):
                raise
        await open_chest(run, shell.chest)
        await take_items(run, moved)
        s = await run.snap(SCREEN)
        seen = container_counts(run, s)
        await close_screen(run)
        if seen is not None:
            left = {k: n for k, n in seen.items() if k in moved and n > 0}
            run.add_evidence([s.screen_evidence(f"after the take-back the chest holds {labels(seen)}", after=labels(seen))])
            if not left:
                run.data["bank_rollback"] = "taken back"
                return
    except SkillFailure as f:
        run.note(f"take-back failed: {f.reason}")
    s = await run.snap(F3)
    attrs = {
        "purpose": purpose,
        "sealed": False,
        "near_respawn": True,
        "near_respawn_basis": basis,
        "respawn_entry_id": bed.entry_id if bed is not None else None,
        "contents": labels(left),
        "contents_complete": False,
        "access_face": shell.access.name.lower(),
        "chest_cell": list(_triple(shell.chest)),
    }
    propose_chest(run, s, CoordKind.BANK_CHEST, shell, attrs)
    run.data["bank_rollback"] = f"left unsealed with {labels(left)} (recorded for INV-A)"


# --- reopening a sealed chest ------------------------------------------------------------------------------------------


async def retrieve_from(run: SurvivalRun, entry: CoordEntry, items: dict[ItemKey, int] | None, *, reseal: bool) -> dict[ItemKey, int]:
    """Walk to a known chest, open its access side (and top), take ``items`` (or all), close it again."""
    taken, _ = await retrieve_observed(run, entry, lambda seen: items, reseal=reseal)
    return taken


async def retrieve_observed(
    run: SurvivalRun,
    entry: CoordEntry,
    select: Callable[[dict[ItemKey, int]], dict[ItemKey, int] | None],
    *,
    reseal: bool,
) -> tuple[dict[ItemKey, int], dict[ItemKey, int] | None]:
    """Like :func:`retrieve_from`, choosing what to take from what the open chest SHOWS:
    ``select(seen)`` (None takes everything). Returns (taken, seen; None when unreadable)."""
    chest = entry.pos.block()
    face = entry.attrs.get("access_face")
    try:
        access = Heading.parse(face) if isinstance(face, str) else None
    except KeyError:
        access = None
    s = await run.snap(F3)
    pos = s.position
    if pos is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    if access is None:
        access = Heading.from_yaw(math.degrees(math.atan2(-(pos.x - (chest.x + 0.5)), pos.z - (chest.z + 0.5))))
    shell = ChestShell(chest, access)
    stand = shell.stand
    run.require(await travel_to(run, stand_point(stand), tol=0.4))
    b = Builder(run)
    await b.goto(stand)
    opened: list[BlockPos] = []
    for c in (shell.access_cell, shell.top):
        if await b.probe(c) is True:
            await b.clear(c)
            opened.append(c)
    s = await open_chest(run, chest)
    seen = container_counts(run, s)
    if seen is not None:
        run.add_evidence([s.screen_evidence(f"chest at {_triple(chest)} holds {labels(seen)}", after=labels(seen))])
    items = select(seen if seen is not None else {})
    taken = await take_items(run, items)
    await close_screen(run)
    resealed = True
    if reseal and opened:
        try:
            await b.place_all([shell.top, shell.access_cell], stands=shell_stands(shell))
        except SkillFailure as f:
            if f.reason not in ("survival.cell_unplaceable", "survival.not_enough_blocks"):
                raise
            resealed = False
    run.publish(ItemsRetrieved(skill=run.name, chest=_triple(chest), taken=labels(taken), resealed=resealed))
    return taken, seen


# --- survival.place_spare_kit ------------------------------------------------------------------------------------------


class SpareKitParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    near: Literal["auto", "here", "ow_portal", "portal_room"] = "auto"


def _safe_foods(run: SurvivalRun) -> tuple[str, ...]:
    try:
        from rsg.knowledge.foods import FoodTable

        table = FoodTable.from_facts(run.ctx.facts)
    except NotConfigured:
        return ()
    return tuple(i for i in table.items() if table.classify(i) == "safe")


async def _place_spare_kit(run: SurvivalRun, p: SpareKitParams) -> Outcome:
    from .beds import go_near_anchor

    await run.fresh_view()
    s = await run.snap(F3)
    if s.dimension is None:
        raise SkillFailure("survival.perception_unknown", "dimension unknown (F3)")
    anchor = None
    if p.near != "here" and s.dimension is Dimension.OVERWORLD:
        anchor = await go_near_anchor(run, p.near, run.cfg.base_max_blocks)
    counts = await read_inventory(run)
    plan = plan_spare_kit(
        counts,
        pickaxes=run.cfg.pickaxes,
        foods=_safe_foods(run),
        blocks=run.cfg.building_blocks,
        food_items=run.cfg.spare_kit_food_items,
        block_items=run.cfg.spare_kit_blocks,
        keep_food_items=run.cfg.spare_kit_keep_food_items,
        keep_blocks=run.cfg.spare_kit_keep_blocks,
    )
    if plan.empty:
        raise SkillFailure("survival.kit_incomplete", f"nothing to spare (missing {', '.join(plan.missing)})")
    await center(run)
    b = Builder(run)
    bed = active_respawn(run.view)
    avoid = [bed.pos.block()] if bed is not None and bed.dimension is s.dimension else []
    shell = await find_chest_site(run, b, avoid=avoid, anchor=anchor, max_from_anchor=run.cfg.base_max_blocks if anchor is not None else None)
    await place_chest(run, b, shell)
    await open_chest(run, shell.chest)
    moved = await put_items(run, plan.put)
    s = await run.snap(SCREEN)
    contents = container_counts(run, s) or moved
    run.add_evidence([s.screen_evidence(f"spare-kit chest holds {labels(contents)}", after=labels(contents))])
    await close_screen(run)
    s = await run.snap(F3)
    attrs = {"purpose": "spare_kit", "sealed": False, "contents": labels(contents), "contents_complete": True, "missing": list(plan.missing), "chest_cell": list(_triple(shell.chest))}
    propose_chest(run, s, CoordKind.SPARE_KIT_CHEST, shell, attrs)
    run.publish(ChestBuilt(skill=run.name, purpose="spare_kit", dimension=s.dimension.value if s.dimension else "unknown", pos=_triple(shell.chest), sealed=False, contents=labels(contents)))
    run.data.update({"chest": _triple(shell.chest), "contents": labels(contents), "missing": list(plan.missing)})
    short = shortfall(plan.put, contents)
    if short:
        raise SkillFailure("survival.kit_incomplete", f"not moved: {labels(short)}", partial=True)
    return run.succeeded(f"spare kit at {_triple(shell.chest)}" + (f" (no spare {', '.join(plan.missing)})" if plan.missing else ""))


# --- survival.bank_objectives ------------------------------------------------------------------------------------------


class BankObjectivesParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    keep_fire_resistance: int | None = Field(None, ge=0, le=4)


async def _bank_objectives(run: SurvivalRun, p: BankObjectivesParams) -> Outcome:
    await run.fresh_view()
    counts = await read_inventory(run)
    keep_n = p.keep_fire_resistance if p.keep_fire_resistance is not None else run.cfg.keep_fire_resistance
    deposit, keep = objectives_to_bank(counts, keep_fire_resistance=keep_n)
    run.data.update({"deposit": labels(deposit), "keep": labels(keep)})
    if not deposit:
        return run.succeeded("nothing to bank: no pearls or spare potions carried")
    built = await build_bank(run, deposit)
    after = await read_inventory(run)
    left = {k: n for k, n in irreplaceables_in(after).items() if k not in keep or n > keep[k]}
    run.publish(ItemsBanked(skill=run.name, chest=_triple(built.shell.chest), deposited=labels(built.contents), kept=labels(keep)))
    run.data.update({"chest": _triple(built.shell.chest), "contents": labels(built.contents)})
    if left:
        raise SkillFailure("survival.items_missing", f"still carrying {labels(left)}", partial=True)
    return run.succeeded(f"banked {labels(built.contents)} in a sealed chest; kept {labels(keep)}")


# --- survival.bank_or_retrieve -----------------------------------------------------------------------------------------


class BankOrRetrieveParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["auto", "bank", "carry"] = "auto"


def unprotected_chests(run: SurvivalRun) -> list[tuple[CoordEntry, dict[ItemKey, int], str]]:
    """Chest entries holding irreplaceables that INV-A does not accept: (entry, items, why)."""
    bed = active_respawn(run.view)
    out = []
    for e in chest_entries(run.view, CoordKind.BANK_CHEST, CoordKind.SPARE_KIT_CHEST):
        if e.attrs.get("recovered") is True:
            continue
        irr = irreplaceables_in(chest_contents(e) or {})
        if not irr:
            continue
        if destroyed(e):
            out.append((e, irr, "destroyed"))
        elif e.attrs.get("sealed") is not True:
            out.append((e, irr, "not sealed"))
        elif bed is None or e.attrs.get("respawn_entry_id") != bed.entry_id:
            out.append((e, irr, "not beside the active respawn point"))
    return out


async def _bank_or_retrieve(run: SurvivalRun, p: BankOrRetrieveParams) -> Outcome:
    await run.fresh_view()
    s = await run.snap(F3)
    if s.dimension is None:
        raise SkillFailure("survival.perception_unknown", "dimension unknown (F3)")
    problems = unprotected_chests(run)
    expected: dict[ItemKey, int] = {}
    elsewhere: list[str] = []
    stale: list[str] = []
    for e, irr, why in problems:
        if e.dimension is not s.dimension:
            run.note(f"{e.entry_id} ({why}) is in {e.dimension.value}")
            elsewhere.append(f"{e.entry_id} in {e.dimension.value} ({why})")
            continue
        if why == "destroyed":
            # nothing to look into: the ledger's contents are the best record of what dropped
            for k, n in irr.items():
                expected[k] = expected.get(k, 0) + n
            climb = await _block_or_none(run)
            await collect_items(run, e.pos, climb_item=climb, wanted=frozenset(k[0] for k in irr))
            run.note(f"collected around the destroyed chest {e.entry_id}")
        else:
            taken, seen = await retrieve_observed(run, e, irreplaceables_in, reseal=False)
            # expect what the open chest showed, not the ledger's (possibly stale) contents
            basis = irreplaceables_in(seen) if seen is not None else irr
            for k, n in basis.items():
                expected[k] = expected.get(k, 0) + n
            if seen is not None and not irreplaceables_in(seen):
                stale.append(e.entry_id)
            run.note(f"took {labels(taken)} from {e.entry_id} ({why})")
    if stale:
        run.data["stale_entries"] = stale  # the ledger still lists contents the chest no longer holds
    counts = await read_inventory(run)
    carried = irreplaceables_to_bank(counts)
    short = shortfall(expected, counts)
    run.data.update({"carried": labels(carried), "expected": labels(expected), "short": labels(short)})
    bed = active_respawn(run.view)
    want_bank = p.mode == "bank" or (p.mode == "auto" and bed is not None and carried and _bank_reachable(run, s.dimension, bed))
    if want_bank and carried:
        built = await build_bank(run, carried)
        after = await read_inventory(run)
        still = irreplaceables_in(after)
        run.publish(ItemsBanked(skill=run.name, chest=_triple(built.shell.chest), deposited=labels(built.contents), kept=labels(still)))
        run.data.update({"chest": _triple(built.shell.chest), "contents": labels(built.contents), "mode": "bank"})
        banked = built.contents
        missing = {k: n for k, n in expected.items() if banked.get(k, 0) + after.get(k, 0) < n}
        if missing:
            raise SkillFailure("survival.items_missing", f"not recovered: {labels(missing)}", partial=True)
        _unreachable(run, elsewhere)
        return run.succeeded(f"banked {labels(banked)} beside the respawn point")
    run.data["mode"] = "carry"
    if short:
        raise SkillFailure("survival.items_missing", f"not recovered: {labels(short)}", partial=bool(run.evidence))
    _unreachable(run, elsewhere)
    if not carried and not problems:
        return run.succeeded("no unprotected irreplaceables")
    return run.succeeded(f"carrying {labels(carried)}" if carried else "no unprotected irreplaceables left here")


def _unreachable(run: SurvivalRun, elsewhere: list[str]) -> None:
    """Unprotected chests in another dimension cannot be handled from here: INV-A stays violated,
    so the outcome must not be a success (the supervisor would re-force it forever)."""
    if elsewhere:
        run.data["unreachable"] = elsewhere
        raise SkillFailure("survival.bank_unreachable", f"unprotected irreplaceables in another dimension: {', '.join(elsewhere)}", partial=bool(run.evidence))


def _bank_reachable(run: SurvivalRun, dim: Dimension, bed: CoordEntry) -> bool:
    if dim is bed.dimension:
        return True
    if dim is Dimension.NETHER and bed.dimension is Dimension.OVERWORLD:
        _, np_ = portal_pair(run.view, bed.pos)
        return np_ is not None
    return False


PLACE_SPARE_KIT = SurvivalSkill(
    make_spec(NAME_SPARE_KIT, "Place a chest at the base with a spare pickaxe, food, blocks and a spare bed (INV-D)", SpareKitParams, 1200, 4800, tags=("open_chest",), risk=RiskClass.SAFE),
    _place_spare_kit,
)
BANK_OBJECTIVES = SurvivalSkill(
    make_spec(NAME_BANK_OBJECTIVES, "Bank pearls and spare potions in a sealed chest at the Nether portal before the fortress (INV-C)", BankObjectivesParams, 2400, 9600, tags=("open_chest",), risk=RiskClass.LOW),
    _bank_objectives,
)
BANK_OR_RETRIEVE = SurvivalSkill(
    make_spec(NAME_BANK_OR_RETRIEVE, "Recover irreplaceables from unprotected spots; bank them sealed beside the respawn point or carry (INV-A)", BankOrRetrieveParams, 3600, 12000, tags=("open_chest",), risk=RiskClass.LOW),
    _bank_or_retrieve,
)

__all__ = [
    "BANK_OBJECTIVES",
    "BANK_OR_RETRIEVE",
    "PLACE_SPARE_KIT",
    "BuiltChest",
    "bank_anchor",
    "build_bank",
    "container_counts",
    "find_chest_site",
    "near_respawn",
    "open_chest",
    "piglins_near",
    "retrieve_from",
    "retrieve_observed",
    "seal_chest",
    "site_near",
    "unprotected_chests",
]
