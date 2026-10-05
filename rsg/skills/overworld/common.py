"""Shared Overworld actions on top of the motor primitives and the survival building blocks.

* inventory: :func:`count_of` (hotbar, else the verified ledger), :func:`best_tool` (fact
  ``block.preferred_tool`` plus the config's tool ranking, never a sword);
* looking: :func:`sweep_checked` turns the camera and keeps the detections it saw with
  estimated positions *and* how many captures had the detection channel unreadable (an
  unreadable capture is never "nothing there"); :func:`sweep` is its list-only form, which
  raises ``overworld.perception_unknown`` when every capture was unreadable; :func:`locate_block` centres a block detection and reads its exact cell off the F3
  targeted-block line (the detector's distance is only an estimate);
* moving: :func:`approach` (segmented, with detours: the survival module's ``travel_to``),
  :func:`walk_through` (a walk that breaks soft blocks such as planks or leaves in the way, never
  underfoot or overhead), :func:`reach_cell` (a stand from which a cell can be clicked);
* blocks and loot: :func:`break_block` (best tool, the motor's refusals and lava check),
  :func:`loot_chest` (open, take the wanted loot by screen counts, close), :func:`collect` (walk
  over dropped items).

Everything is verified from perception afterwards; nothing assumes a block, an item or a count.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass
from typing import Iterable

from rsg.core.observation import Detection, ObsChannel
from rsg.core.units import BlockPos, Facing, Vec3, wrap_degrees, yaw_to
from rsg.motor import MotorAbort, MotorResult
from rsg.motor.context import F3, HUD, SCREEN
from rsg.motor.geometry import feet_block
from rsg.motor.primitives.blocks import CellState, aim_at_block
from rsg.motor.reflexes.skills import estimate_position
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.chests import close_screen, container_counts, open_chest
from rsg.skills.survival.common import collect_items, travel_to
from rsg.skills.survival.items import ItemKey

from .base import FieldRun

DETECTIONS = ObsChannel.DETECTIONS
DEATHLY = frozenset({"core.death", "motor.took_damage", "motor.fell", "motor.f3_unreadable"})
SOFT_TOOL_KINDS = frozenset({"axe", "shovel", "hoe"})
"""Blocks :func:`walk_through` may break out of the way (wood, dirt, leaves, hay; never stone
walls it could use for cover, never containers)."""


# --- inventory -------------------------------------------------------------------------------------------------------


async def count_of(run: FieldRun, item: str, variant: str | None = None) -> int | None:
    """Count of ``item``: the larger of the hotbar read and the verified ledger (None if both unknown)."""
    s = await run.snap(HUD)
    hb = s.hotbar_count(item, variant)
    led = run.view.inventory.count(item, variant)
    if hb is None and led is None:
        return None
    return max(hb or 0, led or 0)


async def held_any(run: FieldRun, items: Iterable[str]) -> str | None:
    """The first of ``items`` in the hotbar or the verified inventory."""
    s = await run.snap(HUD)
    for it in items:
        if s.hotbar_index_of(it, any_variant=True) is not None or run.view.inventory.count(it):
            return it
    return None


async def best_tool(run: FieldRun, block_id: str | None) -> str | None:
    """The best held tool for ``block_id`` (fact block.preferred_tool), None for none."""
    kind = run.ff.tool_kind(block_id)
    if kind is None:
        return None
    return await held_any(run, run.ocfg.tools_by_kind.get(kind, ()))


async def weapon(run: FieldRun) -> str | None:
    """The best held melee weapon (axes only: gate.weapon.no_sword)."""
    return await held_any(run, run.ocfg.weapons)


# --- looking ------------------------------------------------------------------------------------------------------------


@dataclass
class Seen:
    det: Detection
    pos: Vec3 | None
    yaw: float | None
    pitch: float | None


@dataclass
class SweepResult:
    """What a camera sweep saw: the matching detections, and how many of its captures had the
    detection channel readable at all (``unknown`` captures saw nothing, which is not absence)."""

    seen: list[Seen]
    captures: int
    unknown: int

    @property
    def readable(self) -> int:
        return self.captures - self.unknown

    @property
    def blind(self) -> bool:
        """Every capture had the detection channel unreadable: the sweep observed nothing."""
        return self.captures > 0 and self.unknown == self.captures


async def sweep_checked(run: FieldRun, *, pitches: Iterable[float], step_deg: float, prefixes: tuple[str, ...], center_yaw: float | None = None, span_deg: float = 360.0) -> SweepResult:
    """Turn the camera and keep every detection whose class starts with one of ``prefixes``,
    counting the captures whose detection channel was unreadable."""
    s = await run.snap(F3)
    base = center_yaw if center_yaw is not None else (s.facing.yaw if s.facing is not None else 0.0)
    n = max(1, int(round(span_deg / step_deg)))
    out: list[Seen] = []
    caps = unknown = 0
    for pitch in pitches:
        for k in range(n):
            yaw = wrap_degrees(base + (k * step_deg if span_deg >= 360.0 else -span_deg / 2.0 + (k + 0.5) * span_deg / n))
            r = await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=3.0, stepping=False)
            if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
                run.keep(r)
            s = await run.snap(F3, DETECTIONS)
            caps += 1
            if s.detections is None:
                unknown += 1
                continue
            for d in s.detections:
                if not d.cls.startswith(prefixes):
                    continue
                p = estimate_position(run.mc, s, d)
                f = s.facing
                out.append(Seen(d, p, f.yaw + (d.yaw_offset_deg or 0.0) if f else None, f.pitch + (d.pitch_offset_deg or 0.0) if f else None))
    return SweepResult(out, caps, unknown)


async def sweep(run: FieldRun, *, pitches: Iterable[float], step_deg: float, prefixes: tuple[str, ...], center_yaw: float | None = None, span_deg: float = 360.0) -> list[Seen]:
    """:func:`sweep_checked` as a list; ``overworld.perception_unknown`` when every capture had
    the detection channel unreadable (the detector is unavailable or blind: never "not found")."""
    res = await sweep_checked(run, pitches=pitches, step_deg=step_deg, prefixes=prefixes, center_yaw=center_yaw, span_deg=span_deg)
    if res.blind:
        raise SkillFailure("overworld.perception_unknown", f"the detection channel was unreadable in all {res.captures} captures of the sweep", partial=bool(run.evidence))
    return res.seen


async def locate_block(run: FieldRun, det: Detection, ids: Iterable[str]) -> BlockPos | None:
    """Centre ``det`` and read its exact cell from the F3 targeted block (id in ``ids``)."""
    want = set(ids)
    r = await run.m.aim.aim_at_detection(det)
    run.keep(r)
    s = await run.snap(F3)
    if s.targeted_block is not None and s.targeted_block_id in want:
        return s.targeted_block
    return None


async def look_for_block(run: FieldRun, ids: Iterable[str], *, near: Vec3 | None = None, radius: float = 32.0, pitches: tuple[float, ...] = (10.0, 35.0)) -> list[BlockPos]:
    """Cells of visible blocks with these ids (``block.<ns>.<name>`` detections, located on F3), nearest first."""
    want = tuple(ids)
    prefixes = tuple("block." + i.replace(":", ".", 1) for i in want)
    seen = await sweep(run, pitches=pitches, step_deg=45.0, prefixes=prefixes)
    _, feet = await run.feet()
    cells: list[BlockPos] = []
    for sn in sorted(seen, key=lambda x: x.det.distance_est or 1e9):
        if near is not None and sn.pos is not None and sn.pos.horizontal_distance(near) > radius:
            continue
        if sn.pos is not None and any(Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5).distance(sn.pos) < 0.5 for c in cells):
            continue
        if sn.yaw is None or sn.pitch is None:
            continue
        await run.m.aim.look_to(Facing(sn.yaw, sn.pitch), tol_deg=0.5, stepping=False)
        s = await run.snap(F3, DETECTIONS)
        tb, tid = s.targeted_block, s.targeted_block_id
        if tb is not None and tid in want and tb not in cells:
            cells.append(tb)
    cells.sort(key=lambda c: Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5).distance(feet))
    return cells


def ring_points(center: Vec3, radius: float, n: int = 8) -> list[Vec3]:
    """``n`` points on a circle round ``center`` (structures are searched from several sides:
    walls and doors hide what is inside from most directions)."""
    return [Vec3(center.x + radius * math.cos(2 * math.pi * k / n), center.y, center.z + radius * math.sin(2 * math.pi * k / n)) for k in range(n)]


async def search_blocks(run: FieldRun, ids: Iterable[str], center: Vec3, *, radii: tuple[float, ...] = (0.0, 6.0, 11.0), radius: float = 16.0, pitches: tuple[float, ...] = (10.0, 35.0), enough: int = 1) -> list[BlockPos]:
    """Look for blocks of ``ids`` near ``center`` from the current spot, then from rings round it
    (nearest ring point first), until ``enough`` are found. Cells nearest the centre first."""
    found: list[BlockPos] = []
    for r in radii:
        if r <= 0.0:
            spots: list[Vec3 | None] = [None]
        else:
            _, feet = await run.feet()
            spots = sorted(ring_points(center, r), key=lambda q: q.horizontal_distance(feet))  # type: ignore[arg-type]
        for spot in spots:
            if spot is not None:
                try:
                    await approach(run, spot, tol=1.5)
                except SkillFailure as f:
                    if f.reason in DEATHLY:
                        raise
                    continue
            for c in await look_for_block(run, ids, near=center, radius=radius, pitches=pitches):
                if c not in found:
                    found.append(c)
            if len(found) >= enough:
                found.sort(key=lambda c: Vec3(c.x + 0.5, c.y, c.z + 0.5).horizontal_distance(center))
                return found
    found.sort(key=lambda c: Vec3(c.x + 0.5, c.y, c.z + 0.5).horizontal_distance(center))
    return found


# --- moving ----------------------------------------------------------------------------------------------------------------


async def approach(run: FieldRun, target: Vec3, tol: float) -> None:
    """Walk to ``target`` (segments with detours); failure stops the skill with the reason."""
    await travel_to(run, target, tol=tol)


async def walk_through(run: FieldRun, goal: Vec3, *, tol: float = 0.35, max_breaks: int = 6) -> None:
    """Walk to ``goal``, breaking soft blocks (fact block.preferred_tool: axe, shovel or hoe kinds)
    at feet or head height straight ahead when the walk is blocked."""
    breaks = 0
    while True:
        r = await run.m.move.walk_to(goal, tol)
        run.keep(r)
        if r.ok:
            return
        if r.reason in DEATHLY or r.reason.startswith("motor.lava") or r.reason in ("motor.drop_ahead", "motor.void_ahead") or breaks >= max_breaks:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        s, feet = await run.feet()
        here = feet_block(feet)
        heading = yaw_to(feet, goal)
        hx, hz = -math.sin(math.radians(heading)), math.cos(math.radians(heading))
        ahead = BlockPos(math.floor(feet.x + hx * 0.9), here.y, math.floor(feet.z + hz * 0.9))
        broke = False
        for c in (ahead.offset(0, 1, 0), ahead):
            p = await run.m.blocks.probe(c)
            if p.state is not CellState.SOLID:
                continue
            kind = run.ff.tool_kind(p.block_id)
            if kind not in SOFT_TOOL_KINDS or (p.block_id or "").endswith("chest"):
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            br = await break_block(run, c, p.block_id)
            if not br.ok:
                raise SkillFailure.from_motor(br, partial=bool(run.evidence))
            broke = True
            breaks += 1
        if not broke:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))


def stand_candidates(cell: BlockPos, here: Vec3, *, min_d: float = 1.0, max_d: float = 3.2) -> list[BlockPos]:
    """Feet cells around ``cell`` (same level and one up or down) within reach distance, nearest to ``here`` first."""
    out: list[tuple[float, BlockPos]] = []
    r = int(math.ceil(max_d))
    for dx in range(-r, r + 1):
        for dz in range(-r, r + 1):
            d = math.hypot(dx, dz)
            if d < min_d or d > max_d:
                continue
            for dy in (0, 1, -1):
                c = BlockPos(cell.x + dx, cell.y + dy, cell.z + dz)
                out.append((math.hypot(c.x + 0.5 - here.x, c.z + 0.5 - here.z) + 0.5 * abs(dy), c))
    out.sort(key=lambda t: t[0])
    return [c for _, c in out]


async def can_target(run: FieldRun, cell: BlockPos) -> bool:
    """Aim at ``cell`` from here; True when the F3 targeted block is the cell."""
    try:
        await aim_at_block(run.mc, cell, stepping=False)
        return True
    except MotorAbort:
        return False


async def reach_cell(run: FieldRun, cell: BlockPos, *, tries: int = 6) -> None:
    """Get to a spot from which ``cell`` can be targeted: a routed walk (detours round obstacles)
    when it is far, then the nearest stands (walking through soft blocks)."""
    if await can_target(run, cell):
        return
    _, feet = await run.feet()
    tried = 0
    last: str = "no stand"
    centre = Vec3(cell.x + 0.5, float(cell.y), cell.z + 0.5)
    if feet.horizontal_distance(centre) > 3.0:
        try:
            await approach(run, centre, tol=2.5)
        except SkillFailure as f:
            if f.reason in DEATHLY:
                raise
            last = f.reason
        if await can_target(run, cell):
            return
        _, feet = await run.feet()
    for stand in stand_candidates(cell, feet):
        if tried >= tries:
            break
        if stand.y != feet_block(feet).y and abs(stand.y - feet_block(feet).y) > 1:
            continue
        tried += 1
        try:
            await walk_through(run, Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5), tol=0.3)
        except SkillFailure as f:
            if f.reason in DEATHLY:
                raise
            last = f.reason
            continue
        if await can_target(run, cell):
            return
        _, feet = await run.feet()
    raise SkillFailure("overworld.unreachable", f"no stand targets {cell.x},{cell.y},{cell.z} ({last})", partial=bool(run.evidence))


# --- blocks and loot ---------------------------------------------------------------------------------------------------------


async def break_block(run: FieldRun, cell: BlockPos, block_id: str | None = None) -> MotorResult:
    """Break ``cell`` with the best held tool (the motor refuses underfoot/overhead and checks lava)."""
    tool = await best_tool(run, block_id)
    r = await run.m.blocks.break_target(cell, tool=tool, stepping=False)
    run.keep(r)
    return r


async def loot_chest(run: FieldRun, cell: BlockPos, wanted: Iterable[str] | None) -> dict[ItemKey, int]:
    """Open the chest at ``cell``, take the wanted items (all when None), close. Screen-verified counts."""
    await reach_cell(run, cell)
    s = await open_chest(run, cell)
    have = container_counts(run, s) or {}
    wset = None if wanted is None else set(wanted)
    take = {k: n for k, n in have.items() if wset is None or k[0] in wset or any(fnmatch.fnmatchcase(k[0], w) for w in wset if "*" in w)}
    taken: dict[ItemKey, int] = {}
    for (item, variant), n in take.items():
        r = await run.m.gui.chest_take(item, n, variant=variant)
        run.keep(r)
        got = int(r.data.get("moved", 0)) if (r.ok or r.partial) else 0
        if got > 0:
            taken[(item, variant)] = got
    s2 = await run.snap(SCREEN)
    after = container_counts(run, s2)
    run.add_evidence([s2.screen_evidence(f"chest at {cell.x},{cell.y},{cell.z}: took {sum(taken.values())} items", before=_labels(have), after=_labels(after or {}))])
    await close_screen(run)
    return taken


def _labels(c: dict[ItemKey, int]) -> dict[str, int]:
    return {(k[0] if k[1] is None else f"{k[0]}[{k[1]}]"): v for k, v in c.items()}


async def collect(run: FieldRun, center: Vec3, *, wanted: Iterable[str] | None = None, radius: float = 6.0) -> int:
    """Walk over dropped items near ``center`` (the survival module's verified collection)."""
    return await collect_items(run, center, radius=radius, wanted=frozenset(wanted) if wanted is not None else None)


__all__ = [
    "Seen",
    "SweepResult",
    "approach",
    "best_tool",
    "break_block",
    "can_target",
    "collect",
    "count_of",
    "held_any",
    "locate_block",
    "look_for_block",
    "loot_chest",
    "reach_cell",
    "ring_points",
    "search_blocks",
    "stand_candidates",
    "sweep",
    "sweep_checked",
    "walk_through",
    "weapon",
]
