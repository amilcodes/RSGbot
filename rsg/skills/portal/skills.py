"""The five ``portal.*`` skills: find lava, prepare the pool, cast, light, set the base.

    portal.find_lava     a surface pool (or cave lava, looked down on from just above the Y <= 10 flood layer): cells recorded
    portal.prepare_pool  a frame site near the lava: trench, scaffold wall, reservoir, water staged beside B1;
                         on a recorded, partly cast frame it resumes: water staged (or checked) beside the next cell
    portal.cast          the ten-obsidian frame, cell by cell: water first, lava, water back; recast mistakes
    portal.light         fire last: flint and steel inside the frame, the portal read back
    portal.set_base      bed clicked beside the portal (respawn message read) and a spare-kit chest

The cast is gated: ``portal.cast`` declares ``place_lava_frame_cell``, so
``gate.portal.water_before_lava`` offers it only while the ``portal.frame_cell`` signal says
water is verified in or beside the next target cell (``portal.prepare_pool`` stages it), and
the skill itself checks the same condition on F3 before every lava pour. A cast that fails
mid-frame withdraws its check (the gate closes); ``portal.prepare_pool`` on the recorded frame
resumes it: no new site, water staged in the trench or a water-only check beside the next
uncast cell, which re-opens the gate for the retry.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.evidence import EvidenceKind
from rsg.core.ledger import CoordKind
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.core.skill import RiskClass
from rsg.core.provenance import Provenance
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, yaw_to
from rsg.core.version import TICKS_PER_SECOND
from rsg.motor import MotorAbort
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import Heading, column_fit_tol, feet_block
from rsg.motor.primitives.blocks import CellState, aim_at_block, lava_near
from rsg.skills.survival import get_skill as survival_skill
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure
from rsg.skills.survival.builder import Builder

from ..overworld.base import FieldRun, FieldSkill, field_spec
from ..overworld.descend import cave_band
from ..overworld.route import cell_box, inside, route_around, route_out_and_around
from ..overworld.vision import vision_find_lava
from .events import FrameCellChecked, FramePlanned, LavaFound, PortalLit
from .frame import FramePlan, candidate_sites, horizontal_gap, water_contact
from .ops import (
    OBSIDIAN,
    WATER_BUCKET,
    CastState,
    LavaSupply,
    block_in,
    bucket_counts,
    cast_cell,
    check_contact,
    clear_water,
    fluid_at,
    go_stand,
    look_at,
    pour,
    scoop,
    stand_for,
    walk_legs,
    water_window_ticks,
)
from .pool import LavaPool
from .scan import LavaSweep, sweep_for_lava, verify_lava
from .signals import FRAME_WAYPOINT_PURPOSE, frame_records, lava_records, record_cells

HAZARDS = ObsChannel.HAZARDS
PORTAL_BLOCK = "minecraft:nether_portal"
PORTAL_SUBTITLE_MARK = "portal"
NAME_FIND_LAVA = "portal.find_lava"
NAME_PREPARE = "portal.prepare_pool"
NAME_CAST = "portal.cast"
NAME_LIGHT = "portal.light"
NAME_SET_BASE = "portal.set_base"


def _triple(b: BlockPos) -> tuple[int, int, int]:
    return (b.x, b.y, b.z)


def needed_sources(run: FieldRun) -> int:
    """Lava sources a cast needs: the config override, else the frame's obsidian (fact portal.frame)."""
    return run.pcfg.min_sources if run.pcfg.min_sources is not None else run.ff.frame_obsidian


def known_pool(run: FieldRun) -> LavaPool:
    """The lava cells of the newest pool record (accepted or proposed)."""
    pool = LavaPool()
    for e in lava_records(run.view):
        pool.add(record_cells(e))
        if pool.cells:
            break
    return pool


def propose_pool(run: FieldRun, s: Any, pool: LavaPool, *, cave: bool) -> str | None:
    """Record the pool: its centre is computed from hazard-channel cells (CALCULATED, never a
    direct F3 read)."""
    c = pool.center()
    if c is None or s.position is None:
        return None
    prov = Provenance.CALCULATED
    return run.ctx.coords.propose(
        CoordKind.CAVE_LAVA if cave else CoordKind.LAVA_POOL,
        Dimension.OVERWORLD,
        Vec3(c.x, c.y, c.z),
        confidence=0.8,
        provenance=prov,
        stamp=s.stamp,
        proposer=run.name,
        attrs={"cells": [list(_triple(b)) for b in sorted(pool.cells, key=lambda b: (b.y, b.x, b.z))], "sources_est": len(pool.cells), "cave": cave},
    )


def record_growth(run: FieldRun, s: Any, pool: LavaPool) -> None:
    """Re-record the pool when more of its cells are known than its newest record holds: the cast and a resumed
    build_portal read the record (``known_pool``), so cells prepare_pool or a lava trip read later were lost."""
    recs = lava_records(run.view)
    have = len(record_cells(recs[0])) if recs else 0
    if len(pool.cells) > have:
        propose_pool(run, s, pool, cave=bool(recs[0].attrs.get("cave")) if recs else False)


async def clear_of_loose_lava(run: FieldRun) -> None:
    """Before a portal step does anything: lava above the floor beside the player (at the feet's level or higher,
    within the lava margin: it flows or falls onto them) or the fire / lava overlay: step away from it first. A pool's
    surface lies below the feet beside it and is left alone. Live S2 v5 114939: the rim of a raised pool was mined
    open at eye level; build_portal started there with the lava 1.3 b away, looked around for 33 ticks while it
    flowed onto the feet, and the player burned to death."""
    s = await run.snap(F3, HAZARDS, HUD)
    feet = s.position
    if feet is None:
        return
    fb = feet_block(feet)
    margin = run.risk.lava_avoid_margin_blocks
    loose = [p for p in lava_near(run.mc, s, feet, margin=margin) if math.floor(p.y) >= fb.y]
    hud = s.hud
    burning = hud is not None and bool(hud.on_fire or hud.in_lava_overlay)
    if not loose and not (burning and lava_near(run.mc, s, feet, margin=margin)):
        return
    pts = loose or lava_near(run.mc, s, feet, margin=margin)
    from rsg.motor.reflexes.skills import retreat_from

    try:
        s2, moved = await retreat_from(run.mc, pts, margin + 1.0, run.mc.config.reflex_retreat_ticks * 2)
    except MotorAbort as abort:
        run.keep(abort.result)
        run.note(f"lava above the floor beside the player ({', '.join(f'{p.x:.0f},{p.y:.0f},{p.z:.0f}' for p in pts[:2])}): could not step away ({abort.result.reason})")
        return
    run.note(f"stepped {moved:.1f} b away from lava above the floor beside the player ({', '.join(f'{p.x:.0f},{p.y:.0f},{p.z:.0f}' for p in pts[:2])}) before starting")


LAVA_SOUNDS = ("subtitles.block.lava.pop", "subtitles.block.lava.ambient")


def hidden_lava_cue(s: Any) -> str | None:
    """Why lava is likely close though none is in view: F3 block light above 0 (a light source within 15 - L blocks
    through the air; lava emits 15, open ground none) or a lava sound heard now. None without either."""
    lb = getattr(s.f3, "light_block", None) if s.f3 is not None else None
    if isinstance(lb, int) and not isinstance(lb, bool) and lb >= 1:
        return f"F3 block light {lb}"
    for key in LAVA_SOUNDS:
        if s.subtitle(key) is not None:
            return "lava sounds"
    return None


async def look_from_above(run: FieldRun, pool: LavaPool, need: int, *, pitches: tuple[float, ...], step_deg: float) -> tuple[int, int, int, bool, str]:
    """No lava in any view from the ground: pillar up one block at a time (``PortalConfig.view_climb_blocks``) and look
    all round again until lava shows. A pool whose surface lies above the eye behind its rim is seen only from above
    (live S2 v5 114939: the mod's pool stood 2 blocks proud of the valley floor, lava at 65.9, the eye at 65.6;
    find_lava "no lava in 36 views" 6 blocks from it, the model mined the rim open at eye level and died); so is lava
    behind a low hill or tall grass. Under leaves or a roof the climb starts a step or two aside. Returns (blocks
    climbed, views, F3 looks, pool read open, the cue that lava is close: F3 block light, lava sounds, or "")."""
    s = await run.snap(F3, ObsChannel.SUBTITLES)
    cue = hidden_lava_cue(s) or ""
    if run.pcfg.view_climb_blocks <= 0:
        return 0, 0, 0, False, cue
    b = Builder(run, materials=run.pcfg.scaffold_blocks)
    try:
        item = await b.material()
    except SkillFailure:
        return 0, 0, 0, False, cue
    climbed = views = looks = 0
    read_open = False
    moved_aside = 0
    while climbed < run.pcfg.view_climb_blocks:
        r = await run.m.move.pillar_up(1, item)
        run.keep(r)
        if not r.ok:
            if r.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            if r.reason == "motor.overhead_blocked" and climbed == 0 and moved_aside < 2:
                # leaves or a roof overhead: a step or two aside, then up
                _, feet = await run.feet()
                fac = (await run.snap(F3)).facing
                yaw = (fac.yaw if fac is not None else 0.0) + 90.0 * moved_aside
                step = Vec3(feet.x - 2.0 * math.sin(math.radians(yaw)), feet.y, feet.z + 2.0 * math.cos(math.radians(yaw)))
                moved_aside += 1
                wr = await run.m.move.walk_to(step, 0.6)
                run.keep(wr)
                if not wr.ok and wr.reason in DEADLY_OR_BLIND:
                    raise SkillFailure.from_motor(wr, partial=bool(run.evidence))
                continue
            break
        climbed += 1
        sweep = await sweep_for_lava(run, pitches=pitches, step_deg=step_deg)
        run.add_evidence(sweep.evidence)
        pool.add(sweep.cells)
        views += sweep.captures
        if len(pool.cells) < need and (pool.cells or sweep.seeds):
            rd = await verify_lava(run, pool, sweep.seeds, need=need, max_looks=run.pcfg.pool_verify_max_looks)
            looks += rd.looks
            read_open = rd.open
        if pool.cells:
            break
    run.note(f"no lava in view from the ground{f' ({cue})' if cue else ''}: pillared up {climbed} block(s) for a view, {len(pool.cells)} lava cell(s) seen")
    return climbed, views, looks, read_open, cue


# --- portal.find_lava ---------------------------------------------------------------------------------------------------


class FindLavaParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cave: bool = False
    """Cave lava (route ``portal.cave_lava``): the feet must already stand in the cave band just
    above the lava-flooded layer (:func:`~rsg.skills.overworld.descend.cave_band` from fact
    caves.lava_flood_y_range; ``overworld.staircase_down`` with ``cave_lava: true`` gets there),
    from where the lava is found looking down."""
    max_travel_blocks: float = Field(96.0, gt=0.0, le=512.0)


