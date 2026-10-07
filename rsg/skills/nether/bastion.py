"""Bastions from outside: ``nether.bastion_classify``, ``nether.bridge_chalice``, ``nether.reachable_gold``.

``nether.bastion_classify``: look at the bastion from outside (toward its recorded bearing, else
all round) and decide the type from what the detector shows (:func:`~rsg.skills.nether.reading.
classify_bastion` with the fact ``bastion.rampart_count``): three ramparts are Stables (leave),
the bridge piece is Bridge, two adjacent ramparts are Housing or Treasure (undecided between
them). Looks are pooled only across separate viewpoints and never across disagreeing types
(:func:`~rsg.skills.nether.reading.pooled_bastion_detection`); a call is confident only at the
risk policy's perception floor. The call is published (``nether.bastion_classified`` with its
confidence -> the ``nether.bastion_type`` signal) and proposed on a BASTION coordinate entry.
Walking closer to read the type brings the player toward the bastion's piglins, so the skill
declares ``approach_piglins`` (gate.piglin.gold_before_view: boots first).

``nether.bridge_chalice``: at a classified Bridge only (an unclassified bastion is refused:
``nether.bastion_type_unknown``). Find the gold blocks of the chalice (block detections read off
the F3 targeted-block line), walk to the column touching the chalice pedestal from outside the
bastion (:func:`~rsg.skills.nether.geometry.outside_route` keeps the route off the bastion until
the chalice side), pillar up at least ``chalice_pillar_blocks`` (three by default: bastion melee
mobs cannot reach) and to the gold level, mine every gold block in reach, step onto the pedestal
for the rest and the drops, read the inventory and retreat ``retreat_after_gold_blocks`` from the
cluster. Every break needs a full look-round without a piglin within the anger radius taken since
the last walk (:class:`~rsg.skills.nether.gold.PiglinSweep`: gold anger needs no line of sight)
and a clear current view. ``nether.reachable_gold`` (a classified Housing or Treasure): the same
mining without a pillar and without ever going below the current level (never the treasure
room, never down among piglins), then the same retreat.

Both publish ``nether.gold_mined`` (the ``nether.bastion_gold`` signal).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.observation import Detection
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, yaw_to
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.primitives.blocks import CellState, probe_cell
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder, walk_off
from rsg.skills.survival.common import collect_items, read_inventory, travel_to

from .base import DETECTIONS, F3, IN_NETHER, NetherRun, NetherSkill, make_spec
from .events import BastionClassified, GoldMined
from .geometry import bearing_point, outside_route
from .gold import GOLD_BLOCK, PiglinSweep, best_pickaxe, find_blocks, mine_gold_cell
from .reading import STRUCTURE_BASTION, classify_bastion, pooled_bastion_detection
from .travel import travel

NAME_CLASSIFY = "nether.bastion_classify"
NAME_CHALICE = "nether.bridge_chalice"
NAME_REACHABLE = "nether.reachable_gold"
GOLD_DET = "block.minecraft.gold_block"


def current_bastion(run: NetherRun, pos: Vec3) -> CoordEntry | None:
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


async def _look_for_bastions(run: NetherRun, yaws: list[float], sightings: list[tuple[Detection, Snapshot]]) -> None:
    """Turn to each yaw (camera slightly up) and keep the most confident bastion detection of each look."""
    for yaw in yaws:
        r = await run.m.aim.look_to(Facing(yaw, -8.0), tol_deg=4.0, stepping=False)
        run.keep(r)
        s = await run.snap(F3, DETECTIONS)
        dets = s.detections_of(STRUCTURE_BASTION)
        if dets:
            d = max(dets, key=lambda d: d.confidence)
            sightings.append((d, s))
            run.add_evidence([s.detection_evidence(f"bastion seen: {d.tags} (confidence {d.confidence:.2f})")])


def settled(pooled: Detection | None, decide: float, stables_ramparts: int | None) -> bool:
    """No more looking needed: a confident read, or any Stables read (``stables_ramparts``, the
    fact ``bastion.rampart_count``, or more ramparts seen: leaving is always safe)."""
    if pooled is None:
        return False
    if pooled.confidence >= decide:
        return True
    if stables_ramparts is None:
        return False
    for t in pooled.tags:
        n = t[len("rampart_count:"):] if t.startswith("rampart_count:") else ""
        if n.isdigit() and int(n) >= stables_ramparts:
            return True
    return False


def pool_sightings(run: NetherRun, sightings: list[tuple[Detection, Snapshot]]) -> Detection | None:
    """The sightings pooled across separate viewpoints (a quarter probe step apart) and only
    while they agree on the type (:func:`~rsg.skills.nether.reading.pooled_bastion_detection`)."""
    types = run.nf.bastion_types
    counts = {t: run.nf.rampart_count(t) or 0 for t in types}
    return pooled_bastion_detection(
        (d for d, _ in sightings),
        positions=[s.position for _, s in sightings],
        min_separation=run.ncfg.probe_step_blocks / 4.0,
        types=types,
        rampart_counts=counts,
    )


async def _classify(run: NetherRun, p: ClassifyParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    entry = current_bastion(run, pos)
    floor = p.min_confidence if p.min_confidence is not None else run.ncfg.classify_min_confidence
    decide = max(floor, run.risk.min_perception_confidence)
    yaws: list[float] = []
    if entry is not None:
        bearing = entry.attrs.get("bearing_yaw")
        yaws.append(float(bearing) if isinstance(bearing, (int, float)) else yaw_to(pos, entry.pos))
    base = s.facing.yaw if s.facing is not None else 0.0
    yaws += [base + 45.0 * k for k in range(8)]
    types = run.nf.bastion_types
    counts = {t: run.nf.rampart_count(t) or 0 for t in types}
    sightings: list[tuple[Detection, Snapshot]] = []
    await _look_for_bastions(run, yaws, sightings)
    pooled = pool_sightings(run, sightings)
    viewpoints = 1
    if sightings and not settled(pooled, decide, counts.get("stables") or None):
        # seen, but too small or too hidden to read: walk closer and look again; then from the
        # side, a quarter probe step either way (each viewpoint an independent look)
        try:
            await approach_bastion(run)
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"approach: {f.reason}")
        s, pos = await run.position()
        base = s.facing.yaw if s.facing is not None else 0.0
        await _look_for_bastions(run, [base + 45.0 * k for k in range(8)], sightings)
        pooled = pool_sightings(run, sightings)
        viewpoints += 1
        target = current_bastion(run, pos)
        toward = yaw_to(pos, target.pos) if target is not None else (yaw_to(pos, bearing_point(pos, sightings[-1][0].world_yaw, 10.0)) if sightings[-1][0].world_yaw is not None else base)
        side = run.ncfg.probe_step_blocks / 4.0
        for sign in (1.0, -1.0):
            if viewpoints >= run.ncfg.classify_viewpoints or settled(pooled, decide, counts.get("stables") or None):
                break
            lateral = bearing_point(pos, toward + 90.0 * sign, side)
            try:
                await travel(run, lateral, stop_blocks=2.0)
            except SkillFailure as f:
                if f.reason == "core.death":
                    raise
                run.note(f"side viewpoint: {f.reason}")
                continue
            s, here = await run.position()
            base = s.facing.yaw if s.facing is not None else 0.0
            await _look_for_bastions(run, [toward, *(base + 45.0 * k for k in range(8))], sightings)
            pooled = pool_sightings(run, sightings)
            viewpoints += 1
    run.data["viewpoints"] = viewpoints
    if not sightings or pooled is None:
        raise SkillFailure("nether.no_bastion_in_view", "no bastion detection from here", partial=bool(run.evidence))
    call = classify_bastion([pooled], types, counts, min_confidence=floor)
    # a call drives the gates (stables_skip, the chalice): confident only at the risk policy's
    # perception floor; a lower one is published with its own confidence (the gates stay closed)
    confident = call.confident and pooled.confidence >= decide
    run.data["pooled_confidence"] = round(pooled.confidence, 3)
    run.data["sightings"] = len(sightings)
    d, s = max(sightings, key=lambda t: (t[0].distance_est is not None, t[0].confidence))
    s_pos = s.position or pos
    f = s.facing
    yaw = d.world_yaw if d.world_yaw is not None else ((f.yaw + (d.yaw_offset_deg or 0.0)) if f is not None else None)
    eid = None
    if yaw is not None and d.distance_est is not None:
        where = bearing_point(s_pos, yaw, d.distance_est)
        # the entry carries the type only when it may drive decisions (a confident call, or any
        # Stables call: leaving is always safe); a guess is kept apart
        recorded = call.bastion_type if (confident or call.bastion_type == "stables") else "unknown"
        eid = run.propose(s, CoordKind.BASTION, where, confidence=0.6, attrs={"bastion_type": recorded, "bastion_type_guess": call.bastion_type, "type_confidence": round(pooled.confidence, 3), "rampart_count": call.rampart_count, "has_bridge": call.has_bridge, "candidates": list(call.candidates), "bearing_yaw": round(yaw, 1), "method": "detection"})
    run.publish(BastionClassified(skill=run.name, bastion_type=call.bastion_type, confident=confident, rampart_count=call.rampart_count, has_bridge=call.has_bridge, candidates=tuple(call.candidates), bearing_yaw=yaw, entry_id=eid, confidence=round(pooled.confidence, 3)))
    run.data.update({"bastion_type": call.bastion_type, "confident": confident, "candidates": list(call.candidates), "rampart_count": call.rampart_count})
    if call.bastion_type == "stables":
        # leaving is the safe action whatever the confidence: a Stables read is acted on
        return run.succeeded(f"bastion read as Stables (confidence {pooled.confidence:.2f}): leave (gate.bastion.stables_skip)")
    if not confident:
        raise SkillFailure("nether.bastion_type_unknown", f"candidates {list(call.candidates)} (ramparts seen: {call.rampart_count}, pooled confidence {pooled.confidence:.2f} over {len(sightings)} looks)", partial=True)
    return run.succeeded(f"bastion type {call.bastion_type}" + (" (leave: gate.bastion.stables_skip)" if call.bastion_type == "stables" else ""))


BASTION_CLASSIFY = NetherSkill(
    make_spec(
        NAME_CLASSIFY,
        "Classify a bastion from outside: three ramparts = Stables (leave), bridge = Bridge, else Housing/Treasure",
        ClassifyParams,
        2400,
        6000,
        tags=("approach_piglins",),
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


async def still_gold(run: NetherRun, cell: BlockPos) -> bool | None:
    """Is ``cell`` (still) a gold block? Read off the F3 targeted-block line; None when unseen."""
    p = await probe_cell(run.mc, cell)
    if p.state is CellState.SOLID:
        return p.block_id == GOLD_BLOCK
    if p.state in (CellState.EMPTY, CellState.FLUID):
        return False
    return None


@dataclass
class GoldMiner:
    """Mines a cluster of gold blocks outward from the seeds, one exact cell at a time.

    Each mined cell's four horizontal neighbours and the cell above are probed and queued when
    they are gold (the chalice's inner blocks cannot be seen from outside, only reached), never
    below ``min_y`` (never down among piglins). Out of reach, the miner sneaks toward the nearest
    queued cell at its own level (sneaking keeps it on the pedestal). Every break goes through
    :func:`~rsg.skills.nether.gold.mine_gold_cell` with the miner's
    :class:`~rsg.skills.nether.gold.PiglinSweep`: a full look-round without a piglin within the
    anger radius before the first break, again after every walk and when the last one is older
    than ``piglin_sweep_ticks``, and a clear current view.
    """

    run: NetherRun
    min_y: int
    limit: int
    mined: int = 0
    queue: list[BlockPos] = field(default_factory=list)
    seen: set[BlockPos] = field(default_factory=set)
    walks: int = 0
    tries: dict[BlockPos, int] = field(default_factory=dict)
    max_tries: int = 3
    sweep: PiglinSweep | None = None

    def __post_init__(self) -> None:
        if self.sweep is None:
            self.sweep = PiglinSweep(self.run)

    def retry_later(self, c: BlockPos) -> None:
        """Put ``c`` back at the end of the queue (unseen from here, or not reached yet), a few times."""
        n = self.tries.get(c, 0) + 1
        self.tries[c] = n
        if n < self.max_tries:
            self.queue.append(c)

    def add(self, cells: list[BlockPos]) -> None:
        for c in cells:
            if c not in self.seen and c.y >= self.min_y:
                self.seen.add(c)
                self.queue.append(c)

    async def run_until_done(self, *, max_walks: int = 24) -> int:
        run = self.run
        tool = await best_pickaxe(run)
        reach = run.mc.facts.block_reach - 0.25
        while self.queue and self.mined < self.limit:
            s, pos = await run.position()
            eye = run.mc.eye(pos)
            self.queue.sort(key=lambda c: eye.distance(c.center()))
            c = self.queue.pop(0)
            if eye.distance(c.center()) <= reach:
                state = await still_gold(run, c)
                if state is False:
                    continue
                if state is True:
                    if await mine_gold_cell(run, c, tool=tool, sweep=self.sweep):
                        self.mined += 1
                        nbrs = [c.offset(1, 0, 0), c.offset(-1, 0, 0), c.offset(0, 0, 1), c.offset(0, 0, -1), c.offset(0, 1, 0)]
                        self.add([n for n in nbrs if n not in self.seen and n.y >= self.min_y and await still_gold(run, n) is True])
                    else:
                        self.retry_later(c)
                    continue
            # out of reach, or hidden behind other blocks from here: step closer at this level
            if self.walks >= max_walks:
                break
            self.walks += 1
            r = await run.m.move.walk_to(Vec3(c.x + 0.5, pos.y, c.z + 0.5), 1.6, sneak=True)
            run.keep(r)
            if self.sweep is not None:
                self.sweep.invalidate()  # moved: turn round again before the next break
            _, after = await run.position()
            if feet_block(after).y < self.min_y:
                run.note("stepped below the gold level: stopped")
                break
            if after.distance(pos) < 0.2:
                self.retry_later(c)  # no progress toward it from here
            else:
                self.queue.append(c)
        return self.mined


async def collect_gold(run: NetherRun, cluster: list[BlockPos]) -> None:
    """Pick up the dropped gold blocks: first sneak over the mined cells at the level the player
    mined from (drops on the pedestal are within pick-up reach of its cells; sneaking keeps the
    player on it), then look round the cluster's centre for drops that fell (the walk primitive
    refuses drops past the voluntary-drop limit, lava and voids)."""
    s, here = await run.position()
    level = feet_block(here).y
    top = sorted({(c.x, c.z) for c in cluster if c.y == level}, key=lambda xz: (xz[0] - here.x) ** 2 + (xz[1] - here.z) ** 2)
    for x, z in top:
        r = await run.m.move.walk_to(Vec3(x + 0.5, here.y, z + 0.5), 0.45, sneak=True)
        run.keep(r)
        if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        _, now = await run.position()
        if feet_block(now).y < level:
            break  # stepped off: the rest is collected from below
    cx = sum(c.x for c in cluster) / len(cluster) + 0.5
    cz = sum(c.z for c in cluster) / len(cluster) + 0.5
    for i in range(2):
        try:
            s, here = await run.position()
            center = here if i == 0 else Vec3(cx, here.y, cz)
            await collect_items(run, center, radius=5.0, rounds=8, wanted=frozenset({GOLD_BLOCK}))
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"collect: {f.reason}")


async def collect_below(run: NetherRun, cluster: list[BlockPos], outside: BlockPos, *, want: int, held0: int) -> int:
    """Drops that fell off the pedestal to the floor cannot be reached from up there (the sneak
    edge guard never steps off): step down outside the pillar when still up (a drop within the
    voluntary-drop limit, unsneaked only on a fresh hazard read; mining is over), then collect
    from each side of the cluster in turn (the pedestal hides the far side), nearest side first,
    until ``want`` blocks are held above ``held0``. Returns the blocks gained."""
    s, here = await run.position()
    if feet_block(here).y > outside.y:
        r = await walk_off(run, outside, tol=0.3)
        if not r.ok:
            if r.reason in ("core.death", "motor.f3_unreadable"):
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            run.note(f"step down for the drops: {r.reason}")
            return await gold_blocks_held(run) - held0
    s, here = await run.position()
    x0, x1 = min(c.x for c in cluster), max(c.x for c in cluster) + 1
    z0, z1 = min(c.z for c in cluster), max(c.z for c in cluster) + 1
    cx, cz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
    sides = [Vec3(x0 - 1.5, here.y, cz), Vec3(x1 + 1.5, here.y, cz), Vec3(cx, here.y, z0 - 1.5), Vec3(cx, here.y, z1 + 1.5)]
    got = await gold_blocks_held(run) - held0
    for side in sorted(sides, key=lambda p: p.horizontal_distance(here)):
        if got >= want:
            break
        try:
            await collect_items(run, side, radius=4.0, rounds=4, wanted=frozenset({GOLD_BLOCK}))
        except SkillFailure as f:
            if f.reason == "core.death":
                raise
            run.note(f"collect below: {f.reason}")
        got = await gold_blocks_held(run) - held0
    return got


async def gold_blocks_held(run: NetherRun) -> int:
    return (await read_inventory(run)).get((GOLD_BLOCK, None), 0)


class ChaliceParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pillar_blocks: int | None = Field(None, ge=1, le=4)
    max_blocks: int | None = Field(None, ge=1, le=64)
    allow_unclassified: bool = False
    """Validation runs only: mine without a classified Bridge (never offered by the generator)."""


def chalice_stand(cluster: list[BlockPos], here: Vec3) -> tuple[Vec3, Heading]:
    """The point beside the cluster on the player's side: the centre of the column touching its
    edge along the cardinal heading toward the player (the pillar goes up there, so the pedestal
    top can be stepped onto once the near blocks are mined), and that heading."""
    cx = sum(c.x for c in cluster) / len(cluster) + 0.5
    cz = sum(c.z for c in cluster) / len(cluster) + 0.5
    away = Heading.from_yaw(yaw_to(Vec3(cx, here.y, cz), here))
    if away.dx:
        edge = max(c.x + 0.5 - cx for c in cluster) if away.dx > 0 else max(cx - (c.x + 0.5) for c in cluster)
    else:
        edge = max(c.z + 0.5 - cz for c in cluster) if away.dz > 0 else max(cz - (c.z + 0.5) for c in cluster)
    return Vec3(cx + away.dx * (edge + 1.0), here.y, cz + away.dz * (edge + 1.0)), away


def pillar_height(rise: int, want: int, *, extra: int = 2) -> int:
    """Blocks to pillar beside the chalice: at least ``want`` (the anti-melee height) and up to
    the gold level, never more than ``extra`` above ``want`` (higher gold is within reach)."""
    return max(want, min(rise, want + extra))


def cluster_centre(cluster: list[BlockPos], y: float) -> Vec3:
    return Vec3(sum(c.x for c in cluster) / len(cluster) + 0.5, y, sum(c.z for c in cluster) / len(cluster) + 0.5)


def require_type(run: NetherRun, pos: Vec3, allowed: frozenset[str], *, override: bool) -> str | None:
    """The classified type of the bastion here, refusing a Stables always, an unclassified one
    (``nether.bastion_type_unknown``) unless ``override``, and any type outside ``allowed``
    (``nether.not_a_bridge`` for the chalice)."""
    t = known_type(run, pos)
    if t == "stables":
        raise SkillFailure("nether.stables", "the bastion is a Stables; it is left")
    if t is None:
        if override:
            run.note("bastion type unknown: mining by explicit override (validation)")
            return None
        raise SkillFailure("nether.bastion_type_unknown", "no confident classification of the bastion here (nether.bastion_classify first)")
    if t not in allowed:
        raise SkillFailure("nether.not_a_bridge" if allowed == frozenset({"bridge"}) else "nether.bastion_type_unknown", f"the bastion here is classified {t}")
    return t


async def walk_route(run: NetherRun, route: list[Vec3], *, tol: float) -> None:
    """Walk the waypoints in order (the survival travel), the last one to ``tol``."""
    for i, wp in enumerate(route):
        last = i == len(route) - 1
        run.require(await travel_to(run, wp, tol=tol if last else 1.5))


async def retreat_from(run: NetherRun, centre: Vec3, outside: Vec3) -> None:
    """Walk out to ``retreat_after_gold_blocks`` from the mined cluster, on the side the player
    came from (``outside``: the stand, away from the bastion), since piglins behind walls within
    the anger radius were never in view. Best effort: a refused walk is noted."""
    dist = run.ncfg.retreat_after_gold_blocks
    if dist <= 0:
        return
    s, here = await run.position()
    d = outside.horizontal_distance(centre)
    if d < 1e-3:
        yaw = s.facing.yaw if s.facing is not None else 0.0
        dx, dz = -math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
    else:
        dx, dz = (outside.x - centre.x) / d, (outside.z - centre.z) / d
    goal = Vec3(centre.x + dx * (dist + d), here.y, centre.z + dz * (dist + d))
    try:
        run.require(await travel_to(run, goal, tol=3.0))
        run.data["retreated"] = True
    except SkillFailure as f:
        if f.reason == "core.death":
            raise
        run.data["retreated"] = False
        run.note(f"retreat: {f.reason}")


async def _chalice(run: NetherRun, p: ChaliceParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    require_type(run, pos, frozenset({"bridge"}), override=p.allow_unclassified)
    held0 = await gold_blocks_held(run)
    target = p.max_blocks or run.nf.chalice_gold_blocks
    cells = await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(-20.0, -5.0, 15.0), limit=target)
    if not cells:
        await approach_bastion(run)
        cells = await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(-20.0, -5.0, 15.0), limit=target)
        s, pos = await run.position()
    if not cells:
        raise SkillFailure("nether.no_reachable_gold", "no gold block seen from here", partial=bool(run.evidence))
    first = cells[0]
    cluster = [c for c in cells if max(abs(c.x - first.x), abs(c.z - first.z)) <= 4 and abs(c.y - first.y) <= 1]
    level = min(c.y for c in cluster)
    stand, away = chalice_stand(cluster, pos)
    # from outside: the route keeps off the bastion until the chalice side
    bastion = current_bastion(run, pos)
    route = outside_route(pos, Vec3(stand.x, pos.y, stand.z), bastion.pos if bastion is not None else None, run.ncfg.approach_bastion_blocks)
    run.data["approach_waypoints"] = len(route)
    await walk_route(run, route, tol=0.6)
    # the pillar must go up in the column touching the pedestal (a gap would strand the miner)
    run.keep(await run.m.move.center(BlockPos(math.floor(stand.x), feet_block(pos).y, math.floor(stand.z))))
    s, here = await run.position()
    floor_y = feet_block(here).y
    want = p.pillar_blocks or run.ncfg.chalice_pillar_blocks
    n = pillar_height(level - floor_y, want)
    r = await run.m.move.pillar_up(n, await Builder(run, materials=run.ncfg.building_blocks).material())
    run.keep(r)
    if not r.ok and not r.partial:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    s, here = await run.position()
    run.data["mined_from_y"] = feet_block(here).y
    if feet_block(here).y - floor_y < want:
        raise SkillFailure("nether.no_reachable_gold", f"the pillar reached {feet_block(here).y - floor_y} of {want} blocks: no mining below the anti-melee height", partial=bool(run.evidence))
    miner = GoldMiner(run, min_y=level, limit=target)
    miner.add(cluster)
    # from up here the top layer is in view: add what the climb revealed
    miner.add([c for c in await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(20.0, 45.0), limit=target) if c.y >= level])
    mined = await miner.run_until_done()
    await collect_gold(run, cluster)
    got = await gold_blocks_held(run) - held0
    if mined and got < mined:
        got = await collect_below(run, cluster, BlockPos(math.floor(stand.x) + away.dx, floor_y, math.floor(stand.z) + away.dz), want=mined, held0=held0)
    left = max(0, len(miner.seen) - mined)
    run.publish(GoldMined(skill=run.name, source="chalice", gold_blocks=got, nuggets=0, ingots_remaining_est=left * run.nf.ingots_per_block, exhausted=not miner.queue))
    run.data.update({"gold_blocks": got, "mined": mined, "seen": len(miner.seen), "piglin_sweeps": miner.sweep.sweeps if miner.sweep else 0})
    if mined:
        await retreat_from(run, cluster_centre(cluster, here.y), stand)
    if got >= target:
        return run.succeeded(f"{got} gold blocks from the chalice")
    if got > 0:
        raise SkillFailure("core.partial_progress", f"{got} of {target} chalice gold blocks ({mined} mined, {len(miner.seen)} seen, {len(miner.queue)} left, {miner.walks} walks)", partial=True)
    raise SkillFailure("nether.no_reachable_gold", f"mined {mined}, none picked up", partial=bool(run.evidence))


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
    allow_unclassified: bool = False
    """Validation runs only: mine without a classified Housing or Treasure."""


REACHABLE_TYPES = frozenset({"housing", "treasure", "bridge"})
"""Bastion types whose reachable gold may be taken (never a Stables)."""


async def _reachable(run: NetherRun, p: ReachableParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    require_type(run, pos, REACHABLE_TYPES, override=p.allow_unclassified)
    held0 = await gold_blocks_held(run)
    limit = p.max_blocks or run.ncfg.reachable_gold_max
    floor_y = feet_block(pos).y
    cells = [c for c in await find_blocks(run, GOLD_DET, GOLD_BLOCK, pitches=(-10.0, 15.0, 40.0), limit=limit) if c.y >= floor_y]
    if not cells:
        raise SkillFailure("nether.no_reachable_gold", "no gold block at or above this level in view", partial=bool(run.evidence))
    miner = GoldMiner(run, min_y=floor_y, limit=limit)
    miner.add(cells)
    mined = await miner.run_until_done()
    await collect_gold(run, cells)
    got = await gold_blocks_held(run) - held0
    run.publish(GoldMined(skill=run.name, source="reachable", gold_blocks=got, nuggets=0, ingots_remaining_est=None, exhausted=got == 0))
    run.data.update({"gold_blocks": got, "mined": mined, "piglin_sweeps": miner.sweep.sweeps if miner.sweep else 0})
    if mined:
        await retreat_from(run, cluster_centre(cells, pos.y), pos)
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

__all__ = ["BASTION_CLASSIFY", "BRIDGE_CHALICE", "GoldMiner", "REACHABLE_GOLD", "chalice_stand", "cluster_centre", "current_bastion", "known_type", "pillar_height", "pool_sightings", "require_type", "retreat_from", "still_gold"]
