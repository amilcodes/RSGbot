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
from rsg.motor.geometry import estimate_position, feet_block
from rsg.motor.sense import Snapshot
from rsg.motor.primitives.blocks import CellState, aim_at_block
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure
from rsg.skills.survival.chests import close_screen, container_counts, open_chest
from rsg.skills.survival.common import collect_items, travel_to
from rsg.skills.survival.items import ItemKey

from .base import FieldRun

DETECTIONS = ObsChannel.DETECTIONS
SOFT_TOOL_KINDS = frozenset({"axe", "shovel", "hoe"})
"""Blocks :func:`walk_through` may break out of the way (wood, dirt, leaves, hay; never stone
walls it could use for cover, never containers)."""
NEVER_CLEARED = ("chest", "barrel", "bee_nest", "beehive", "crafting_table", "shulker_box")
"""Soft blocks never broken just because they are in the way: containers (their items spill), bee nests
and hives (breaking one angers the bees inside: they hang under oak / birch canopies, exactly where
:func:`clear_sightline` breaks leaves; adversarial review 2026-10-07) and crafting tables (the run's own,
or a structure's; walking round costs less than re-placing one)."""


def never_cleared(block_id: str | None) -> bool:
    """A block :func:`walk_through` / :func:`clear_sightline` must not break to get past it."""
    b = (block_id or "").split("[", 1)[0]
    return any(b.endswith(suffix) for suffix in NEVER_CLEARED)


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
    from rsg.motor.sweep import quick_sweep

    s = await run.snap(F3)
    base = center_yaw if center_yaw is not None else (s.facing.yaw if s.facing is not None else 0.0)
    n = max(1, int(round(span_deg / step_deg)))
    out: list[Seen] = []
    caps = unknown = 0
    facings = [
        Facing(wrap_degrees(base + (k * step_deg if span_deg >= 360.0 else -span_deg / 2.0 + (k + 0.5) * span_deg / n)), float(pitch))
        for pitch in pitches
        for k in range(n)
    ]

    def take(s: Snapshot) -> None:
        nonlocal caps, unknown
        caps += 1
        if s.detections is None:
            unknown += 1
            return
        for d in s.detections:
            if not d.cls.startswith(prefixes):
                continue
            p = estimate_position(run.mc, s, d)
            f = s.facing
            out.append(Seen(d, p, f.yaw + (d.yaw_offset_deg or 0.0) if f else None, f.pitch + (d.pitch_offset_deg or 0.0) if f else None))

    # turn, grab, analyse later (instant sweep through the practice mod); closed loop otherwise
    sw = await quick_sweep(run.mc, facings, channels=(F3, DETECTIONS), start=s.facing) if s.facing is not None else None
    if sw is not None:
        run.last_facing = None
        for snap in sw.snaps:
            take(snap)
        return SweepResult(out, caps, unknown)
    for f in facings:
        r = await run.m.aim.look_to(f, tol_deg=3.0, stepping=None)
        if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
            run.keep(r)
        take(await run.snap(F3, DETECTIONS))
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


CLASSICAL_ONLY_MARK = "classical CV only"
"""Detail text of a DETECTIONS reading made without the learned detector (rsg.perception.detector)."""
CROSSHAIR_PITCHES: tuple[float, ...] = (-8.0, 5.0, -25.0)
"""Crosshair scan rows: trunks just above eye level (a tree usually stands on ground at or above
the player's), then at eye level and below, then canopies above."""
CROSSHAIR_YAW_STEP = 15.0
CANOPY_SUFFIX = "_leaves"


def learned_block_detections(s: object) -> bool:
    """Does this snapshot's DETECTIONS reading come from a detector that knows block classes?

    Without detector weights the channel carries only classical cues (F3+B hitboxes, Nether
    colour bearings), never ``block.*`` classes, so a detection sweep for blocks cannot succeed."""
    try:
        r = s.reading(DETECTIONS)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return False
    if not r.known:
        return False
    return CLASSICAL_ONLY_MARK not in (r.detail or "")


SCAN_TOL_DEG = 2.0
"""A crosshair-scan look may land this far off its grid point (the F3 line reports what was hit)."""