async def _find_lava(run: FieldRun, p: FindLavaParams) -> Outcome:
    await run.require_overworld("portal.wrong_dimension", "portal.perception_unknown")
    await clear_of_loose_lava(run)
    s, feet = await run.feet()
    need = needed_sources(run)
    if p.cave:
        _, band_top = cave_band(run.ff.cave_lava_y_max)
        if feet_block(feet).y > band_top:
            raise SkillFailure("portal.no_lava", f"cave lava is searched from feet at Y <= {band_top} (just above the flooded layer, Y <= {run.ff.cave_lava_y_max}); feet at {feet.y:.0f} (run overworld.staircase_down with cave_lava first)")
    pool = known_pool(run)
    cfg = run.pcfg
    start = feet
    views = looks = sightings = 0
    read_open = False
    for leg in range(cfg.lava_approach_steps + 1):
        # the Claude vision spotter first (frames all round, one paused call, lava verified on the
        # F3 targeted-fluid line, far lava as walking cues); the hazard-channel sweep when it is
        # unavailable or saw no lava
        seen = await vision_find_lava(run, pitch=45.0 if p.cave else 20.0)
        if seen is not None and (seen.cells or seen.cues):
            sweep = LavaSweep(cells=set(seen.cells), cues=list(seen.cues), captures=seen.views, evidence=list(seen.evidence))
        else:
            sweep = await sweep_for_lava(run, pitches=cfg.cave_lava_scan_pitches if p.cave else cfg.lava_scan_pitches, step_deg=cfg.lava_scan_step_deg)
        run.add_evidence(sweep.evidence)
        pool.add(sweep.cells)
        views += sweep.captures
        sightings += len(sweep.seeds)
        beyond: list[Vec3] = []
        if len(pool.cells) < need and (pool.cells or sweep.seeds):
            # a pixel reading's lava is an estimate: the F3 line verifies it and grows the pool cell by cell
            rd = await verify_lava(run, pool, sweep.seeds, need=need, max_looks=cfg.pool_verify_max_looks)
            looks += rd.looks
            read_open, beyond = rd.open, rd.beyond
        if sweep.captures and sweep.unknown_captures == sweep.captures and not pool.cells:
            raise SkillFailure("portal.perception_unknown", f"the hazard channel stayed unreadable through all {sweep.captures} views of the sweep (no lava read on F3 either): reread or look_around, then find_lava again")
        if not sweep.cues and not pool.cells and sweep.seeds:
            sweep.cues = beyond or list(sweep.seeds)  # seen in pixels but past the F3 line's reach: walk toward it
        s, feet = await run.feet()
        if pool.cells:
            # walk closer (keeping the lava margin) and look again until enough cells are seen
            c = pool.center()
            assert c is not None
            if len(pool.cells) >= need or leg == cfg.lava_approach_steps:
                break
            d = feet.horizontal_distance(c)
            gap = run.risk.lava_avoid_margin_blocks + 2.0
            if d > gap + 2.5:
                k = (d - gap - 2.0) / d
                goal = Vec3(feet.x + (c.x - feet.x) * k, feet.y, feet.z + (c.z - feet.z) * k)
                r = await run.m.move.walk_to(goal, 1.0)
                run.keep(r)
                if not r.ok and r.reason in DEADLY_OR_BLIND:
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                continue
            # close: look at the pool from both sides of its centre bearing
            sweep = await sweep_for_lava(run, pitches=(25.0, 45.0), step_deg=15.0, center_yaw=yaw_to(feet, c), span_deg=120.0)
            run.add_evidence(sweep.evidence)
            pool.add(sweep.cells)
            views += sweep.captures
            if len(pool.cells) < need:
                rd = await verify_lava(run, pool, sweep.seeds, need=need, max_looks=cfg.pool_verify_max_looks)
                looks += rd.looks
                read_open = rd.open
            break
        if not sweep.cues:
            break
        target = min(sweep.cues, key=lambda q: q.horizontal_distance(feet))
        if target.horizontal_distance(start) > p.max_travel_blocks:
            raise SkillFailure("portal.no_lava", f"the nearest lava cue lies {target.horizontal_distance(start):.0f} blocks away at {target.x:.0f},{target.y:.0f},{target.z:.0f}, beyond max_travel_blocks {p.max_travel_blocks:g}: goto it, then find_lava", partial=bool(run.evidence))
        d = feet.horizontal_distance(target)
        step = min(d - 6.0, 32.0)
        if step <= 1.0:
            continue
        goal = Vec3(feet.x + (target.x - feet.x) * step / d, feet.y, feet.z + (target.z - feet.z) * step / d)
        r = await run.m.move.walk_to(goal, 1.5)
        run.keep(r)
        if not r.ok and r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    climbed = 0
    cue = ""
    if not pool.cells and not p.cave:
        climbed, v2, l2, open2, cue = await look_from_above(run, pool, need, pitches=cfg.lava_scan_pitches, step_deg=cfg.lava_scan_step_deg)
        views, looks, read_open = views + v2, looks + l2, read_open or open2
    s, feet = await run.feet()
    run.data.update({"views": views, "f3_looks": looks, "pixel_sightings": sightings, "climbed": climbed})
    if not pool.cells:
        where = f"{feet.x:.0f},{feet.y:.0f},{feet.z:.0f}"
        seen_far = f"; {sightings} pixel sighting(s) never read on F3" if sightings else ""
        if p.cave:
            nxt = "mine_down target_y_min=11 target_y_max=12 then find_lava cave=true, or another cave"
        elif cue:
            # live S2 v5 114939: lava pops heard and block light 10 a few blocks from a pool hidden behind its rim; the
            # old "walk 40+ blocks" sent the model away, and it then dug toward the lava at eye level and died
            nxt = f"{cue}: lava is close but hidden (behind a rim, a bank or a wall, often above your eyes): walk 5-10 blocks toward the sound or the brighter side and find_lava again (it climbs for a view); never break a block toward it at or below its level"
        else:
            nxt = "walk_bearing 40+ blocks to new ground and find_lava again (it climbs for a view); after about 3 minutes of surface search, cave lava: mine_down target_y_min=11 target_y_max=12, then find_lava cave=true"
        up = f" (and from {climbed} block(s) up)" if climbed else ""
        raise SkillFailure("portal.no_lava", f"no lava in {views} views all round from {where}{up}{seen_far}: {nxt}", partial=False)
    propose_pool(run, s, pool, cave=p.cave)
    c = pool.center()
    assert c is not None
    run.publish(LavaFound(skill=run.name, dimension=Dimension.OVERWORLD.value, cells=len(pool.cells), center=(c.x, c.y, c.z), cave=p.cave))
    run.data.update({"cells": len(pool.cells), "center": (c.x, c.y, c.z)})
    d = feet.horizontal_distance(c)
    if len(pool.cells) < need and read_open:
        # the pool goes on past what F3 could read from here (a neighbour unread or unsettled): the cast needs
        # sources, not cells read now; prepare_pool reads the pool's surface again from the frame site
        run.data["pool_open"] = True
        return run.succeeded(f"{len(pool.cells)} lava cells read around {c.x:.0f},{c.y:.0f},{c.z:.0f}, {d:.0f} b away; the pool goes on past what F3 reads from here ({need} sources needed): build_portal next, it reads the rest")
    if len(pool.cells) < need:
        raise SkillFailure("portal.pool_too_small", f"{len(pool.cells)} lava cells read around {c.x:.0f},{c.y:.0f},{c.z:.0f} ({d:.0f} b away; {looks} F3 looks), {need} needed (one bucket of lava per frame block): look at the pool from another side (goto beside it, find_lava) or find another pool", partial=False)  # the pool is recorded, but find_lava's goal (a castable pool) failed
    return run.succeeded(f"{len(pool.cells)} lava cells recorded around {c.x:.0f},{c.y:.0f},{c.z:.0f}, {d:.0f} b away ({need} needed): build_portal next")


FIND_LAVA = FieldSkill(
    field_spec(NAME_FIND_LAVA, "Find a lava pool (or cave lava at Y <= 10) with ten sources and record its cells", FindLavaParams, 1200, 3600, tags=("lava_adjacent",), risk=RiskClass.LOW, milestones=("portal.lava_found",)),
    _find_lava,
)


# --- portal.prepare_pool -----------------------------------------------------------------------------------------------


class PreparePoolParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    supply: LavaSupply | None = None
    """Force a lava supply mode (default: two buckets when two are held, else the reservoir)."""
    resume: bool = True
    """On a recorded frame (an earlier ``portal.prepare_pool`` built its scaffold), resume it
    instead of choosing a new site: stage or check the water beside the next uncast cell."""


def _water(b: Builder, c: BlockPos) -> bool:
    bid = b.cells.ids.get(c)
    return bid is not None and "water" in bid


def sealed(b: Builder, plan: FramePlan, c: BlockPos) -> bool:
    """A floor cell no look reaches that nothing can flow into: a block on top and no trench cell beside it (the trench
    is the only plan cell that holds a fluid at floor level; the cell beside an open trench cell is seen through it)."""
    trench = set(plan.trench())
    return b.solid(c.offset(0, 1, 0)) is True and not any(n in trench for n in (c.offset(1, 0, 0), c.offset(-1, 0, 0), c.offset(0, 0, 1), c.offset(0, 0, -1)))


async def _validate_site(run: FieldRun, b: Builder, plan: FramePlan, *, sealed_ok: bool = False, unknown_floor_ok: bool = False) -> str | None:
    """None when every probe agrees with the plan, else what failed. Water in the frame plane, its access or the
    trench rejects the site (live S2 055517: an earlier attempt's water stood in the floor where the frame went).
    ``sealed_ok`` (a repaired site): an unreadable floor cell under a block, beside no trench cell, passes.
    ``unknown_floor_ok`` (a built site, its pad placed): any floor cell no look reaches passes (natural ground under
    the pad; a hole under the trench is filled when the trench is dug, ``build_scaffold(fill_floor=True)``)."""
    for c in plan.must_be_solid():
        st = await b.probe(c)
        if st is None and (unknown_floor_ok or (sealed_ok and sealed(b, plan, c))):
            continue
        if st is not True:
            return f"{_triple(c)} is {'unknown' if st is None else ('water' if _water(b, c) else 'not solid')}"
    for c in plan.must_be_clear() + plan.trench():
        st = await b.probe(c)
        if st is True and c not in plan.trench():
            return f"{_triple(c)} is blocked ({b.cells.ids.get(c)})"
        if st is True and "obsidian" in (b.cells.ids.get(c) or ""):
            return f"obsidian in the trench at {_triple(c)} (no held pickaxe digs it)"
        if c in b.lava:
            return f"lava at {_triple(c)}"
        if _water(b, c):
            return f"water at {_triple(c)}"
    return None


def _known_bad(b: Builder, plan: FramePlan) -> str | None:
    """What the cells read so far (any earlier probe of this call) already rule out, without walking there."""
    for c in plan.must_be_solid():
        if b.solid(c) is False:
            return f"{_triple(c)} is {'water' if _water(b, c) else 'open'} (read before)"
    for c in plan.must_be_clear():
        if b.solid(c) is True:
            return f"{_triple(c)} is blocked (read before)"
        if c in b.lava or _water(b, c):
            return f"{'lava' if c in b.lava else 'water'} at {_triple(c)} (read before)"
    return None


async def _precheck_site(run: FieldRun, b: Builder, plan: FramePlan) -> str | None:
    """Rule a site out from where the player stands before walking to it: the cells read so far, then the pillar
    stand's floor and body cells read on F3 from here (an unreadable cell rules nothing out). The bank shape (live S2)
    spent 78 s walking to sites inside the bank."""
    bad = _known_bad(b, plan)
    if bad is not None:
        return bad
    ps = plan.pillar_stand()
    for c, want in ((ps.offset(0, -1, 0), True), (ps, False), (ps.offset(0, 1, 0), False)):
        st = await b.probe(c)
        if st is None:
            continue
        if st is not want or (not want and (c in b.lava or _water(b, c))):
            return f"pillar stand {_triple(ps)}: {_triple(c)} is {'water' if _water(b, c) else 'lava' if c in b.lava else ('solid' if st else 'open')} (read from here)"
    return None


