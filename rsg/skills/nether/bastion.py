"""Bastions from outside: ``nether.bastion_classify``, ``nether.bridge_chalice``, ``nether.reachable_gold``.

``nether.bastion_classify``: look at the bastion from outside (toward its recorded bearing, else
all round) and decide the type from what the detector shows (:func:`~rsg.skills.nether.reading.
classify_bastion` with the fact ``bastion.rampart_count``): three ramparts are Stables (leave),
the bridge piece is Bridge, two adjacent ramparts are Housing or Treasure (undecided between
them). The call is published (``nether.bastion_classified`` -> the ``nether.bastion_type``
signal, confident calls only) and proposed on a BASTION coordinate entry.

``nether.bridge_chalice``: at a Bridge only. Find the gold blocks of the chalice (block
detections read off the F3 targeted-block line), stand beside the chalice pedestal outside the
bastion, pillar up to the gold level (``chalice_pillar_blocks``, three by default: bastion melee
mobs cannot reach), mine every gold block in reach (each one only while no piglin is in view
within the anger radius), step onto the pedestal for the rest and the drops, and read the
inventory. ``nether.reachable_gold``: the same mining without a pillar and without ever going
below the current level (never the treasure room, never down among piglins).

Both publish ``nether.gold_mined`` (the ``nether.bastion_gold`` signal).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, yaw_to
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.primitives.blocks import CellState, probe_cell
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.common import collect_items, read_inventory, travel_to

from .base import DETECTIONS, F3, IN_NETHER, NetherRun, NetherSkill, make_spec
from .events import BastionClassified, GoldMined
from .geometry import bearing_point
from .gold import GOLD_BLOCK, best_pickaxe, find_blocks, mine_gold_cell
from .reading import STRUCTURE_BASTION, classify_bastion
from .travel import travel

NAME_CLASSIFY = "nether.bastion_classify"
NAME_CHALICE = "nether.bridge_chalice"
NAME_REACHABLE = "nether.reachable_gold"
GOLD_DET = "block.minecraft.gold_block"


def current_bastion(run: NetherRun, pos: Vec3):  # noqa: ANN201 - CoordEntry | None
    entries = run.view.coords.query(CoordKind.BASTION, Dimension.NETHER, include_proposed=True)
    return min(entries, key=lambda e: e.pos.horizontal_distance(pos)) if entries else None


def known_type(run: NetherRun, pos: Vec3) -> str | None:
    e = current_bastion(run, pos)
    t = e.attrs.get("bastion_type") if e is not None else None
    return t if isinstance(t, str) and t != "unknown" else None


# --- nether.bastion_classify ----------------------------------------------------------------------------------------


class ClassifyParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_confidence: float | None = Field(None, ge=0.0, le=1.0)


async def _classify(run: NetherRun, p: ClassifyParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    entry = current_bastion(run, pos)
    floor = p.min_confidence if p.min_confidence is not None else run.ncfg.classify_min_confidence
    yaws: list[float] = []
    if entry is not None:
        bearing = entry.attrs.get("bearing_yaw")
        if isinstance(bearing, (int, float)):
            yaws.append(float(bearing))
        else:
            yaws.append(yaw_to(pos, entry.pos))
    base = s.facing.yaw if s.facing is not None else 0.0
    yaws += [base + 45.0 * k for k in range(8)]
    types = run.nf.bastion_types
    counts = {t: run.nf.rampart_count(t) or 0 for t in types}
    best = None
    seen_any = False
    for yaw in yaws:
        r = await run.m.aim.look_to(Facing(yaw, -8.0), tol_deg=4.0, stepping=False)
        run.keep(r)
        s = await run.snap(F3, DETECTIONS)
        dets = s.detections_of(STRUCTURE_BASTION)
        if not dets:
            continue
        seen_any = True
        call = classify_bastion(dets, types, counts, min_confidence=floor)
        if best is None or (call.confident and not best[0].confident):
            d = max(dets, key=lambda d: d.confidence)
            best = (call, d, s)
            run.add_evidence([s.detection_evidence(f"bastion seen: {d.tags}")])
        if call.confident:
            break
    if best is not None and not best[0].confident and best[1].confidence < floor:
        # seen, but too small or too hidden to read: walk closer once and look again
        try:
            await approach_bastion(run)
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"approach: {f.reason}")
        s, pos = await run.position()
        for k in range(8):
            r = await run.m.aim.look_to(Facing((s.facing.yaw if s.facing else 0.0) + 45.0 * k, -8.0), tol_deg=4.0, stepping=False)
            run.keep(r)
            s2 = await run.snap(F3, DETECTIONS)
            dets = s2.detections_of(STRUCTURE_BASTION)
            if not dets:
                continue
            call = classify_bastion(dets, types, counts, min_confidence=floor)
            if call.confident or (best is not None and max(dd.confidence for dd in dets) > best[1].confidence):
                d = max(dets, key=lambda d: d.confidence)
                best = (call, d, s2)
                run.add_evidence([s2.detection_evidence(f"bastion seen closer: {d.tags}")])
            if call.confident:
                break
    if not seen_any or best is None:
        raise SkillFailure("nether.no_bastion_in_view", "no bastion detection from here", partial=bool(run.evidence))
    call, d, s = best
    f = s.facing
    yaw = d.world_yaw if d.world_yaw is not None else ((f.yaw + (d.yaw_offset_deg or 0.0)) if f is not None else None)
    eid = None
    if yaw is not None and d.distance_est is not None:
        where = bearing_point(pos, yaw, d.distance_est)
        eid = run.propose(s, CoordKind.BASTION, where, confidence=0.6, attrs={"bastion_type": call.bastion_type, "rampart_count": call.rampart_count, "has_bridge": call.has_bridge, "candidates": list(call.candidates), "bearing_yaw": round(yaw, 1), "method": "detection"})
    run.publish(BastionClassified(skill=run.name, bastion_type=call.bastion_type, confident=call.confident, rampart_count=call.rampart_count, has_bridge=call.has_bridge, candidates=tuple(call.candidates), bearing_yaw=yaw, entry_id=eid))
    run.data.update({"bastion_type": call.bastion_type, "confident": call.confident, "candidates": list(call.candidates), "rampart_count": call.rampart_count})
    if not call.confident:
        raise SkillFailure("nether.bastion_type_unknown", f"candidates {list(call.candidates)} (ramparts seen: {call.rampart_count})", partial=True)
    return run.succeeded(f"bastion type {call.bastion_type}" + (" (leave: gate.bastion.stables_skip)" if call.bastion_type == "stables" else ""))


BASTION_CLASSIFY = NetherSkill(
    make_spec(
        NAME_CLASSIFY,
        "Classify a bastion from outside: three ramparts = Stables (leave), bridge = Bridge, else Housing/Treasure",
        ClassifyParams,
        600,
        2400,
        tags=(),
        risk=RiskClass.SAFE,
        phases=("pearls",),
        preconditions=(IN_NETHER,),
        milestones=("pearls.bastion_type_known",),
    ),
    _classify,
)


# --- mining gold from outside -----------------------------------------------------------------------------------------


async def approach_bastion(run: NetherRun) -> None:
    """Walk toward the bastion (its coordinate entry, else a bastion detection) until within
    ``approach_bastion_blocks`` of it."""
    s, pos = await run.position()
    target: Vec3 | None = None
    e = current_bastion(run, pos)
    if e is not None:
        target = e.pos
    else:
        base = s.facing.yaw if s.facing is not None else 0.0
        for k in range(8):
            r = await run.m.aim.look_to(Facing(base + 45.0 * k, -5.0), tol_deg=4.0, stepping=False)
            run.keep(r)
            s = await run.snap(F3, DETECTIONS)
            dets = s.detections_of(STRUCTURE_BASTION)
            if dets and s.facing is not None:
                d = max(dets, key=lambda d: d.confidence)
                yaw = d.world_yaw if d.world_yaw is not None else s.facing.yaw + (d.yaw_offset_deg or 0.0)
                target = bearing_point(pos, yaw, d.distance_est or run.ncfg.approach_bastion_blocks * 2)
                break
    if target is None:
        raise SkillFailure("nether.no_bastion_in_view", "no bastion recorded or in view to approach", partial=bool(run.evidence))
    d = pos.horizontal_distance(target)
    if d <= run.ncfg.approach_bastion_blocks:
        return
    k = (d - run.ncfg.approach_bastion_blocks) / d
    goal = Vec3(pos.x + (target.x - pos.x) * k, pos.y, pos.z + (target.z - pos.z) * k)
    await travel(run, goal, stop_blocks=3.0)


async def mine_visible_gold(run: NetherRun, cells: list[BlockPos], *, min_y: int, limit: int) -> int:
    """Mine the gold blocks in ``cells`` that are within reach from here and not below ``min_y``."""
    tool = await best_pickaxe(run)
    mined = 0
    for cell in cells:
        if mined >= limit or cell.y < min_y:
            continue
        s, pos = await run.position()
        if run.mc.eye(pos).distance(cell.center()) > run.mc.facts.block_reach:
            continue
        if await mine_gold_cell(run, cell, tool=tool):
            mined += 1
    return mined


async def gold_blocks_held(run: NetherRun) -> int:
    return (await read_inventory(run)).get((GOLD_BLOCK, None), 0)


class ChaliceParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pillar_blocks: int | None = Field(None, ge=1, le=4)
    max_blocks: int | None = Field(None, ge=1, le=64)


async def _chalice(run: NetherRun, p: ChaliceParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    t = known_type(run, pos)
    if t is not None and t != "bridge":
        raise SkillFailure("nether.not_a_bridge", f"the bastion here is classified {t}")
    held0 = await gold_blocks_held(run)
    target = p.max_blocks or run.nf.chalice_gold_blocks
    cells = await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(-10.0, 10.0, 30.0), limit=target)
    if not cells:
        await approach_bastion(run)
        cells = await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(-10.0, 10.0, 30.0), limit=target)
    if not cells:
        raise SkillFailure("nether.no_reachable_gold", "no gold block seen from here", partial=bool(run.evidence))
    # the chalice: the cluster around the nearest gold block; stand beside it on the outer side
    first = cells[0]
    cluster = [c for c in cells if max(abs(c.x - first.x), abs(c.z - first.z)) <= 4 and abs(c.y - first.y) <= 1]
    cx = sum(c.x for c in cluster) / len(cluster)
    cz = sum(c.z for c in cluster) / len(cluster)
    level = min(c.y for c in cluster)
    away = Heading.from_yaw(yaw_to(Vec3(cx + 0.5, pos.y, cz + 0.5), pos))
    edge = max(abs(c.x - cx) if away.dx else abs(c.z - cz) for c in cluster)
    stand = Vec3(cx + 0.5 + away.dx * (edge + 1.5), pos.y, cz + 0.5 + away.dz * (edge + 1.5))
    run.require(await travel_to(run, stand, tol=0.6))
    s, here = await run.position()
    rise = max(0, level - feet_block(here).y)
    pillar = min(p.pillar_blocks or run.ncfg.chalice_pillar_blocks, max(rise, 1)) if rise else 0
    if pillar:
        r = await run.m.move.pillar_up(pillar, await Builder(run, materials=run.ncfg.building_blocks).material())
        run.keep(r)
        if not r.ok and not r.partial:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    s, here = await run.position()
    mined = await mine_visible_gold(run, cluster, min_y=feet_block(here).y - 1, limit=target)
    # step onto the pedestal for the far blocks and the drops (same level, sneaking)
    remaining = [c for c in cluster if await _still_gold(run, c)]
    for c in remaining:
        if mined >= target:
            break
        r = await run.m.move.walk_to(Vec3(c.x + 0.5, here.y, c.z + 0.5), 1.2, sneak=True)
        run.keep(r)
        mined += await mine_visible_gold(run, [c], min_y=feet_block(here).y - 1, limit=1)
    try:
        await collect_items(run, Vec3(cx + 0.5, here.y, cz + 0.5), radius=4.0, rounds=4, wanted=frozenset({GOLD_BLOCK}))
    except SkillFailure as f:
        if f.reason == "core.death":
            raise
        run.note(f"collect: {f.reason}")
    held = await gold_blocks_held(run)
    got = held - held0
    left = max(0, len(cluster) - mined)
    run.publish(GoldMined(skill=run.name, source="chalice", gold_blocks=got, nuggets=0, ingots_remaining_est=left * run.nf.ingots_per_block, exhausted=left == 0))
    run.data.update({"gold_blocks": got, "mined": mined, "cluster": len(cluster)})
    if got >= min(target, len(cluster)) and got > 0:
        return run.succeeded(f"{got} gold blocks from the chalice")
    if got > 0:
        raise SkillFailure("core.partial_progress", f"{got} of {len(cluster)} chalice gold blocks", partial=True)
    raise SkillFailure("nether.no_reachable_gold", f"mined {mined}, none picked up", partial=bool(run.evidence))


async def _still_gold(run: NetherRun, cell: BlockPos) -> bool:
    p = await probe_cell(run.mc, cell)
    return p.state is CellState.SOLID and p.block_id == GOLD_BLOCK


BRIDGE_CHALICE = NetherSkill(
    make_spec(
        NAME_CHALICE,
        "Bridge bastion: mine the 16-block gold chalice from a 3-block pillar outside, no piglin within the anger radius",
        ChaliceParams,
        3600,
        12_000,
        tags=("enter_bastion", "loot_bastion", "approach_piglins", "break_gold_block"),
        risk=RiskClass.MEDIUM,
        phases=("pearls",),
        preconditions=(IN_NETHER,),
    ),
    _chalice,
)


class ReachableParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_blocks: int | None = Field(None, ge=1, le=64)


async def _reachable(run: NetherRun, p: ReachableParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    t = known_type(run, pos)
    if t == "stables":
        raise SkillFailure("nether.stables", "the bastion is a Stables; it is left")
    held0 = await gold_blocks_held(run)
    limit = p.max_blocks or run.ncfg.reachable_gold_max
    floor_y = feet_block(pos).y - 1
    cells = [c for c in await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(-10.0, 15.0, 40.0), limit=limit) if c.y >= floor_y]
    if not cells:
        raise SkillFailure("nether.no_reachable_gold", "no gold block at or above this level in view", partial=bool(run.evidence))
    mined = 0
    for c in cells:
        if mined >= limit:
            break
        s, here = await run.position()
        if run.mc.eye(here).distance(c.center()) > run.mc.facts.block_reach:
            # walk along this level only (never down: the walk refuses drops beyond the voluntary limit)
            goal = Vec3(c.x + 0.5, here.y, c.z + 0.5)
            r = await run.m.move.walk_to(goal, 2.5, sneak=True)
            run.keep(r)
            s, here = await run.position()
            if feet_block(here).y < floor_y + 1:
                run.note("walked below the start level: stopped")
                break
        mined += await mine_visible_gold(run, [c], min_y=floor_y, limit=1)
    try:
        s, here = await run.position()
        await collect_items(run, here, radius=4.0, rounds=3, wanted=frozenset({GOLD_BLOCK}))
    except SkillFailure as f:
        if f.reason == "core.death":
            raise
    got = await gold_blocks_held(run) - held0
    run.publish(GoldMined(skill=run.name, source="reachable", gold_blocks=got, nuggets=0, ingots_remaining_est=None, exhausted=got == 0))
    run.data.update({"gold_blocks": got, "mined": mined})
    if got > 0:
        return run.succeeded(f"{got} reachable gold blocks")
    raise SkillFailure("nether.no_reachable_gold", f"mined {mined}, none picked up", partial=bool(run.evidence))


REACHABLE_GOLD = NetherSkill(
    make_spec(
        NAME_REACHABLE,
        "Housing/Treasure: take only gold reachable without descending among piglins (never the treasure room)",
        ReachableParams,
        2400,
        9600,
        tags=("enter_bastion", "loot_bastion", "approach_piglins", "break_gold_block"),
        risk=RiskClass.MEDIUM,
        phases=("pearls",),
        preconditions=(IN_NETHER,),
    ),
    _reachable,
)

__all__ = ["BASTION_CLASSIFY", "BRIDGE_CHALICE", "REACHABLE_GOLD", "current_bastion", "known_type", "mine_visible_gold"]