async def scan_turn(run: FieldRun, goal: Facing) -> Snapshot | None:
    """One crosshair-scan look: a single open-loop relative turn from the last F3 facing (the aim
    gain is calibrated) and ONE capture that carries both the facing and the targeted block;
    closed-loop ``look_to`` only when the open-loop turn misses by more than ``SCAN_TOL_DEG`` or
    puts a detected enderman under the crosshair (look_to then pitches down and refuses).

    Live 2026-10-06 (S1 attempt 1): look_to took three perception passes per grid point, so a
    72-point scan cost about 90 s of in-game time under load."""
    from rsg.core.body import LookMode
    from rsg.motor.geometry import angular_error
    from rsg.motor.primitives.aim import enderman_in_crosshair

    s = await run.snap(F3) if run.last_facing is None else None
    f = run.last_facing if s is None else s.facing
    if f is not None:
        dy, dp = angular_error(f, goal)
        if abs(dy) > 0.05 or abs(dp) > 0.05:
            await run.mc.ensure_running()
            await run.mc.body.look(dy, dp, LookMode.REL)
        s = await run.snap(F3)
        g = s.facing
        if g is not None:
            ey, ep = angular_error(g, goal)
            if abs(ey) <= SCAN_TOL_DEG and abs(ep) <= SCAN_TOL_DEG and enderman_in_crosshair(run.mc, s) is None:
                run.last_facing = g
                return s
    r = await run.m.aim.look_to(goal, tol_deg=SCAN_TOL_DEG, stepping=False)
    run.last_facing = None
    if not r.ok:
        run.keep(r)
        if r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        return None
    s = await run.snap(F3)
    run.last_facing = s.facing
    return s


async def frozen_grid(run: FieldRun, facings: list[Facing]) -> list[Snapshot] | None:
    """Every crosshair-scan view in ONE instant sweep (:func:`rsg.motor.sweep.quick_sweep`: world
    frozen in TRAINING, one exact turn and one frame per view, F3 read on the stored frames
    afterwards), the facing restored inside the freeze. None without a quick-view port (the
    closed-loop ``scan_turn`` path runs). Live 2026-10-08: the 72-view grid turned view by view with
    the world running, ~15-20 s of visible spinning and game time per scan."""
    from rsg.motor.sweep import quick_port, quick_sweep

    if not facings or quick_port(run.mc) is None:
        return None
    s0 = await run.snap(F3)
    start = s0.facing
    if start is None:
        return None
    sw = await quick_sweep(run.mc, [*facings, start], channels=(F3,), start=start)
    if sw is None:
        return None
    run.last_facing = None
    run.trace(f"crosshair grid: {len(facings)} views in {sw.turn_s * 1000:.0f} ms ({'frozen' if sw.frozen else 'running'}), read in {sw.analyse_s * 1000:.0f} ms")
    return [v.snap for v in sw.views[: len(facings)] if v.snap is not None]


LEAF_CLEAR_REACH = 4.2
LEAF_CLEAR_MAX = 3


async def clear_leaves(run: FieldRun, leaves: list[tuple[BlockPos, str]]) -> int:
    """Break up to ``LEAF_CLEAR_MAX`` leaf blocks within reach, lowest first: a trunk hidden behind
    its own low leaves (live S1 2026-10-06: an oak's trunk base stood behind leaves at feet
    level, so every refined look hit leaves). Leaves break by hand; never underfoot or overhead
    (the motor refuses those). Returns how many were broken."""
    _, feet = await run.feet()
    eye = run.mc.eye(feet)
    order = sorted(leaves, key=lambda t: (t[0].y, Vec3(t[0].x + 0.5, t[0].y + 0.5, t[0].z + 0.5).distance(eye)))
    broken = 0
    for cell, bid in order:
        if broken >= LEAF_CLEAR_MAX:
            break
        r = await break_block(run, cell, bid)
        if r.ok:
            broken += 1
        elif r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    run.trace(f"cleared {broken} of {len(order)} leaves within reach")
    return broken