UNDIGGABLE = ("obsidian", "bedrock", "barrier", "end_portal_frame")
"""Block ids (substrings) no held pickaxe breaks (the kit's best is iron): a site needing one dug is not repairable."""


def site_repairs(b: Builder, plan: FramePlan) -> tuple[list[BlockPos], list[BlockPos], str | None]:
    """What the cells read so far say a site needs: floor holes to fill (must-be-solid cells read open, no fluid in
    them), blocks to dig (must-be-clear cells read solid that a pickaxe breaks) and the first defect no repair fixes
    (lava or water in a plan cell, obsidian to dig). Unread cells add nothing (the repair reads them on site)."""
    fill: list[BlockPos] = []
    dig: list[BlockPos] = []
    trench = set(plan.trench())
    for c in plan.must_be_solid():
        if c in b.lava or _water(b, c):
            return fill, dig, f"{'lava' if c in b.lava else 'water'} at {_triple(c)}"
        if b.solid(c) is False:
            fill.append(c)
    for c in plan.must_be_clear() + plan.trench():
        if c in b.lava or _water(b, c):
            return fill, dig, f"{'lava' if c in b.lava else 'water'} at {_triple(c)}"
        if b.solid(c) is True:
            bid = b.cells.ids.get(c) or ""
            if any(k in bid for k in UNDIGGABLE):
                return fill, dig, f"{bid} at {_triple(c)} (no held pickaxe digs it)"
            if c not in trench:
                dig.append(c)
    return fill, dig, None


def _approach_stand(b: Builder, plan: FramePlan) -> BlockPos | None:
    """Where to walk to repair a site: the pillar stand, else another stand, else a cell in front of the stands, the
    first the cells read so far do not rule out; None when they rule out all (a site in a lake: every stand's floor
    read open, the walk there would end swimming)."""
    ps = plan.pillar_stand()
    front = [plan.at(u, 1, -plan.stand_front - 1) for u in range(0, plan.width)]
    for st in [ps, *[x for x in plan.stands() if x != ps], *front]:
        if b.standable(st):
            return st
    return None


async def _repair_site(run: FieldRun, b: Builder, plan: FramePlan) -> str | None:
    """Make a site usable that the strict pass rejected for repairable defects (the player already beside it): read
    its unread cells, dig the blocks standing in the frame plane and its access (an earlier attempt's scaffold), read
    again what they hid, fill the floor holes with scaffold blocks, then validate as strictly as any site. None when
    the site is usable (the outcome notes the repairs), else why not."""
    for c in plan.must_be_solid() + plan.must_be_clear() + plan.trench():
        if b.solid(c) is None:
            await b.probe(c)
        if b.solid(c) is None and c in plan.must_be_solid() and b.solid(c.offset(0, 1, 0)) is None:
            await b.probe(c.offset(0, 1, 0))  # a floor cell no look reaches: is it under a block (sealed)?
    fill, dig, bad = site_repairs(b, plan)
    if bad is not None:
        return bad
    limit = run.pcfg.site_max_repairs
    if len(fill) + len(dig) > limit:
        return f"{len(fill)} floor hole(s) and {len(dig)} block(s) to fix (more than {limit})"
    dug: list[BlockPos] = []
    for _ in range(3):
        # the trench's own blocks too (build_scaffold digs them anyway): live S2 064548, the floor behind an earlier
        # attempt's cobblestone in the trench read unknown from every stand until the trench was open
        trench = [c for c in plan.trench() if b.solid(c) is True]
        todo = [c for c in sorted(dig, key=lambda c: (-c.y, c.x, c.z)) if c not in dug] + trench
        if not todo:
            break
        for c in todo:
            await _dig_cell(run, b, plan, c)
        dug += [c for c in todo if c not in trench]
        for c in plan.must_be_solid() + plan.must_be_clear():
            if b.solid(c) is None:
                await b.probe(c, refresh=True)  # what the dug blocks hid
            if b.solid(c) is None and c in plan.must_be_solid() and b.solid(c.offset(0, 1, 0)) is None:
                await b.probe(c.offset(0, 1, 0))  # a floor cell no look reaches: is it under a block (sealed)?
        fill, dig, bad = site_repairs(b, plan)
        if bad is not None:
            return bad
        if len(fill) + len(set(dig) | set(dug)) > limit:
            return f"{len(fill)} floor hole(s) and {len(set(dig) | set(dug))} block(s) to fix (more than {limit})"
    dig = dug
    if fill:
        await b.place_all(fill, stands=plan.stands())
    bad = await _validate_site(run, b, plan, sealed_ok=True)
    if bad is None:
        parts = ([f"filled {len(fill)} floor hole(s) {', '.join(str(_triple(c)) for c in fill[:4])}"] if fill else []) + ([f"dug {len(dig)} block(s) {', '.join(str(_triple(c)) for c in dig[:4])}"] if dig else [])
        run.note(f"no frame site usable as found; repaired the one at {_triple(plan.site.origin)}: {'; '.join(parts) or 'read its unread cells'}")
    return bad


SAME_WAY_DEG = 45.0
"""Bearing tolerance within which a site's walk is taken to go the way an earlier unmoving walk from the same spot went."""

async def ground_level(run: FieldRun, feet: Vec3) -> int:
    """The feet level of the ground around the player: lower than the feet when they stand on a 1-2 block pillar
    (find_lava's climb for a view: the four cells beside the block under the feet read open)."""
    fb = feet_block(feet)
    b = Builder(run, materials=run.pcfg.scaffold_blocks)
    level = fb.y
    for dy in (1, 2):
        sides = [fb.offset(dx, -dy, dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))]
        states = [await b.probe(c) for c in sides]
        if all(st is False for st in states):
            level = fb.y - dy
        else:
            break
    return level


RAISED_POOL_MAX_DROP = 3
"""Levels below the pool's own feet level a frame is planned at around a raised pool (the ground there)."""


def site_levels(floor_y: int, ground: int) -> list[int]:
    """Feet levels to plan frames at: the pool's own (one above its surface: a pool flush with the ground) and, when the
    player came on lower ground (a raised pool, at most :data:`RAISED_POOL_MAX_DROP` lower), that ground's. A surface
    above the eye from that ground (2+ levels lower: live S2 v5, the mod's pool 2 blocks proud of the valley) puts the
    ground's frames first (they are cast with lava scooped from a step: ``ops.raised_scoop``); one level lower puts
    them second."""
    if ground >= floor_y or floor_y - ground > RAISED_POOL_MAX_DROP:
        return [floor_y]
    return [ground, floor_y] if floor_y - ground >= 2 else [floor_y, ground]


async def _supply_mode(run: FieldRun, forced: LavaSupply | None) -> LavaSupply:
    counts = await bucket_counts(run)
    total = counts.total
    if total is None:
        raise SkillFailure("portal.perception_unknown", "bucket counts unreadable (hotbar): reread fields=inventory, then build_portal")
    if total == 0:
        raise SkillFailure("portal.no_bucket", "no bucket held: craft a bucket (3 iron ingots), fill it with water, then build_portal")
    if forced is not None:
        if forced is LavaSupply.TWO_BUCKETS and total < 2:
            raise SkillFailure("portal.no_bucket", "two buckets requested, fewer held")
        return forced
    return LavaSupply.TWO_BUCKETS if total >= 2 else LavaSupply.RESERVOIR


def _leaves(b: Builder, c: BlockPos) -> bool:
    """Leaves: passable for the builder's sealing rules (survival config), but they stop the body, the crosshair and
    a pour like any block."""
    return c in b.nonsolid and "leaves" in (b.cells.ids.get(c) or "")


async def clear_plane(run: FieldRun, b: Builder, plan: FramePlan) -> None:
    """Dig what stands in the frame plane, its access, the row in front and the pillar's head room: leaves (the site checks pass them,
    the builder counts them passable) and the blocks among the cells the checks could not read (they pass unread).
    Live S2 080804 (sim of its site under a tree): leaves in a top frame cell hid the high wall's cell behind them,
    and leaves over the pillar stand stopped the pillar (motor.overhead_blocked)."""
    # and the cells the player steps into off the pillar's top (feet and head, one cell further toward the pool), and
    # the row in front of the stands at feet and head height, the way every trip between the pool and the stands
    # comes in (the v1 site: a tree trunk there stopped the cast's walk back from the pool, motor.blocked)
    front = -plan.stand_front - 1
    cells = plan.must_be_clear() + [plan.at(plan.pillar_u, v, front) for v in (3, 4)] + [plan.at(u, v, front) for u in range(-1, plan.width + 1) for v in (1, 2)]
    for _ in range(2):
        unread = [c for c in cells if b.solid(c) is None and c not in b.lava]
        for c in unread:
            await b.probe(c, refresh=True)
        solid = [c for c in cells if b.solid(c) is True or _leaves(b, c)]
        if not solid:
            return
        for c in sorted(solid, key=lambda c: (-c.y, c.x, c.z)):
            bid = b.cells.ids.get(c) or ""
            if any(k in bid for k in UNDIGGABLE):
                raise SkillFailure("portal.no_site", f"{bid} at {_triple(c)} in the frame plane (no held pickaxe digs it): build_portal again (another site)", partial=bool(run.evidence))
            await _dig_cell(run, b, plan, c)
        run.note(f"dug {len(solid)} block(s) the site checks could not see out of the frame plane ({', '.join(str(_triple(c)) for c in solid[:4])})")


async def build_scaffold(run: FieldRun, b: Builder, plan: FramePlan, *, fill_floor: bool = False) -> None:
    """Trench and reservoir dug, low wall, pillar, high wall, pillar removed. ``fill_floor`` (a built site): a floor cell
    under a dug trench cell or pit that is not solid is filled instead of rejecting the site."""
    await clear_plane(run, b, plan)
    for c in plan.trench() + plan.pits():
        if b.solid(c) is not False:
            await _dig_cell(run, b, plan, c)
        checks = plan.solid_after_dig(c)
        if checks:
            await b.goto(plan.dig_stand(c))
        for under in checks:
            if await b.probe(under) is not True:
                if fill_floor and under not in b.lava:
                    await b.place(under, stands=plan.stands())
                    continue
                raise SkillFailure("portal.no_site", f"{under} under/beside the dug {c} is not solid", partial=bool(run.evidence))
    await b.place_all(plan.low_wall(), stands=plan.stands())
    pending = [c for c in plan.high_wall() if b.solid(c) is not True]
    if pending:
        await b.goto(plan.pillar_stand())
        item = await b.material()
        r = await run.m.move.pillar_up(2, item)
        run.keep(r)
        if not r.ok:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        top = plan.pillar_stand()
        b.mark(top, True)
        b.mark(top.offset(0, 1, 0), True)
        await b.place_all(pending, stands=())
        # step off the 2-block pillar toward the front (a 2-block drop: no fall damage)
        site = plan.site
        off = site.stand_point(plan.pillar_u, -plan.stand_front - 1, float(top.y))
        # every end point the tolerance accepts leaves the hitbox clear of the pillar column (the old 0.4
        # left the player standing on the pillar's edge once the gait stopped gliding past the goal)
        r = await run.m.move.walk_to(off, column_fit_tol(run.mc.facts.player_width), sneak=False, allow_jump=False)
        run.keep(r)
        if not r.ok:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        landed = (await run.mc.settle()).position
        # off the pillar = out of its column (the ground in front may stand higher than the pillar's foot: live S2 v1)
        if landed is None or ((feet_block(landed).x, feet_block(landed).z) == (top.x, top.z) and feet_block(landed).y > top.y):
            raise SkillFailure("motor.no_progress", f"still on the pillar at {top} after stepping off (feet {landed})", partial=bool(run.evidence))
        if run.pcfg.remove_pillar:
            beside = site.cell(plan.pillar_u + 1, 1, -plan.stand_front)
            await b.goto(beside)
            for c in (top.offset(0, 1, 0), top):
                await b.clear(c)


# --- the built site (PortalConfig.site_mode "build") -------------------------------------------------------------------


def pool_sides(pool: LavaPool, feet: Vec3) -> list[Heading]:
    """The pool's four sides, the one the player stands out beyond the furthest first (the player's side)."""
    bb = pool.bbox()
    assert bb is not None
    x0, z0, x1, z1 = bb
    out = {Heading.EAST: feet.x - (x1 + 1), Heading.WEST: x0 - feet.x, Heading.SOUTH: feet.z - (z1 + 1), Heading.NORTH: z0 - feet.z}
    return sorted(out, key=lambda h: -out[h])


def built_level(floor_y: int, ground: int) -> int:
    """The feet level of a built site: the pool's own (one above its surface), unless the player came on ground 2+
    levels lower (a raised pool: its surface above the eye there; the frame goes on that ground and the lava is
    scooped from a step, ``ops.raised_scoop``)."""
    return ground if floor_y - RAISED_POOL_MAX_DROP <= ground <= floor_y - 2 else floor_y


def built_candidates(run: FieldRun, pool: LavaPool, level: int, feet: Vec3, supply: LavaSupply, gap: float, extra_lava: set[BlockPos]) -> list[FramePlan]:
    """Frame plans for a built site, best first: on the player's side of the pool (then the next sides), the frame
    plane ``built_site_rings`` blocks from the pool's edge, facing the pool (the stands between frame and pool), centred
    on the pool's side (the scoop platform in front then faces the whole side). Never searched against the terrain: the
    site is made (``make_site``)."""
    plans = candidate_sites(
        set(pool.cells) | extra_lava,
        level,
        rings=run.pcfg.built_site_rings,
        interior=run.ff.portal_interior,
        reservoir=supply is LavaSupply.RESERVOIR,
        stand_front=run.pcfg.stand_front_blocks,
        reservoir_front=run.pcfg.reservoir_front_blocks,
        pillar_u=run.pcfg.pillar_cell_u,
        stand_gap=gap,
        near=feet,
        limit=100_000,
    )
    out: list[FramePlan] = []
    bb = pool.bbox()
    assert bb is not None
    x0, z0, x1, z1 = bb
    for side in pool_sides(pool, feet):
        mine = [p for p in plans if p.site.front is side.opposite]

        def key(p: FramePlan) -> tuple[int, float]:
            mid = p.at(p.pillar_u, 1, -p.stand_front)
            o = p.site.origin
            ring = {Heading.SOUTH: o.z - z1, Heading.NORTH: z0 - o.z, Heading.EAST: o.x - x1, Heading.WEST: x0 - o.x}[side]
            # the frame's middle (between B1 and B2) on the pool's centre line: the scoop platform in front of it then
            # faces the whole side of the pool
            fm = p.at(1, 0, 0)
            fm2 = p.at(2, 0, 0)
            cx, cz = (fm.x + fm2.x + 1) / 2.0, (fm.z + fm2.z + 1) / 2.0
            lateral = abs(cx - (x0 + x1 + 1) / 2.0) if side in (Heading.NORTH, Heading.SOUTH) else abs(cz - (z0 + z1 + 1) / 2.0)
            rings = run.pcfg.built_site_rings
            return (rings.index(ring) if ring in rings else len(rings), lateral)

        out += sorted(mine, key=key)[:2]
    return out[: run.pcfg.built_site_tries]


BUILT_LIGHT_WORK = (4, 8)
"""A built site needing at most this many blocks dug and floor holes filled (cells read from where the player stands)
is "light": the player's side is kept first among light sites; heavier ones go after, least work first."""


async def rank_by_work(run: FieldRun, b: Builder, plans: list[FramePlan]) -> list[FramePlan]:
    """Built sites ordered by the work their cells, read from here, ask for: the light ones in their own order (the
    player's side first), then the rest by blocks to dig plus half the floor holes (live-like v1 sim from the ledge:
    the player's side was the hillside, 11 blocks dug and 75 s spent while the grass on the next side was flat)."""
    scored = []
    for i, p in enumerate(plans):
        # the cells that tell a hillside or a drop: the stands' feet and the plane's bottom row (blocks to dig) and the
        # floor under the stands (holes); a few looks per site, the rest of its cells are read when it is made
        key = [p.at(u, 1, w) for u in range(0, p.width) for w in (0, -p.stand_front)] + [p.at(u, 0, -p.stand_front) for u in range(0, p.width)]
        for c in key:
            if b.solid(c) is None and c not in b.lava:
                await b.probe(c)
        digs = sum(1 for c in p.must_be_clear() if b.solid(c) is True or _leaves(b, c))
        holes = sum(1 for c in p.must_be_solid() if b.solid(c) is False)
        lava = any(c in b.lava for c in p.must_be_solid() + p.must_be_clear())
        # water in or beside the frame's floor runs into the trench and the contacts (live S2 055517's leftover pool:
        # the cast's contact water could not be scooped back): a site that touches water is never "light"
        near = {n for c in p.trench() + p.must_be_solid() for n in (c, c.offset(1, 0, 0), c.offset(-1, 0, 0), c.offset(0, 0, 1), c.offset(0, 0, -1))}
        wet = sum(1 for c in near if _water(b, c))
        light = digs <= BUILT_LIGHT_WORK[0] and holes <= BUILT_LIGHT_WORK[1] and not wet
        scored.append(((2 if lava else 0 if light else 1), 0.0 if light else digs + holes / 2.0 + 4.0 * wet, i, p))
    return [p for *_, p in sorted(scored, key=lambda t: t[:3])]


BUILT_MAX_DIGS = 14
"""Blocks a built site may need dug out of its frame plane, interior and access (read before acting): more is a hillside,
the next site is tried (a site dug into a hill took 150 s in the v5 sim and failed)."""
BUILT_MAX_FILLS = 40
"""Floor cells (with their foundations) a built site's pad may need."""


async def make_site(run: FieldRun, b: Builder, plan: FramePlan, pool: LavaPool) -> None:
    """Make a built site usable, whatever the terrain: read its cells (a hillside or lava in them gives it up before any
    work), walk beside it, place a block into any water in its frame plane or access, dig everything solid in the frame
    plane, the interior, the access and the stands' head room (clear_plane), fill the floor pad under the frame and the
    stands (holes, water, plants; foundations under deep ones), then validate it (floor cells no look reaches pass:
    natural ground). ``portal.no_site`` when it cannot be made."""
    cells = plan.must_be_solid() + plan.must_be_clear() + plan.trench()
    for c in cells:
        if b.solid(c) is None and c not in b.lava:
            await b.probe(c)
    lava = [c for c in cells if c in b.lava]
    if lava:
        raise SkillFailure("portal.no_site", f"lava at {_triple(lava[0])} in the built site at {_triple(plan.site.origin)}", partial=bool(run.evidence))
    digs = [c for c in plan.must_be_clear() if b.solid(c) is True or _leaves(b, c)]
    holes = [c for c in plan.must_be_solid() if b.solid(c) is False]
    if len(digs) > BUILT_MAX_DIGS or len(holes) > BUILT_MAX_FILLS:
        raise SkillFailure("portal.no_site", f"built site at {_triple(plan.site.origin)}: {len(digs)} blocks to dig, {len(holes)} floor holes (a hillside or a drop)", partial=bool(run.evidence))
    s, feet = await run.feet()
    ps = plan.pillar_stand()
    box = cell_box(pool.cells, run.risk.lava_avoid_margin_blocks + 0.2)
    try:
        legs = route_out_and_around(feet, Vec3(ps.x + 0.5, float(ps.y), ps.z + 0.5), [bx for bx in [box] if bx is not None])
        if len(legs) > 1 and box is not None and inside((feet.x, feet.z), box):
            await walk_legs(run, legs[:1], tol=0.6)  # out of the pool's margin first, straight away from it
            legs = legs[1:]
        await walk_legs(run, legs, tol=0.8)
    except SkillFailure as f:
        if f.reason in DEADLY_OR_BLIND:
            raise
        run.trace(f"built site {_triple(plan.site.origin)}: walk beside it {f.reason}; building from here")
    for c in cells:
        if b.solid(c) is None and c not in b.lava:
            await b.probe(c, refresh=True)
    # water standing in the frame plane or its access, or beside the trench and the frame's bottom row (it would run into
    # them: live S2 055517's leftover one-deep pool beside a built site left the cast's contact water unscoopable): a
    # block placed into each water cell removes it (those in the frame are dug again below)
    rim = {n for c in plan.trench() + [plan.at(u, 1, 0) for u in range(plan.width)] for n in (c.offset(1, 0, 0), c.offset(-1, 0, 0), c.offset(0, 0, 1), c.offset(0, 0, -1))}
    rim -= set(plan.trench()) | set(plan.must_be_clear())
    for c in rim:
        if b.solid(c) is None and c not in b.lava:
            await b.probe(c)
    if any(c in b.lava for c in rim):
        raise SkillFailure("portal.no_site", f"lava beside the frame of the built site at {_triple(plan.site.origin)}", partial=bool(run.evidence))
    wet = [c for c in plan.must_be_clear() + plan.trench() + sorted(rim, key=lambda c: (c.y, c.x, c.z)) if _water(b, c)]
    if wet:
        await b.place_all(sorted(wet, key=lambda c: c.y), stands=plan.stands())
    await clear_plane(run, b, plan)
    filled = 0
    for _ in range(2):
        pad = [c for c in plan.must_be_solid() if b.solid(c) is False or _water(b, c) or _leaves(b, c)]
        pad += [c.offset(0, -1, 0) for c in plan.trench() if b.solid(c.offset(0, -1, 0)) is False and c.offset(0, -1, 0) not in b.lava]
        if not pad:
            break
        filled += await b.place_all(sorted(set(pad), key=lambda c: (c.y, c.x, c.z)), stands=plan.stands())
    bad = await _validate_site(run, b, plan, sealed_ok=True, unknown_floor_ok=True)
    if bad is not None:
        raise SkillFailure("portal.no_site", f"built site at {_triple(plan.site.origin)}: {bad}", partial=bool(run.evidence))
    plat = await scoop_platform(run, b, plan, pool)
    run.note(f"built the frame site at {_triple(plan.site.origin)} facing the pool ({plan.site.front.name.lower()}): {filled} pad block(s) placed, {len(digs)} block(s) to dig" + (f"; a scoop platform of {plat} cell(s) toward the pool" if plat else ""))