async def crosshair_scan(
    run: FieldRun,
    ids: Iterable[str],
    *,
    near: Vec3 | None = None,
    radius: float = 32.0,
    pitches: tuple[float, ...] = CROSSHAIR_PITCHES,
    yaw_step: float = CROSSHAIR_YAW_STEP,
    enough: int = 1,
    refine: int = 3,
) -> list[BlockPos]:
    """Find blocks with the crosshair alone: turn through a yaw x pitch grid and read the F3
    "Targeted Block" line (the client ray-casts 20 blocks for it), the pixel-only fallback for
    blocks the classical detector has no class for (logs, ores, gravel ...).

    Leaves are remembered: for a log search, the nearest canopies (``<wood>_leaves`` of a wanted
    ``<wood>_log``) are rescanned from closer with a finer grid, because a trunk is usually
    hidden behind its own leaves from a distance. Cells nearest the player first."""
    want = set(ids)
    canopy_ids = {i.replace("_log", CANOPY_SUFFIX) for i in want if i.endswith("_log")}
    s0, feet = await run.feet()
    base = s0.facing.yaw if s0.facing is not None else 0.0
    found: list[BlockPos] = []
    canopies: list[BlockPos] = []
    near_leaves: list[tuple[BlockPos, str]] = []

    def take(s: Snapshot) -> bool:
        """Fold one grid view in; True once ``enough`` wanted blocks are found."""
        tb, tid = s.targeted_block, s.targeted_block_id
        if tb is None or tid is None:
            return False
        if near is not None and Vec3(tb.x + 0.5, tb.y, tb.z + 0.5).horizontal_distance(near) > radius:
            return False
        if tid in want and tb not in found:
            found.append(tb)
            run.add_evidence([s.f3_evidence(f"crosshair: {tid} at {tb.x},{tb.y},{tb.z}")])
            if len(found) >= enough:
                return True
        elif tid in canopy_ids and tb not in canopies:
            canopies.append(tb)
        if tid.endswith(CANOPY_SUFFIX) and s.position is not None and (tb, tid) not in near_leaves:
            if Vec3(tb.x + 0.5, tb.y + 0.5, tb.z + 0.5).distance(run.mc.eye(s.position)) <= LEAF_CLEAR_REACH:
                near_leaves.append((tb, tid))
        return False

    async def grid(center_yaw: float, span: float, step: float, rows: tuple[float, ...]) -> None:
        n = max(1, int(round(span / step)))
        run.last_facing = None  # the first look of a grid reads the facing afresh (walks happen between grids)
        facings = [Facing(wrap_degrees(center_yaw + (k * step if span >= 360.0 else -span / 2.0 + (k + 0.5) * span / n)), pitch) for pitch in rows for k in range(n)]
        frozen = await frozen_grid(run, facings)
        if frozen is not None:
            for s in frozen:
                if take(s):
                    return
            return
        for f in facings:
            # no move-pause-check here: a standing scan is safe with the world running, and
            # pausing around every turn cost ~2.5 s of IGT per look live (2026-10-06)
            s = await scan_turn(run, f)
            if s is not None and take(s):
                return

    await grid(base, 360.0, yaw_step, pitches)
    run.trace(f"crosshair scan for {sorted(want)} from {feet.x:.1f},{feet.y:.1f},{feet.z:.1f}: found {[(c.x, c.y, c.z) for c in found]}, canopies {[(c.x, c.y, c.z) for c in canopies[:6]]}")
    if not found and canopies:
        canopies.sort(key=lambda c: Vec3(c.x + 0.5, c.y, c.z + 0.5).horizontal_distance(feet))
        for c in canopies[:refine]:
            centre = Vec3(c.x + 0.5, feet.y, c.z + 0.5)
            _, here = await run.feet()
            if here.horizontal_distance(centre) > 4.0:
                try:
                    await approach(run, centre, tol=3.0)
                except SkillFailure as f:
                    if f.reason in DEADLY_OR_BLIND:
                        raise
                    run.note(f"canopy at {c.x},{c.y},{c.z} unreachable ({f.reason})")
                    continue
            _, here = await run.feet()
            near_leaves.clear()
            await grid(yaw_to(here, centre), 120.0, 10.0, (20.0, 5.0, -10.0))
            run.trace(f"canopy {c.x},{c.y},{c.z}: refined from {here.x:.1f},{here.z:.1f}, found {[(f.x, f.y, f.z) for f in found]}")
            if found:
                break
            if near_leaves and await clear_leaves(run, near_leaves):
                await grid(yaw_to(here, centre), 120.0, 10.0, (35.0, 20.0, 5.0))
                run.trace(f"canopy {c.x},{c.y},{c.z}: leaves cleared, found {[(f.x, f.y, f.z) for f in found]}")
                if found:
                    break
    _, feet = await run.feet()
    found.sort(key=lambda c: Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5).distance(feet))
    return found