def platform_cells(plan: FramePlan, pool: LavaPool, margin: float) -> list[tuple[BlockPos, BlockPos, BlockPos]]:
    """(floor, feet, head) cells of the scoop platform: the ground between the stands and the pool, across the frame's
    width and one column either side, up to the lava margin of the pool (the scoop stands keep it; their eyes reach the
    near rows of the pool from there)."""
    out = []
    lava = list(pool.cells)
    for w in range(plan.stand_front + 1, plan.stand_front + 6):
        row = []
        for u in range(-1, plan.width + 1):
            feet = plan.at(u, 1, -w)
            centre = Vec3(feet.x + 0.5, float(feet.y), feet.z + 0.5)
            if any(horizontal_gap(centre, l) < margin - 0.5 for l in lava) or feet in pool.cells or feet.offset(0, -1, 0) in pool.cells:
                row = []
                break
            row.append((feet.offset(0, -1, 0), feet, feet.offset(0, 1, 0)))
        if not row:
            break
        out += row
    return out


async def scoop_platform(run: FieldRun, b: Builder, plan: FramePlan, pool: LavaPool) -> int:
    """The ground between a built site's stands and the pool made walkable (best effort): holes and water in its floor
    filled, blocks and leaves in its feet and head cells dug. The lava trips' scoop stands lie there, a straight walk
    from the frame (live-like sims: trips to stands round the pool walked into a lake and a river and up banks)."""
    cells = platform_cells(plan, pool, run.risk.lava_avoid_margin_blocks)
    done = 0
    for floor, feet, head in cells:
        for c in (floor, feet, head):
            if b.solid(c) is None and c not in b.lava:
                await b.probe(c)
    if any(c in b.lava for row in cells for c in row):
        return 0
    for _, feet, head in cells:
        for c in (head, feet):
            if b.solid(c) is True or _leaves(b, c):
                try:
                    await _dig_cell(run, b, plan, c)
                    done += 1
                except SkillFailure as f:
                    if f.reason in DEADLY_OR_BLIND:
                        raise
    holes = [floor for floor, _, _ in cells if b.solid(floor) is False or _water(b, floor)]
    if holes:
        try:
            done += await b.place_all(sorted(holes, key=lambda c: (c.y, c.x, c.z)), stands=plan.stands())
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND or f.reason == "survival.lava_in_plan":
                raise
            run.trace(f"scoop platform: {f.reason} {f.detail[:80]}")
    return done


def pool_lava_only(pool: set[BlockPos], exposed: list[Any], cell: BlockPos, eye: Vec3 | None = None, *, cone_deg: float = 15.0) -> bool:
    """The lava a break exposed (positions the motor reported) is the recorded pool's own, not lava nobody knew (an
    earlier attempt's spill, a cave): only the pool's lava beside a cell dug next to it is expected. With ``eye``, a
    position a pool cell explains also counts: a pixel reading's raised-plane estimate of pool lava lying farther along
    the same bearing and lower (live S2 v2 105710: the pool 7 b away, read about 1 b in front of the feet, stopped a
    repair dig "exposed lava at (715, 65, 46)"; the broken block was grass)."""
    lava = [BlockPos(int(math.floor(p[0])), int(math.floor(p[1])), int(math.floor(p[2]))) for p in exposed if len(p) == 3]
    if lava:
        return all(q in pool or _beside_pool(pool, q) or (eye is not None and _explained_by_pool(pool, eye, p, cone_deg)) for q, p in zip(lava, [p for p in exposed if len(p) == 3]))
    return any(cell.offset(dx, 0, dz) in pool or cell.offset(dx, -1, dz) in pool for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)))


POOL_EDGE_SLACK = 2
"""A lava position 1-3 levels above a recorded pool cell and within this many cells of it horizontally is a pixel
estimate of that pool on the detector's raised plane (live-like v3 sim: a log dug 1 b from a forest pool, read 6 of its
20 cells, "exposed lava" a level above the rim). Lava at the pool's own level beside it (an unread cell or a spill) and
an earlier attempt's spill 6 blocks out (live S2 060940) still stop the dig."""


def pool_cells_exposed(pool: LavaPool, f: SkillFailure) -> list[BlockPos]:
    """The lava cells a ``motor.lava_exposed`` failure reported that continue the recorded pool: at a pool cell's level
    and within 2 cells of it (through each other; a pool read in part has gaps between the cells read)."""
    if f.reason != "motor.lava_exposed" or not pool.cells:
        return []
    cells = {BlockPos(int(math.floor(p[0])), int(math.floor(p[1])), int(math.floor(p[2]))) for p in f.data.get("lava", ()) if len(p) == 3}
    levels = {c.y for c in pool.cells}
    cells = {c for c in cells if c.y in levels and c not in pool.cells}
    out: set[BlockPos] = set()
    known = set(pool.cells)
    grew = True
    while grew:
        grew = False
        for c in list(cells - out):
            if any(abs(n.x - c.x) <= 2 and abs(n.z - c.z) <= 2 and n.y == c.y for n in known | out):
                out.add(c)
                grew = True
    return sorted(out, key=lambda c: (c.y, c.x, c.z))


def _beside_pool(pool: set[BlockPos], q: BlockPos) -> bool:
    return any(abs(q.x - c.x) <= POOL_EDGE_SLACK and abs(q.z - c.z) <= POOL_EDGE_SLACK and c.y + 1 <= q.y <= c.y + 3 for c in pool)


def _explained_by_pool(pool: set[BlockPos], eye: Vec3, p: Any, cone_deg: float) -> bool:
    px, py, pz = float(p[0]), float(p[1]), float(p[2])
    dp = math.hypot(px - eye.x, pz - eye.z)
    bp = math.degrees(math.atan2(-(px - eye.x), pz - eye.z))
    for c in pool:
        if c.y + 0.9 > py + 1e-6:
            continue
        cx, cz = c.x + 0.5, c.z + 0.5
        if math.hypot(cx - eye.x, cz - eye.z) <= dp + 0.5:
            continue
        if abs(((math.degrees(math.atan2(-(cx - eye.x), cz - eye.z)) - bp + 180.0) % 360.0) - 180.0) <= cone_deg:
            return True
    return False


async def _pool_lava_only(run: FieldRun, f: SkillFailure, cell: BlockPos) -> bool:
    _, feet = await run.feet()
    return pool_lava_only(known_pool(run).cells, list(f.data.get("lava", ())), cell, run.mc.eye(feet))


async def _dig_cell(run: FieldRun, b: Builder, plan: FramePlan, c: BlockPos) -> None:
    """Dig a trench cell or pit ``c``. One F3 shows empty already is left as it is (live S2 054222: the trench cell
    was a hole in the floor, and a break aimed into the air read the stand's own block as hiding it, twice). From each
    stand, nearest first, the cell is probed again and broken; a stand from which a nearer block hides it gives way to
    the next, and the outcome notes which stand dug it."""
    hidden: list[str] = []
    stands = plan.stands()
    stands.sort(key=lambda s: Vec3(s.x + 0.5, s.y + 1.6, s.z + 0.5).distance(Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5)))
    for stand in stands[:4]:
        try:
            await b.goto(stand)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            hidden.append(f"stand {_triple(stand)}: {f.reason}")
            continue
        if await b.probe(c, refresh=True) is False and c not in b.lava and not _leaves(b, c):
            if hidden:
                run.note(f"{_triple(c)} read empty from stand {_triple(stand)}")
            return  # already open (air, or a fluid other than lava): nothing to dig
        try:
            await b.clear(c)
        except SkillFailure as f:
            if f.reason == "motor.lava_exposed" and await _pool_lava_only(run, f, c):
                run.note(f"digging {_triple(c)} opened onto the pool's own lava (expected beside the pool)")
                return
            if f.reason != "motor.target_occluded":
                raise
            hidden.append(f"stand {_triple(stand)}: {f.detail}")
            continue
        if hidden:
            run.note(f"dug {_triple(c)} from stand {_triple(stand)} after {len(hidden)} other stand(s): {hidden[-1]}")
        return
    raise SkillFailure("motor.target_occluded", f"{_triple(c)} could not be dug from {len(hidden)} stands ({'; '.join(hidden[-3:])}): dig it by hand (mine_at), then build_portal resumes", partial=bool(run.evidence))


async def stage_first_water(run: FieldRun, st: CastState) -> tuple[BlockPos, BlockPos] | None:
    """Put water in the contact of the first uncast cell when that contact is in the trench
    (contained). Returns (target, contact) when water was verified there."""
    for step in st.plan.cast_steps():
        target = st.plan.at(*step.target)
        state, bid = await block_in(run, target)
        if state is CellState.SOLID and bid == OBSIDIAN:
            continue
        if step.contact[1] != 0:
            return None  # a mid-air contact is never staged (it would spread); portal.cast pours it
        contact = st.plan.at(*step.contact)
        cstate, cid = await block_in(run, contact)
        if cstate is CellState.SOLID:
            # a block in the contact cell (an earlier failed pour's obsidian / cobblestone: live S2 062544, every resume
            # then failed portal.pour_failed "(-70, 68, -14) hides" its own faces): dig it out first; obsidian needs a
            # diamond pickaxe, so a frame with obsidian there is given up for a new site
            if cid is not None and "obsidian" in cid:
                raise SkillFailure("portal.site_spoiled", f"{cid} in the contact cell {_triple(contact)} beside {_triple(target)} (an earlier pour's leftover)", partial=bool(run.evidence))
            await _dig_cell(run, Builder(run, materials=run.pcfg.scaffold_blocks), st.plan, contact)
            run.note(f"dug {cid} out of the contact cell {_triple(contact)} before staging water")
        found = await fluid_at(run, contact, "water")
        counts = await bucket_counts(run)
        if found is None or counts.water:
            # water already there may be flowing in from a source outside the frame (live S2 055517's leftover pool:
            # the cast's scoop back then failed, a bucket takes only a source): with a water bucket held, a source of
            # our own is poured over it
            if not counts.water:
                raise SkillFailure("portal.no_water", f"no water bucket to stage beside the first frame cell {_triple(target)}: fill the bucket at water (look at a water source, bucket action=fill fluid=water), then build_portal again; the scaffold at {_triple(st.plan.site.origin)} is kept and resumed", partial=bool(run.evidence))
            faces = st.plan.faces_into(contact, st.is_solid)
            stand = stand_for(run, st, [faces], [])
            if stand is None:
                raise SkillFailure("portal.pour_failed", f"no stand reaches {contact}", partial=bool(run.evidence))
            await go_stand(run, st, stand)
            await pour(run, WATER_BUCKET, faces)
            if await fluid_at(run, contact, "water") is None:
                raise SkillFailure("portal.water_not_ready", f"no water read in {contact} after the pour", partial=bool(run.evidence))
        return target, contact
    return None


def publish_ready(run: FieldRun, target: BlockPos, contact: BlockPos) -> None:
    wc = water_contact(target, [contact])
    run.publish(
        FrameCellChecked(
            skill=run.name,
            dimension=Dimension.OVERWORLD.value,
            target=_triple(target),
            contact=_triple(contact),
            water_in_or_beside=wc.water_in_or_beside,
            water_only_below=wc.water_only_below,
            tick=run.now_tick(),
        )
    )


async def _resume(run: FieldRun, plan: FramePlan, supply: LavaSupply) -> Outcome:
    """Re-open the cast on a recorded frame: the next uncast cell's water staged in the trench,
    or a water-only check beside it (poured, read, scooped straight back)."""
    if supply is LavaSupply.RESERVOIR and not plan.reservoir:
        raise SkillFailure("portal.no_bucket", "the recorded frame has no reservoir and only one bucket is held")
    st = await init_cast_state(run, plan, known_pool(run), supply)
    nxt = None
    obsidian = 0
    for step in plan.cast_steps():
        state, bid = await block_in(run, plan.at(*step.target))
        if state is CellState.SOLID and bid == OBSIDIAN:
            obsidian += 1
            continue
        nxt = step
        break
    run.data.update({"resumed": True, "plan": plan.describe(), "supply": supply.value, "obsidian": obsidian})
    if nxt is None:
        s = await run.snap(F3)
        run.add_evidence([s.f3_evidence(f"all {obsidian} frame cells read obsidian")])
        return run.succeeded(f"frame at {_triple(plan.site.origin)} already cast ({obsidian} obsidian): nothing to stage")
    staged = await stage_first_water(run, st)
    if staged is not None:
        target, contact = staged
        publish_ready(run, target, contact)
        s2 = await fluid_at(run, contact, "water")
        if s2 is not None:
            run.add_evidence([s2.f3_evidence(f"water staged in {_triple(contact)} beside {_triple(target)}")])
        return run.succeeded(f"frame at {_triple(plan.site.origin)} resumed ({obsidian} obsidian); water beside {_triple(target)}")
    target, contact, seen = await check_contact(run, st, nxt)
    run.add_evidence([seen.f3_evidence(f"water checked in {_triple(contact)} beside {_triple(target)} (scooped back)")])
    return run.succeeded(f"frame at {_triple(plan.site.origin)} resumed ({obsidian} obsidian); water checked beside {nxt.label}")


async def _prepare_pool(run: FieldRun, p: PreparePoolParams) -> Outcome:
    await run.require_overworld("portal.wrong_dimension", "portal.perception_unknown")
    await clear_of_loose_lava(run)
    supply = await _supply_mode(run, p.supply)
    if p.resume and frame_records(run.view):
        plan, _ = load_plan(run)
        try:
            return await _resume(run, plan, supply)
        except SkillFailure as f:
            if f.reason != "portal.site_spoiled":
                raise
            run.note(f"the frame recorded at {_triple(plan.site.origin)} is spoiled ({f.detail}): planning a new site")
    pool = known_pool(run)
    s, feet = await run.feet()
    ground = await ground_level(run, feet)  # the ground the player came on (not the top of find_lava's view pillar)
    sweep = await sweep_for_lava(run, pitches=(25.0, 45.0), step_deg=30.0)
    run.add_evidence(sweep.evidence)
    pool.add(sweep.cells)
    need = needed_sources(run)
    read_open = False
    if sweep.view_limited or (len(pool.cells) < need and (pool.cells or sweep.seeds)):
        # a pixel reading never shows the whole pool: read its visible surface on F3 so the frame site and the scoop
        # stands keep clear of all of it, not only of the cells find_lava needed (live-like sim: stands next to
        # unread lava failed motor.lava_ahead and the cast ran out of known sources)
        rd = await verify_lava(run, pool, sweep.seeds, need=None if sweep.view_limited else need, max_looks=2 * run.pcfg.pool_verify_max_looks)
        read_open = rd.open
    if not pool.cells:
        # a pool hidden behind its rim (the model opened it, saw lava, sealed or not): look from above first
        _, _, _, open2, _ = await look_from_above(run, pool, need, pitches=(25.0, 45.0, 10.0), step_deg=30.0)
        read_open = read_open or open2
        s, feet = await run.feet()
    if not pool.cells:
        raise SkillFailure("portal.no_lava", f"no lava recorded and none in {sweep.captures} views from {feet.x:.0f},{feet.y:.0f},{feet.z:.0f}: find_lava first (it records the pool), or goto the lava landmark", partial=bool(run.evidence))
    if len(pool.cells) < need and not read_open:
        # every neighbour of the pool read as no lava: it holds fewer sources than the frame needs
        raise SkillFailure("portal.pool_too_small", f"{len(pool.cells)} lava cells, the whole pool surface read, {need} needed (one bucket of lava per frame block): find another pool (find_lava)", partial=bool(run.evidence))
    # the pool as read is recorded before any site is tried: a call that finds no site leaves it known (live S2 065746:
    # the site search ended down the bank out of sight of the pool, and find_lava from there, knowing no pool, saw no
    # lava and sent the model 40 blocks away from it)
    record_growth(run, s, pool)
    floor_y = pool.floor_y()
    assert floor_y is not None
    gap = run.risk.lava_avoid_margin_blocks + run.pcfg.site_front_gap_blocks
    b = Builder(run, materials=run.pcfg.scaffold_blocks)
    pool_box = cell_box(pool.cells, run.risk.lava_avoid_margin_blocks + 0.2)
    b.keep_out = [pool_box] if pool_box is not None else []
    b.lava_ok = lambda exposed, cell, eye: pool_lava_only(pool.cells, exposed, cell, eye)
    built: FramePlan | None = None
    built_why: list[str] = []
    if run.pcfg.site_mode == "build":
        level = built_level(floor_y, ground)
        queue = await rank_by_work(run, b, built_candidates(run, pool, level, feet, supply, gap, set(b.lava)))
        tried: set[tuple[int, int, int, str]] = set()
        replans = 0
        while queue:
            cand = queue.pop(0)
            key = (cand.site.origin.x, cand.site.origin.y, cand.site.origin.z, cand.site.front.name)
            if key in tried:
                continue
            tried.add(key)
            try:
                await make_site(run, b, cand, pool)
                await build_scaffold(run, b, cand, fill_floor=True)
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                built_why.append(f"{_triple(cand.site.origin)}: {f.reason} {f.detail[:120]}")
                grown = pool_cells_exposed(pool, f)
                if grown and replans < 2:
                    # a dig opened onto more of the pool than was read (a forest pool seen in part: live-like v3 sim):
                    # the pool grows and the sites are planned again around all of it
                    replans += 1
                    pool.add(grown)
                    record_growth(run, await run.snap(F3), pool)
                    run.note(f"a dig showed {len(grown)} more cell(s) of the pool: sites planned again around {len(pool.cells)}")
                    queue = await rank_by_work(run, b, built_candidates(run, pool, level, feet, supply, gap, set(b.lava)))
                continue
            built = cand
            break
        if built is None:
            run.note(f"no built site worked ({'; '.join(built_why[-2:]) or 'none planned'}): searching the terrain")
    cands = []
    for level in site_levels(floor_y, ground):
        cands += candidate_sites(
            pool.cells,
            level,
            rings=run.pcfg.site_search_rings,
            interior=run.ff.portal_interior,
            reservoir=supply is LavaSupply.RESERVOIR,
            stand_front=run.pcfg.stand_front_blocks,
            reservoir_front=run.pcfg.reservoir_front_blocks,
            pillar_u=run.pcfg.pillar_cell_u,
            stand_gap=gap,
            near=feet,
            limit=run.pcfg.site_max_candidates,
        )
    if not cands and built is None:
        raise SkillFailure("portal.no_site", f"no frame site keeps clear of the {len(pool.cells)} lava cells: goto open ground 5-8 b from the pool on another side, then build_portal: it plans again from there", partial=bool(run.evidence))
    plan: FramePlan | None = built
    why: list[str] = []
    stuck: list[str] = []  # walks to a site that failed without the feet moving (the player, not the site, is the problem)
    dead_ends: list[tuple[Vec3, float]] = []  # (where the feet stood, bearing) of walks that did not move from there
    repairable: list[tuple[int, int, FramePlan]] = []  # (repairs the cells read so far need, order, site)

    def same_way(here: Vec3, ps: BlockPos) -> bool:
        """A walk from ``here`` toward ``ps`` goes the way an earlier walk from the same spot could not move (a hillside,
        a wall): it would fail the same way (live S2 v5 sim: three sites up the hill east of the pool in a row ended the
        search "stuck" though the valley sites west were free)."""
        b = yaw_to(here, Vec3(ps.x + 0.5, here.y, ps.z + 0.5))
        return any(here.distance(p) < 0.5 and abs(((b - y + 180.0) % 360.0) - 180.0) <= SAME_WAY_DEG for p, y in dead_ends)

    async def approach(cand: FramePlan, ps: BlockPos) -> bool:
        """Walk to ``ps`` beside a site; False (with the reason in ``why``) when the walk failed."""
        nonlocal stuck
        s, feet = await run.feet()
        if same_way(feet, ps):
            why.append(f"{_triple(cand.site.origin)}: the way there is blocked (an earlier walk that way did not move)")
            return False
        try:
            if feet_block(feet).y < ps.y:
                await b.climb_out(feet_block(feet), ps)  # a one-deep hole or pool: the walks below cannot jump out
                s, feet = await run.feet()
            box = cell_box(pool.cells, run.risk.lava_avoid_margin_blocks + 0.2)
            if box is not None and inside((feet.x, feet.z), box):
                # right beside the pool (goto the lava, tol=3): step straight away from it out of its margin first; a
                # walk along the pool is refused lava ahead every time (S2 bank sim: 16 sites, all motor.lava_ahead)
                exits = [Vec3(box[0] - 0.3, feet.y, feet.z), Vec3(box[2] + 0.3, feet.y, feet.z), Vec3(feet.x, feet.y, box[1] - 0.3), Vec3(feet.x, feet.y, box[3] + 0.3)]
                await walk_legs(run, [min(exits, key=lambda e: e.horizontal_distance(feet))])
                s, feet = await run.feet()
            # water read in the floor (an earlier attempt's pour left a one-deep pool there, live S2 055517) is walked
            # around: a walk that steps in cannot jump back out
            wet = [cell_box([c], 0.35) for c, i in b.cells.ids.items() if i is not None and "water" in i and c.y <= feet_block(feet).y - 1 and abs(c.x + 0.5 - feet.x) + abs(c.z + 0.5 - feet.z) <= 20.0]
            legs = route_around(feet, Vec3(ps.x + 0.5, float(ps.y), ps.z + 0.5), [bx for bx in [box, *wet] if bx is not None])
            # every leg, the last to the stand included, is an ordinary walk (steps up and down the F3 probe confirms,
            # jumps allowed); Builder.goto then only centres the feet on the stand. Live S2 080804: the frame sites lay
            # one step below a bank, the way there one step up and two down, and Builder.goto (sneaking, no jumps)
            # failed motor.blocked at every site
            await walk_legs(run, legs, tol=0.6)
            await b.goto(ps)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            why.append(f"{_triple(cand.site.origin)}: {f.reason}")
            _, here = await run.feet()
            # only a walk that cannot move at all says the player is stuck (lava ahead says the route, not the player),
            # and only when it cannot move whichever way it turns: the next sites that way are skipped instead
            unmoved = here.distance(feet) < 0.5 and f.reason in ("motor.blocked", "motor.no_progress")
            if unmoved:
                dead_ends.append((here, yaw_to(here, Vec3(ps.x + 0.5, here.y, ps.z + 0.5))))
            stuck = stuck + [f.reason] if unmoved else []
            if len(stuck) >= 3:
                raise SkillFailure("portal.no_site", f"stuck at {here.x:.1f},{here.y:.1f},{here.z:.1f}: the walk to {len(stuck)} sites in a row did not move ({stuck[-1]}); get out (move keys=forward,jump toward open floor) and build_portal again: it plans again from where you stand", partial=bool(run.evidence))
            return False
        return True

    def defer(i: int, cand: FramePlan) -> None:
        fill, dig, unfixable = site_repairs(b, cand)
        if unfixable is None and len(fill) + len(dig) <= run.pcfg.site_max_repairs:
            repairable.append((len(fill) + len(dig), i, cand))

    for i, cand in enumerate(cands if plan is None else []):
        if cand.obsidian_needed != run.ff.frame_obsidian:
            raise SkillFailure("portal.no_site", "frame geometry disagrees with fact portal.frame")
        bad = await _precheck_site(run, b, cand)
        if bad is not None:
            why.append(f"{_triple(cand.site.origin)}: {bad}")
            defer(i, cand)
            continue
        if not await approach(cand, cand.pillar_stand()):
            continue
        bad = await _validate_site(run, b, cand)
        if bad is None:
            plan = cand
            break
        why.append(f"{_triple(cand.site.origin)}: {bad}")
        defer(i, cand)
    if plan is None and repairable and run.pcfg.site_max_repairs > 0:
        # no site usable as found (live S2 064548: holes and an earlier attempt's scaffold at every one): repair the
        # ones needing the fewest fixes, re-ranked by what every read since has shown
        ranked = []
        for _, i, cand in repairable:
            fill, dig, unfixable = site_repairs(b, cand)
            if unfixable is None:
                ranked.append((len(fill) + len(dig), i, cand))
        tries = 0
        for _, _, cand in sorted(ranked, key=lambda t: (t[0], t[1])):
            if tries >= run.pcfg.site_repair_tries:
                break
            st = _approach_stand(b, cand)
            if st is None:
                why.append(f"{_triple(cand.site.origin)} (repair): no stand on known floor")
                continue
            tries += 1
            if not await approach(cand, st):
                continue
            try:
                bad = await _repair_site(run, b, cand)
            except SkillFailure as f:
                if f.reason in DEADLY_OR_BLIND:
                    raise
                bad = f"{f.reason} {f.detail[:100]}"
            if bad is None:
                plan = cand
                break
            why.append(f"{_triple(cand.site.origin)} (repair): {bad}")
    if plan is None:
        side = pool_sides(pool, feet)[0].name.lower()
        raise SkillFailure("portal.no_site", f"{len(why) + len(built_why)} frame sites tried from the pool's {side} side, none usable: goto open ground 5-8 b from the pool on another side (not {side}; away from water), then build_portal: it plans again from there (last reasons: {'; '.join((built_why + why)[-3:]) or 'no site'})", partial=bool(run.evidence))
    if plan is not built:
        await build_scaffold(run, b, plan)
    if plan is built and len(pool.cells) < 2 * needed_sources(run):
        # the pool read again from the frame, which faces it from 4-6 b: the cast's trips work from the cells known
        # (live-like v1 sim from the ledge: 12 of 20 read, the cast ran out of sources with 8 unread)
        n0 = len(pool.cells)
        _, here = await run.feet()
        c0 = pool.center()
        sw = await sweep_for_lava(run, pitches=(30.0, 45.0), step_deg=30.0, center_yaw=yaw_to(here, c0) if c0 is not None else None, span_deg=120.0)
        pool.add(sw.cells)
        await verify_lava(run, pool, [*sw.seeds, *(Vec3(c.x + 0.5, c.y + 0.9, c.z + 0.5) for c in sorted(pool.cells, key=lambda c: (c.x, c.z))[:2])], need=None, max_looks=2 * run.pcfg.pool_verify_max_looks)
        if len(pool.cells) > n0:
            run.note(f"read the pool again from the frame: {len(pool.cells)} lava cells (was {n0})")
    st = CastState(plan=plan, pool=pool, supply=supply, solid={c: v for c, v in b.cells.states.items() if v is not None})
    # the frame is recorded as soon as its scaffold stands: a retry after a failed staging resumes it
    s, feet = await run.feet()
    attrs: dict[str, Any] = {"purpose": FRAME_WAYPOINT_PURPOSE, **plan.describe(), "supply": supply.value, "lava_cells": len(pool.cells)}
    run.ctx.coords.propose(CoordKind.WAYPOINT, Dimension.OVERWORLD, Vec3(plan.site.origin.x + 0.5, float(plan.site.origin.y + 1), plan.site.origin.z + 0.5), confidence=0.95, provenance=s.reading(F3).provenance, stamp=s.stamp, proposer=run.name, attrs=attrs)
    record_growth(run, s, pool)
    run.publish(FramePlanned(skill=run.name, plan=plan.describe(), lava_cells=len(pool.cells)))
    staged = await stage_first_water(run, st)
    run.data.update({"plan": plan.describe(), "supply": supply.value, "placed": len(b.placed), "broken": len(b.broken)})
    if staged is None:
        return run.succeeded("frame site scaffolded (no contained contact to stage: portal.cast pours it)")
    target, contact = staged
    publish_ready(run, target, contact)
    s2 = await fluid_at(run, contact, "water")
    if s2 is not None:
        run.add_evidence([s2.f3_evidence(f"water staged in {_triple(contact)} beside {_triple(target)}")])
    return run.succeeded(f"frame at {_triple(plan.site.origin)} scaffolded ({supply.value}); water beside {_triple(target)}")