async def look_for_block(run: FieldRun, ids: Iterable[str], *, near: Vec3 | None = None, radius: float = 32.0, pitches: tuple[float, ...] = (10.0, 35.0), scan_pitches: tuple[float, ...] | None = None) -> list[BlockPos]:
    """Cells of visible blocks with these ids (``block.<ns>.<name>`` detections, located on F3), nearest first.

    Without a detector that knows block classes (no weights: classical CV only) the detection
    sweep cannot see them, so the crosshair scan (:func:`crosshair_scan`, F3 targeted block)
    finds them instead; it is also the fallback when a learned sweep saw none.

    The Claude vision spotter goes first (:func:`rsg.skills.overworld.vision.vision_find_blocks`:
    a ring of frames, one paused spot call, aim at the chosen pixels, F3-verified cells). Its
    verified cells are returned; when it answered and saw none of these blocks all round (and
    ``trust_negative``), the scripted sweep is skipped (the caller explores, toward the spotter's
    waypoint). It is skipped, and the scans below run, when the spotter is absent, unavailable,
    out of budget or gave no valid answer, and for blocks it has no class for (chests ...)."""
    want = tuple(ids)
    from .vision import vision_find_blocks

    vs = await vision_find_blocks(run, want, near=near, radius=radius)
    if vs is not None:
        if vs.cells:
            return vs.cells
        if vs.saw_none and vs.trust_negative:
            run.trace(f"vision: no {list(want)} anywhere in view; the scripted sweep is skipped")
            return []
    probe = await run.snap(DETECTIONS)
    rows = scan_pitches or CROSSHAIR_PITCHES
    if not learned_block_detections(probe):
        return await crosshair_scan(run, want, near=near, radius=radius, pitches=rows)
    prefixes = tuple("block." + i.replace(":", ".", 1) for i in want)
    seen = await sweep(run, pitches=pitches, step_deg=45.0, prefixes=prefixes)
    if not seen:
        return await crosshair_scan(run, want, near=near, radius=radius, pitches=rows)
    _, feet = await run.feet()
    cells: list[BlockPos] = []
    for sn in sorted(seen, key=lambda x: x.det.distance_est or 1e9):
        if near is not None and sn.pos is not None and sn.pos.horizontal_distance(near) > radius:
            continue
        if sn.pos is not None and any(Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5).distance(sn.pos) < 0.5 for c in cells):
            continue
        if sn.yaw is None or sn.pitch is None:
            continue
        await run.m.aim.look_to(Facing(sn.yaw, sn.pitch), tol_deg=0.5, stepping=None)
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
                    if f.reason in DEADLY_OR_BLIND:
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


APPROACH_DIG_REASONS = frozenset({"survival.travel_failed", "motor.blocked", "motor.no_progress"})


async def approach(run: FieldRun, target: Vec3, tol: float) -> None:
    """Walk to ``target`` (segments with detours); when the detours are spent against a wall of
    soft blocks (dirt, wood, leaves), dig a step or a passage through it straight on
    (:func:`walk_through`). Live S1 2026-10-06: a tree stood on a bank two blocks above the
    player; travel_to side-stepped along the bank until the stall fallbacks fired."""
    try:
        await travel_to(run, target, tol=tol)
        return
    except SkillFailure as f:
        if f.reason in DEADLY_OR_BLIND or f.reason not in APPROACH_DIG_REASONS:
            raise
        run.trace(f"approach {target.x:.1f},{target.z:.1f} blocked ({f.reason}): digging through")
    await walk_through(run, target, tol=max(tol, 0.5), max_breaks=10)