PREPARE_POOL = FieldSkill(
    field_spec(NAME_PREPARE, "Pick a frame site by the lava, dig the trench, build the non-flammable scaffold and stage water", PreparePoolParams, 3000, 7200, tags=("lava_adjacent",), risk=RiskClass.MEDIUM),
    _prepare_pool,
)


# --- portal.cast -----------------------------------------------------------------------------------------------------------


class CastParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    supply: LavaSupply | None = None


def load_plan(run: FieldRun) -> tuple[FramePlan, dict[str, Any]]:
    recs = frame_records(run.view)
    if not recs:
        raise SkillFailure("portal.site_unknown", "no planned frame recorded: build_portal first (its prepare_pool records the frame)")
    attrs = dict(recs[0].attrs)
    return FramePlan.from_attrs(attrs), attrs


async def _known_solid(run: FieldRun, st: CastState, cells: list[BlockPos]) -> None:
    for c in cells:
        if c in st.solid:
            continue
        state, _ = await block_in(run, c)
        if state is CellState.SOLID:
            st.solid[c] = True
        elif state in (CellState.EMPTY, CellState.FLUID):
            st.solid[c] = False


async def init_cast_state(run: FieldRun, plan: FramePlan, pool: LavaPool, supply: LavaSupply) -> CastState:
    """A cast state for a recorded frame: the natural blocks ``portal.prepare_pool`` verified
    (planning knowledge for stands and rays, not evidence), the scaffold faces the pours click
    (probed), the pits, and whether the reservoir holds lava (read on F3)."""
    st = CastState(plan=plan, pool=pool, supply=supply)
    for c in plan.must_be_solid():
        if c not in plan.pits():
            st.solid[c] = True
    for c in plan.trench():
        st.solid[c.offset(0, -1, 0)] = True
    for step in plan.cast_steps():
        tgt, con = plan.at(*step.target), plan.at(*step.contact)
        await _known_solid(run, st, [plan.back_face(tgt).block, plan.back_face(con).block])
    for pit in plan.pits():
        for c in [pit.offset(0, -1, 0), pit.offset(1, 0, 0), pit.offset(-1, 0, 0), pit.offset(0, 0, 1), pit.offset(0, 0, -1)]:
            st.solid.setdefault(c, True)
        st.solid[pit] = False
    if plan.reservoir:
        r = plan.reservoir_cell()
        st.reservoir_full = await fluid_at(run, r, "lava", st.solid) is not None
    return st


async def _cast(run: FieldRun, p: CastParams) -> Outcome:
    await run.require_overworld("portal.wrong_dimension", "portal.perception_unknown")
    await clear_of_loose_lava(run)
    plan, attrs = load_plan(run)
    supply = await _supply_mode(run, p.supply)
    if supply is LavaSupply.RESERVOIR and not plan.reservoir:
        raise SkillFailure("portal.no_bucket", "the planned frame has no reservoir and only one bucket is held")
    st = await init_cast_state(run, plan, known_pool(run), supply)
    start = run.now_tick()
    box = run.ff.cast_time_box_ticks
    steps = plan.cast_steps()
    for step in steps:
        tgt = plan.at(*step.target)
        state, bid = await block_in(run, tgt)
        if state is CellState.SOLID and bid == OBSIDIAN:
            st.cast[step.label] = OBSIDIAN
            continue
        if await fluid_at(run, plan.at(*step.contact), "water", st.solid) is not None:
            st.water_cells.add(plan.at(*step.contact))
        break
    try:
        for step in steps:
            if st.cast.get(step.label) == OBSIDIAN:
                continue
            if run.now_tick() - start > box:
                raise SkillFailure("portal.time_box", f"{len(st.cast)} of {len(steps)} cells after {(run.now_tick() - start) / TICKS_PER_SECOND:.0f} s: build_portal again resumes the recorded frame", partial=bool(run.evidence))
            await _known_solid(run, st, [plan.at(*step.target).offset(0, -1, 0)])
            await cast_cell(run, st, step)
    except (SkillFailure, MotorAbort):
        # cast_cell clears its own water; this also covers water staged before a time-box stop
        await clear_water(run, st)
        record_growth(run, await run.snap(F3), st.pool)  # a retry resumes with every cell read so far
        raise
    # end holding the water: a single bucket ends each cycle with it; two buckets keep theirs
    counts = await bucket_counts(run)
    run.data.update({"trips": st.trips, "water_placements": st.water_placements, "recasts": dict(st.recasts), "water_ticks": list(st.water_ticks), "water_window": water_window_ticks(run), "pause_stepping": run.mc.stepping, "supply": supply.value, "buckets": dataclasses.asdict(counts)})
    done = sum(1 for v in st.cast.values() if v == OBSIDIAN)
    if done < len(steps):
        raise SkillFailure("portal.frame_incomplete", f"{done} of {len(steps)} cells read obsidian: build_portal again resumes the recorded frame", partial=bool(run.evidence))
    return run.succeeded(f"frame cast: {done} obsidian, {st.trips} lava trips, {st.water_placements} water placements")


CAST = FieldSkill(
    field_spec(NAME_CAST, "Cast the ten-obsidian frame: water first beside each cell, then lava, water back; recast mistakes", CastParams, 4800, 9600, tags=("place_lava_frame_cell", "lava_adjacent"), risk=RiskClass.MEDIUM, milestones=("portal.frame_cast",)),
    _cast,
)


# --- portal.light ------------------------------------------------------------------------------------------------------------


class LightParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


async def _lighter(run: FieldRun) -> str:
    s = await run.snap(HUD)
    for item in run.pcfg.lighters:
        if s.hotbar_index_of(item, any_variant=True) is not None or run.view.inventory.count(item):
            return item
    raise SkillFailure("portal.no_lighter", "no flint and steel or fire charge held: craft flint and steel (iron ingot + flint from gravel), then light_portal")