async def walk_through(run: FieldRun, goal: Vec3, *, tol: float = 0.35, max_breaks: int = 6, broke: list[tuple[BlockPos, str]] | None = None, keep: Iterable[str] = ()) -> None:
    """Walk to ``goal``, breaking soft blocks (fact block.preferred_tool: axe, shovel or hoe kinds)
    at feet or head height straight ahead when the walk is blocked. ``broke`` (optional) collects
    each block broken on the way (the study's R4 counts them as soft breaks); blocks in ``keep`` are
    never broken (R4 / R5: the blocks being gathered are targets, not obstacles)."""
    keep = frozenset(keep)
    breaks = 0
    while True:
        r = await run.m.move.walk_to(goal, tol)
        run.keep(r)
        if r.ok:
            return
        if r.reason in DEADLY_OR_BLIND or r.reason.startswith("motor.lava") or r.reason in ("motor.drop_ahead", "motor.void_ahead", "motor.water_ahead") or breaks >= max_breaks:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        s, feet = await run.feet()
        here = feet_block(feet)
        heading = yaw_to(feet, goal)
        hx, hz = -math.sin(math.radians(heading)), math.cos(math.radians(heading))
        ahead = BlockPos(math.floor(feet.x + hx * 0.9), here.y, math.floor(feet.z + hz * 0.9))
        any_broken = False
        cells = (ahead.offset(0, 1, 0), ahead)
        foot = await run.m.blocks.probe(ahead)
        if foot.state is CellState.SOLID and run.ff.tool_kind(foot.block_id) in SOFT_TOOL_KINDS and goal.y >= feet.y - 0.5:
            # a wall at least two high: clear the two cells above the foot block (a 1-high step
            # walk_to jumps) instead of a tunnel, so the walk climbs onto the bank
            above = await run.m.blocks.probe(ahead.offset(0, 1, 0))
            if above.state is CellState.SOLID:
                cells = (ahead.offset(0, 2, 0), ahead.offset(0, 1, 0))
        for c in cells:
            p = await run.m.blocks.probe(c)
            if p.state is not CellState.SOLID:
                continue
            kind = run.ff.tool_kind(p.block_id)
            if kind not in SOFT_TOOL_KINDS or never_cleared(p.block_id) or p.block_id in keep:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            br = await break_block(run, c, p.block_id)
            if not br.ok:
                raise SkillFailure.from_motor(br, partial=bool(run.evidence))
            any_broken = True
            breaks += 1
            if broke is not None:
                broke.append((c, str(p.block_id)))
        if not any_broken:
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


@dataclass(frozen=True)
class Stance:
    """Where to stand for one target (the study's R4): the feet cell, blocks pillared up there, the price, and the eye
    to the nearest point of the target's box from it (after the pillar)."""

    feet: BlockPos
    pillar: int
    price: float
    eye_d: float


def _line_through_overhead(eye: Vec3, cell: BlockPos, stance: BlockPos, lift: int, open_cells: frozenset[tuple[int, int, int]]) -> bool:
    """Does the line from ``eye`` to the centre of ``cell`` cross the cell right above the head at ``stance`` (one the
    motor never breaks) while that cell is not known to be open?"""
    from rsg.motor.geometry import block_box, ray_box

    over = BlockPos(stance.x, stance.y + lift + 2, stance.z)
    if (over.x, over.y, over.z) in open_cells or over == cell:
        return False
    tgt = Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5)
    d = Vec3(tgt.x - eye.x, tgt.y - eye.y, tgt.z - eye.z)
    lo, hi = block_box(over)
    hit = ray_box(eye, d, lo, hi)
    return hit is not None and hit[0] <= d.length()


OVERHEAD_LINE_PRICE = 4.0
"""Price of a stance whose line of sight to the target crosses the cell right above the head (never broken by the
motor): it works only if that cell is air. Stances further out, or inside an opened column, come first."""