def portal_seen(s: Any, interior: set[BlockPos]) -> str | None:
    """What shows the lit portal in a snapshot: the F3 targeted block, a detection or the sound."""
    if s.targeted_block in interior and s.targeted_block_id == PORTAL_BLOCK:
        return "f3"
    for d in s.detections_of("block.minecraft.nether_portal"):
        return "detection"
    sub = next((x for x in s.subtitles or () if x.key is not None and PORTAL_SUBTITLE_MARK in x.key), None)
    if sub is not None:
        return "subtitle"
    return None


async def _light(run: FieldRun, p: LightParams) -> Outcome:
    await run.require_overworld("portal.wrong_dimension", "portal.perception_unknown")
    plan, attrs = load_plan(run)
    st = CastState(plan=plan, pool=LavaPool(), supply=LavaSupply.TWO_BUCKETS)
    face = plan.light_face()
    st.solid[face.block] = True
    for c in plan.frame_cells().values():
        st.solid[c] = True
    stand = stand_for(run, st, [[face]], [])
    if stand is not None:
        await go_stand(run, st, stand)
    interior = set(plan.interior_cells())
    lc = plan.light_cell()
    # a portal already burning in the frame (a retry after a lit but unread attempt): record it
    s_in = await look_at(run, Vec3(lc.x + 0.5, lc.y + 0.5, lc.z + 0.5))
    if portal_seen(s_in, interior) == "f3":
        return _portal_lit(run, plan, s_in, "f3", attempts=0, already=True)
    missing = []
    for label, cell in plan.frame_cells().items():
        state, bid = await block_in(run, cell)
        if not (state is CellState.SOLID and bid == OBSIDIAN):
            missing.append(label)
    if missing and run.ff.fire_last:
        # fire last (fact portal.frame): never a flame before every frame cell reads obsidian
        raise SkillFailure("portal.frame_incomplete", f"{len(missing)} of {len(plan.frame_cells())} frame cells not obsidian ({', '.join(missing)}): build_portal first (it resumes the recorded frame at {_triple(plan.site.origin)})")
    # the interior must be clear: break blocks; flowing water drains by itself (waited out
    # first), a water source is scooped when an empty bucket is held, else waited on and re-read
    drain = run.ff.water_flow_interval_ticks * (run.ff.water_flow_range + 1)
    b = Builder(run, materials=run.pcfg.scaffold_blocks)
    for cell in sorted(interior, key=lambda c: -c.y):
        state, bid = await block_in(run, cell)
        if state is CellState.SOLID:
            if bid == PORTAL_BLOCK:
                continue
            await b.clear(cell)
            continue
        if state is CellState.FLUID and bid is not None and "water" in bid:
            await run.mc.wait(drain)
            state, bid = await block_in(run, cell)
            if state is CellState.FLUID and bid is not None and "water" in bid:
                counts = await bucket_counts(run)
                if counts.empty and await scoop(run, cell, "water"):
                    continue
                await run.mc.wait(drain)
                state, bid = await block_in(run, cell)
                if state is CellState.FLUID and bid is not None and "water" in bid:
                    raise SkillFailure("portal.interior_blocked", f"water stays in the frame interior at {_triple(cell)} (no empty bucket to scoop it)", partial=bool(run.evidence))
        if state is CellState.FLUID and bid is not None and "water" not in bid:
            raise SkillFailure("portal.interior_blocked", f"{bid} in the frame interior at {_triple(cell)}", partial=bool(run.evidence))
    lighter = await _lighter(run)
    s0 = await run.snap(F3)
    already = portal_seen(s0, interior)
    for attempt in range(run.pcfg.light_attempts):
        stand = stand_for(run, st, [[face]], [])
        if stand is None:
            raise SkillFailure("portal.pour_failed", "no stand reaches the inside of the bottom row", partial=bool(run.evidence))
        await go_stand(run, st, stand)
        run.require(await run.m.items.select(lighter))
        try:
            await aim_at_block(run.mc, face.block, want_face=face.face, stepping=None)
        except MotorAbort as abort:
            run.keep(abort.result)
            continue
        r = await run.m.items.use(1)
        run.keep(r)
        await run.mc.wait(2)
        s = await run.snap(F3)
        how = portal_seen(s, interior)
        if how is None:
            # look into the frame once more (the crosshair may have moved off the interior)
            c = plan.light_cell()
            s = await look_at(run, Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5))
            how = portal_seen(s, interior)
        if how is not None and (how != already or how == "f3"):
            return _portal_lit(run, plan, s, how, attempts=attempt + 1)
    raise SkillFailure("portal.not_lit", f"no portal block, detection or sound after {run.pcfg.light_attempts} lights inside the frame at {_triple(plan.site.origin)} ({len(missing)} frame cells not obsidian): look at the interior for a block or water, clear it, light_portal again", partial=bool(run.evidence))


def _portal_lit(run: FieldRun, plan: FramePlan, s: Any, how: str, *, attempts: int, already: bool = False) -> Outcome:
    """Record the lit portal (the light cell; F3 provenance only when the portal block was read
    off the F3 targeted-block line, else CALCULATED) and succeed with the evidence that showed it."""
    ev = s.f3_evidence(f"nether portal in the frame ({how})") if how == "f3" else (s.detection_evidence("nether portal block in view") if how == "detection" else s.evidence(ObsChannel.SUBTITLES, EvidenceKind.SUBTITLE, "portal ambient sound"))
    run.add_evidence([ev])
    lc = plan.light_cell()
    prov = s.reading(F3).provenance if how == "f3" else Provenance.CALCULATED
    run.ctx.coords.propose(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(lc.x + 0.5, float(lc.y), lc.z + 0.5), confidence=0.95, provenance=prov, stamp=s.stamp, proposer=run.name, attrs={"lit": True, "frame": plan.describe(), "built_by": run.name})
    run.publish(PortalLit(skill=run.name, dimension=Dimension.OVERWORLD.value, interior=_triple(lc), frame_origin=_triple(plan.site.origin), evidence=how))
    run.data.update({"portal": _triple(lc), "evidence": how, "attempts": attempts, "already_lit": already})
    return run.succeeded(f"portal {'already ' if already else ''}lit at {_triple(lc)} ({how})")


LIGHT = FieldSkill(
    field_spec(NAME_LIGHT, "Light the finished frame with flint and steel (fire last) and read the portal back", LightParams, 600, 2400, risk=RiskClass.LOW, milestones=("portal.lit",)),
    _light,
)


# --- portal.set_base ---------------------------------------------------------------------------------------------------------


class SetBaseParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    respawn: bool = True
    spare_kit: bool = True


async def run_sub_skill(run: FieldRun, name: str, params: dict[str, Any]) -> Outcome:
    """Run another module's skill body inside this call (same lease, same call id)."""
    skill = survival_skill(name)
    sub_call = run.ctx.call.model_copy(update={"skill": name, "params": skill.spec.validate_params(params)})
    sub_ctx = dataclasses.replace(run.ctx, call=sub_call)
    out = await skill.run(sub_ctx)
    run.add_evidence(out.evidence)
    run.deltas.extend(out.ledger_deltas)
    run.note(f"{name}: {out.status.value} {out.reason}")
    return out


async def behind_the_frame(run: FieldRun) -> None:
    """With the pool within reach (a built frame stands 4-6 b from it), the bed and the chest are refused next to
    visible lava (gate.portal.scaffold_not_wood): go round the frame to 2-3 b behind its back wall first."""
    recs = frame_records(run.view)
    pool = known_pool(run)
    if not recs or not pool.cells:
        return
    plan = FramePlan.from_attrs(dict(recs[0].attrs))
    _, feet = await run.feet()
    if min(horizontal_gap(feet, c) for c in pool.cells) > run.ff.block_reach + 1.0:
        return
    goal_cell = plan.at(plan.pillar_u, 1, 3)
    goal = Vec3(goal_cell.x + 0.5, float(goal_cell.y), goal_cell.z + 0.5)
    cells = plan_cells_all(plan)
    frame_box = (min(c.x for c in cells) - 0.3, min(c.z for c in cells) - 0.3, max(c.x for c in cells) + 1.3, max(c.z for c in cells) + 1.3)
    pool_box = cell_box(pool.cells, run.risk.lava_avoid_margin_blocks + 0.2)
    try:
        await walk_legs(run, route_out_and_around(feet, goal, [bx for bx in (frame_box, pool_box) if bx is not None]), tol=0.8)
    except SkillFailure as f:
        if f.reason in DEADLY_OR_BLIND:
            raise
        run.note(f"could not get behind the frame ({f.reason}): the bed and chest are tried from here")


def plan_cells_all(plan: FramePlan) -> list[BlockPos]:
    return list(plan.frame_cells().values()) + plan.corners() + plan.back_wall()


async def _set_base(run: FieldRun, p: SetBaseParams) -> Outcome:
    await run.require_overworld("portal.wrong_dimension", "portal.perception_unknown")
    portals = [e for e in run.view.coords.query(CoordKind.OW_PORTAL, Dimension.OVERWORLD, include_proposed=True)]
    if not portals:
        raise SkillFailure("portal.site_unknown", "no Overworld portal recorded (portal.light)")
    await behind_the_frame(run)
    parts: dict[str, str] = {}
    failures: list[Outcome] = []
    if p.respawn:
        out = await run_sub_skill(run, "survival.set_respawn", {"near": "ow_portal", "max_blocks": run.pcfg.base_max_blocks})
        parts["respawn"] = out.status.value
        if out.status is not OutcomeStatus.SUCCEEDED:
            failures.append(out)
    if p.spare_kit:
        out = await run_sub_skill(run, "survival.place_spare_kit", {"near": "ow_portal"})
        parts["spare_kit"] = out.status.value
        if out.status is not OutcomeStatus.SUCCEEDED:
            failures.append(out)
    run.data.update(parts)
    if failures:
        f = failures[0]
        if f.status is OutcomeStatus.UNAVAILABLE:
            # keep what the other sub-skill did (evidence and ledger deltas) in the outcome
            reason = f.reason if f.reason in ("core.not_configured", "core.unavailable") else "core.unavailable"
            raise SkillFailure(reason, f"{f.skill}: {f.reason} {f.detail}"[:300], partial=bool(run.evidence))
        raise SkillFailure("portal.base_incomplete", f"{f.skill}: {f.reason} {f.detail}"[:300], partial=bool(run.evidence))
    return run.succeeded("respawn point set beside the portal and spare kit placed")


SET_BASE = FieldSkill(
    field_spec(NAME_SET_BASE, "Make the portal a base: bed clicked (respawn message read) and a spare-kit chest within 8 blocks", SetBaseParams, 1800, 4800, tags=("uses_bed", "open_chest"), risk=RiskClass.LOW, milestones=("portal.respawn_set", "portal.spare_kit_chest")),
    _set_base,
)


PORTAL_SKILLS: tuple[FieldSkill, ...] = (FIND_LAVA, PREPARE_POOL, CAST, LIGHT, SET_BASE)

__all__ = [
    "CAST",
    "FIND_LAVA",
    "LIGHT",
    "PORTAL_SKILLS",
    "PREPARE_POOL",
    "SET_BASE",
    "CastParams",
    "FindLavaParams",
    "LightParams",
    "PreparePoolParams",
    "SetBaseParams",
    "build_scaffold",
    "known_pool",
    "init_cast_state",
    "load_plan",
    "needed_sources",
    "portal_seen",
    "run_sub_skill",
]