def reach_stances(cell: BlockPos, here: Vec3, *, reach: float, eye_height: float, margin: float = 0.5, max_up: int = 1, max_down: int = 3, pillar: int = 1, open_cells: Iterable[tuple[int, int, int]] = ()) -> list[Stance]:
    """Feet cells from which ``cell`` is within ``reach - margin`` of the eye (eye to the nearest point of its box, the
    1.16 reach rule), in three tiers, cheapest first within each: stances at the feet level; then stances up to
    ``max_up`` above or ``max_down`` below it (they need a probed floor); then pillar stances at the feet level (a
    pillar is only for a target no ground stance reaches). Price: horizontal walk + 2 per block of climb or drop + 3
    per pillar block.

    In the target's own column only when the target is at least three blocks above the feet: the motor refuses only
    the cell right above the head and the ones underfoot, so a block higher up the column is broken from inside it once
    the cells between are open (a column dug from the bottom, under a canopy whose leaves block every slanted line). A
    stance more than ``max_down`` blocks down (a harmful fall) is never offered. Pure geometry: whether a stance has a
    floor and an open column is for the caller's probes, walk and line of sight."""
    from rsg.motor.geometry import distance_to_block

    opened = frozenset(open_cells)
    g = math.floor(here.y + 1e-3)
    r = int(math.ceil(reach)) + 1
    tiers: tuple[list[Stance], list[Stance], list[Stance]] = ([], [], [])
    for dx in range(-r, r + 1):
        for dz in range(-r, r + 1):
            x, z = cell.x + dx, cell.z + dz
            walk = math.hypot(x + 0.5 - here.x, z + 0.5 - here.z)
            for dy in range(-max_down, max_up + 1):
                if dx == 0 and dz == 0 and cell.y - (g + dy) < 3:
                    continue  # the target column: only for a target three or more blocks above these feet
                for p in range(0, (pillar if dy == 0 and (dx or dz) else 0) + 1):
                    eye = Vec3(x + 0.5, g + dy + p + eye_height, z + 0.5)
                    d = distance_to_block(eye, cell)
                    if d > reach - margin:
                        continue
                    tier = 2 if p else (0 if dy == 0 else 1)
                    over = OVERHEAD_LINE_PRICE if _line_through_overhead(eye, cell, BlockPos(x, g + dy, z), p, opened) else 0.0
                    tiers[tier].append(Stance(BlockPos(x, g + dy, z), p, walk + 2.0 * abs(dy) + 3.0 * p + over, d))
                    break  # the lowest pillar that reaches
    out: list[Stance] = []
    for t in tiers:
        out += sorted(t, key=lambda s: (s.price, s.eye_d))
    return out


def _footprint(run: FieldRun, feet: Vec3) -> list[BlockPos]:
    from rsg.motor.geometry import footprint_columns

    y = math.floor(feet.y + 1e-3)
    return [BlockPos(x, y, z) for x, z in footprint_columns(feet, run.mc.facts.player_width)]


def in_reach_here(run: FieldRun, feet: Vec3, cell: BlockPos, *, margin: float) -> bool:
    """``cell`` can be broken from where the player stands: within reach of the eye (nearest point of its box, minus
    ``margin``) and neither underfoot nor overhead."""
    from rsg.motor.geometry import distance_to_block, overhead_cells, underfoot_cells

    f = run.mc.facts
    if cell in underfoot_cells(feet, f.player_width) or cell in overhead_cells(feet, f.player_width, f.player_height):
        return False
    return distance_to_block(run.mc.eye(feet), cell) <= run.ff.block_reach - margin


async def take_stance(run: FieldRun, cell: BlockPos, *, broke: list[tuple[BlockPos, str]] | None = None, skip: set[BlockPos] | None = None, keep: Iterable[str] = (), open_cells: Iterable[tuple[int, int, int]] = ()) -> Stance | None:
    """Stand where ``cell`` is within reach (the study's R4; no tree-specific code): here when it already is, else the
    cheapest :func:`reach_stances` stance whose floor does not probe as air, walked to through soft blocks, with a
    pillar only when no ground stance reaches. ``skip``: stances already tried for this target. None when
    ``collect_stance_tries`` stances failed."""
    from rsg.motor.geometry import distance_to_block

    o = run.ocfg
    skip = skip or set()
    _, feet = await run.feet()
    here = feet_block(feet)
    opened = frozenset(open_cells)
    if here not in skip and in_reach_here(run, feet, cell, margin=o.collect_reach_margin) and not any(
        _line_through_overhead(run.mc.eye(feet), cell, c, 0, opened) for c in _footprint(run, feet)
    ):
        return Stance(here, 0, 0.0, distance_to_block(run.mc.eye(feet), cell))
    cands = reach_stances(cell, feet, reach=run.ff.block_reach, eye_height=run.mc.facts.eye_height, margin=o.collect_reach_margin, max_up=o.collect_max_up, max_down=o.collect_max_down, pillar=o.collect_pillar_max, open_cells=opened)
    probes = o.collect_stance_probes
    tried = 0
    pillar_item: str | None = None
    for st in cands:
        if tried >= o.collect_stance_tries:
            break
        if st.feet in skip:
            continue
        if st.pillar:
            pillar_item = pillar_item or await held_any(run, o.collect_pillar_items)
            if pillar_item is None:
                break  # pillar stances come last: nothing to pillar with
        level = st.feet.y == here.y
        if st.feet != here:
            if probes <= 0 and not level:
                continue  # a stance above or below the feet is never walked to without a probed floor
            if probes > 0:
                probes -= 1
                p = await run.m.blocks.probe(st.feet.offset(0, -1, 0))
                if p.state in (CellState.EMPTY, CellState.FLUID) or (not level and p.state is not CellState.SOLID):
                    continue  # no floor there at that level
        tried += 1
        try:
            await walk_through(run, Vec3(st.feet.x + 0.5, float(st.feet.y), st.feet.z + 0.5), tol=0.3, max_breaks=o.collect_walk_breaks, broke=broke, keep=keep)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            run.trace(f"stance {st.feet.x},{st.feet.y},{st.feet.z} for {cell.x},{cell.y},{cell.z}: {f.reason}")
            continue
        if st.pillar and pillar_item is not None:
            r = await run.m.move.pillar_up(st.pillar, pillar_item)
            run.keep(r)
            if not r.ok:
                if r.reason in DEADLY_OR_BLIND:
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                continue
        _, feet = await run.feet()
        if in_reach_here(run, feet, cell, margin=0.0):
            return Stance(feet_block(feet), st.pillar, st.price, distance_to_block(run.mc.eye(feet), cell))
    return None


async def can_target(run: FieldRun, cell: BlockPos) -> bool:
    """Aim at ``cell`` from here; True when the F3 targeted block is the cell."""
    try:
        await aim_at_block(run.mc, cell, stepping=None)
        return True
    except MotorAbort:
        return False


async def clear_sightline(run: FieldRun, cell: BlockPos, *, max_breaks: int = 3, reach: float | None = None, broke: list[tuple[BlockPos, str]] | None = None) -> bool:
    """Look at ``cell``; while the crosshair stops on a soft block in front of it (leaves, dirt,
    wood: fact block.preferred_tool axe / shovel / hoe, never containers) within reach, break
    that block. True when the cell itself is then targeted. Live S1 2026-10-06: logs behind
    leaves and banks were reported unreachable from a stand two blocks away.

    ``reach`` (the study's R4): the cell counts as within reach when the eye is within ``reach`` of
    the nearest point of its box (default: its centre within the block reach). ``broke`` collects
    each soft block broken (R4 counts them as soft breaks)."""
    for _ in range(max_breaks + 1):
        _, feet = await run.feet()
        eye = run.mc.eye(feet)
        if reach is not None:
            from rsg.motor.geometry import distance_to_block

            if distance_to_block(eye, cell) > reach:
                return False
        elif Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5).distance(eye) > run.ff.block_reach:
            return False
        r = await run.m.aim.look_at_point(Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5), tol_deg=1.0)
        if not r.ok:
            run.keep(r)
            if r.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            return False
        s = await run.snap(F3)
        tb, tid = s.targeted_block, s.targeted_block_id
        if tb == cell:
            return True
        if tb is None or tid is None or never_cleared(tid):
            return False
        if Vec3(tb.x + 0.5, tb.y + 0.5, tb.z + 0.5).distance(eye) >= Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5).distance(eye) - 0.5:
            return False  # the crosshair passed the cell (air there): what it hit lies behind it, not in the way
        soft = tid.endswith(CANOPY_SUFFIX) or run.ff.tool_kind(tid) in SOFT_TOOL_KINDS
        if not soft:
            return False
        br = await break_block(run, tb, tid)
        if not br.ok:
            if br.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(br, partial=bool(run.evidence))
            return False
        run.trace(f"cleared {tid} at {tb.x},{tb.y},{tb.z} in front of {cell.x},{cell.y},{cell.z}")
        if broke is not None:
            broke.append((tb, tid))
    return await can_target(run, cell)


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
            if f.reason in DEADLY_OR_BLIND:
                raise
            last = f.reason
        if await can_target(run, cell):
            return
        _, feet = await run.feet()
    if await clear_sightline(run, cell):
        return
    ground = feet_block(feet).y
    # a cell above the head (a log in a canopy, an ore in a wall) is reached from the ground the
    # player stands on: stands at the cell's own level were all skipped (sim 2026-10-07: a log three
    # blocks up in a canopy gave "no stand" after 30 s of walking)
    base = BlockPos(cell.x, ground, cell.z) if cell.y > ground + 1 else cell
    for stand in stand_candidates(base, feet):
        if tried >= tries:
            break
        if stand.y != ground and abs(stand.y - ground) > 1:
            continue
        tried += 1
        try:
            await walk_through(run, Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5), tol=0.3)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            last = f.reason
            continue
        # from every stand the leaves (or other soft blocks) in the line of sight are broken, not
        # only from the first spot: live S1 2026-10-07 (attempt 162022, 16:35) a log inside a low
        # canopy (leaves at head height) was "not targetable" from four stands in turn, so the
        # player walked round the tree and back for 30 s and the next scan chose the same tree
        if await clear_sightline(run, cell):
            return
        last = "line of sight blocked"
        _, feet = await run.feet()
    raise SkillFailure("overworld.unreachable", f"no stand targets {cell.x},{cell.y},{cell.z} ({last})", partial=bool(run.evidence))


TRUNK_DOWN_MAX = 4
"""How far below a seen log the trunk's lower logs are tried (a canopy rarely starts higher)."""
TRUNK_STAND_BLOCKS = 3.0
"""Horizontal distance to the trunk the first walk in stops at (its base logs are within reach)."""


async def reach_trunk(run: FieldRun, cell: BlockPos, logs: Iterable[str], *, tries: int = 4) -> BlockPos:
    """A log of the trunk that holds ``cell`` that can be targeted, the lowest first.

    A log seen high on a tree (the spotter's pixel, a crosshair hit in the canopy) usually sits
    behind leaves at head height, and the leaf right overhead under the canopy cannot be broken
    (never overhead): live S1 2026-10-07 (attempt 162022, 16:35) the player ran at a tree whose
    leaves hung two blocks up, could not target the log, walked round it to four stands and back,
    and the next scan chose the same tree. The trunk's lower logs, down to the feet level, are
    in the open under the leaves (or behind one leaf that breaks by hand): walk close once, try
    them from there (breaking the soft blocks in the line of sight), and fall back to the full
    :func:`reach_cell` of ``cell`` (stands round the tree, leaves cleared from each). Returns the
    cell to break; ``overworld.unreachable`` as reach_cell."""
    want = set(logs)
    _, feet = await run.feet()
    ground = feet_block(feet).y
    lows = [BlockPos(cell.x, y, cell.z) for y in range(max(ground, cell.y - TRUNK_DOWN_MAX), cell.y)]
    if lows:
        centre = Vec3(cell.x + 0.5, feet.y, cell.z + 0.5)
        if feet.horizontal_distance(centre) > TRUNK_STAND_BLOCKS:
            # one straight walk in: where the canopy stops it (leaves at head height) is close enough
            # for the base logs; no detours round the tree (they were the "backs off and loops")
            r = await run.m.move.walk_to(centre, TRUNK_STAND_BLOCKS)
            run.keep(r)
            if not r.ok and r.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            _, here = await run.feet()
            if here.horizontal_distance(centre) > run.ff.block_reach:
                try:
                    await approach(run, centre, tol=TRUNK_STAND_BLOCKS)
                except SkillFailure as f:
                    if f.reason in DEADLY_OR_BLIND:
                        raise
        for low in lows:
            if await clear_sightline(run, low):
                s = run.mc.last
                if s is not None and s.targeted_block == low and s.targeted_block_id in want:
                    run.trace(f"log at {cell.x},{cell.y},{cell.z}: the trunk's log {low.x},{low.y},{low.z} is in reach")
                    return low
    await reach_cell(run, cell, tries=tries)
    return cell


# --- blocks and loot ---------------------------------------------------------------------------------------------------------


async def break_block(run: FieldRun, cell: BlockPos, block_id: str | None = None) -> MotorResult:
    """Break ``cell`` with the best held tool (the motor refuses underfoot/overhead and checks lava)."""
    tool = await best_tool(run, block_id)
    r = await run.m.blocks.break_target(cell, tool=tool, stepping=None)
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
    "never_cleared",
    "reach_cell",
    "ring_points",
    "search_blocks",
    "reach_trunk",
    "Stance",
    "in_reach_here",
    "reach_stances",
    "stand_candidates",
    "take_stance",
    "sweep",
    "sweep_checked",
    "walk_through",
    "weapon",
]
