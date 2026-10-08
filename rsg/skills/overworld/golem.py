"""The village golem: a pillar of the gated safe height first, then the fight from its top.

``overworld.golem_pillar`` walks near the idle golem (it is neutral until hit) and pillars up
``golem.safe_pillar_height`` blocks (conservative 4 until V13 settles 3 vs 4; a golem cannot
hit a player ``golem.cannot_attack_above`` = 2.75 blocks or more above it). Before it builds,
it refuses a pillar whose way down would need a step that brings the golem within that limit
(``overworld.pillar_unsafe``); after building, it measures the stand (:func:`survey_pillar`)
and publishes ``overworld.pillar_built`` (with ``built_before_engagement``: no hit yet, no
angry golem in view) only for a verified stand, which
:class:`~rsg.skills.overworld.signals.PillarTracker` turns into the ``survival.pillar`` signal of
``gate.golem.pillar_first``.

``overworld.kill_golem`` (tagged ``attack_golem``, ``melee``, ``combat``; offered only on that
pillar) re-checks the stand from perception: the pillar's height above the ground two columns
out, the four cells beside the top block open, and every standable surface in the eight
neighbouring columns and the four columns two out at least ``golem.cannot_attack_above``
below the feet (an OCCLUDED or UNKNOWN probe there fails closed). It swings an axe at full
cooldown (fact ``axe.stone.cooldown_s``; no sword) and stops when swings stop landing (the
fact's own note: if hits cannot land from 4, drop the golem option:
``overworld.golem_out_of_reach``).

The golem counts as dead only on positive evidence (:func:`death_evidence`): its death
subtitle, its drops (iron ingots, poppies) seen where it stood, or several readable sweeps in a
row (one of them straight down at the pillar's foot) without it *and* landed hits whose damage
(fact ``axe.stone.damage``) adds up to its health (fact ``golem.health``). An empty or
unreadable sweep alone is never a kill: the player stays on the pillar and the skill ends with
``overworld.golem_survived`` or ``overworld.perception_unknown`` while still on top. Only then
does it climb down the step column beside the pillar (no drop above the voluntary-drop limit)
and pick up the iron.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict

from rsg.core.evidence import EvidenceKind
from rsg.core.observation import Detection, ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor.context import F3
from rsg.motor.geometry import feet_block
from rsg.motor.primitives.blocks import CellProbe, CellState, probe_cell
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure
from rsg.skills.survival.builder import Builder

from .base import FieldRun, FieldSkill, field_spec
from .common import collect, count_of, held_any, sweep_checked, weapon
from .events import PillarBuilt, PillarLeft

GOLEM = "entity.minecraft.iron_golem"
DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
RING_1: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
RING_2_AXES: tuple[tuple[int, int], ...] = ((2, 0), (-2, 0), (0, 2), (0, -2))


def _triple(b: BlockPos) -> tuple[int, int, int]:
    return (b.x, b.y, b.z)


async def find_golem(run: FieldRun, *, pitches: tuple[float, ...] = (0.0, 25.0), around_yaw: float | None = None) -> tuple[Detection, Vec3 | None] | None:
    """The nearest golem detection and its estimated centre (a narrow sweep around ``around_yaw``
    first when given, then all round). None only when readable captures showed no golem;
    ``overworld.perception_unknown`` when every capture had the detection channel unreadable."""
    blind = True
    if around_yaw is not None:
        res = await sweep_checked(run, pitches=pitches, step_deg=30.0, prefixes=(GOLEM,), center_yaw=around_yaw, span_deg=90.0)
        blind = res.blind
        if res.seen:
            best = min(res.seen, key=lambda s: s.det.distance_est if s.det.distance_est is not None else 1e9)
            return best.det, best.pos
    res = await sweep_checked(run, pitches=pitches, step_deg=40.0, prefixes=(GOLEM,))
    if res.seen:
        best = min(res.seen, key=lambda s: s.det.distance_est if s.det.distance_est is not None else 1e9)
        return best.det, best.pos
    if res.blind and blind:
        raise SkillFailure("overworld.perception_unknown", "the detection channel was unreadable while looking for the golem", partial=bool(run.evidence))
    return None


@dataclass
class PillarMeasure:
    """What the probes from the pillar top show.

    ``height``: feet above the ground two columns out (the highest ground found there counts);
    ``open_sides``: the four cells beside the top block are air (a pillar, not a ledge);
    ``clearance_ok``: no standable surface in the neighbouring columns lies less than
    ``golem.cannot_attack_above`` below the feet; ``min_clearance``: the smallest drop from the
    feet to a surface found in the probed band (None when none was found in it);
    ``unknown``: cells whose probe was OCCLUDED or UNKNOWN (the check then fails closed)."""

    height: int
    open_sides: bool
    clearance_ok: bool
    min_clearance: float | None
    unknown: list[BlockPos] = field(default_factory=list)

    @property
    def safe(self) -> bool:
        return self.open_sides and self.clearance_ok and not self.unknown


def _far_points(cell: BlockPos, dx: int, dz: int) -> list[Vec3]:
    """Aim points in the top of ``cell`` on its side away from the pillar (the near half of a
    low cell beside the pillar hides behind the pillar's top block)."""
    sx, sz = (0.0 if dx == 0 else math.copysign(1.0, dx)), (0.0 if dz == 0 else math.copysign(1.0, dz))
    out = []
    for f in (0.42, 0.3, 0.15):
        out.append(Vec3(cell.x + 0.5 + f * sx, cell.y + 0.92, cell.z + 0.5 + f * sz))
    return out


async def probe_beside(run: FieldRun, cell: BlockPos, dx: int, dz: int) -> CellProbe:
    """Probe a cell beside the pillar: the motor's own aim points first, then points in its far
    top half (the ray then passes through the cell before anything behind it)."""
    p = await run.m.blocks.probe(cell)
    if p.state not in (CellState.OCCLUDED, CellState.UNKNOWN):
        return p
    for pt in _far_points(cell, dx, dz):
        q = await probe_cell(run.mc, cell, pt)
        if q.state not in (CellState.OCCLUDED, CellState.UNKNOWN):
            return q
    return p


def clearance_levels(feet_y: int, cannot_attack_above: float) -> list[int]:
    """Cell levels (top first) in which a neighbouring solid block would give a golem a surface
    less than ``cannot_attack_above`` below feet at ``feet_y``: a block at level L is stood on at
    L + 1, so L must satisfy feet_y - (L + 1) >= cannot_attack_above."""
    lowest = math.floor(feet_y - 1 - cannot_attack_above) + 1
    return list(range(feet_y - 1, lowest - 1, -1))


async def survey_pillar(run: FieldRun) -> PillarMeasure:
    """Measure the stand from the pillar top (see :class:`PillarMeasure`)."""
    s, feet = await run.feet()
    here = feet_block(feet)
    cap = run.ff.golem_safe_height + 3
    heights: list[int] = []
    for dx, dz in RING_2_AXES:
        for k in range(1, cap + 1):
            pr = await run.m.blocks.probe(here.offset(dx, -k, dz))
            if pr.state is CellState.SOLID:
                heights.append(k - 1)
                break
            if pr.state in (CellState.OCCLUDED, CellState.UNKNOWN):
                break
    open_sides = True
    for dx, dz in RING_1[:4]:
        p = await run.m.blocks.probe(here.offset(dx, -1, dz))
        if p.state is not CellState.EMPTY:
            open_sides = False
            break
    levels = clearance_levels(here.y, run.ff.golem_cannot_attack_above)
    unknown: list[BlockPos] = []
    min_clear: float | None = None
    if open_sides:
        for dx, dz in RING_1 + RING_2_AXES:
            for lvl in levels:
                if (dx, dz) in RING_1[:4] and lvl == here.y - 1:
                    continue  # read above (open sides)
                c = BlockPos(here.x + dx, lvl, here.z + dz)
                p = await probe_beside(run, c, dx, dz)
                if p.state is CellState.SOLID:
                    gap = float(here.y - (lvl + 1))
                    min_clear = gap if min_clear is None else min(min_clear, gap)
                    break  # the highest surface of this column in the band
                if p.state in (CellState.OCCLUDED, CellState.UNKNOWN):
                    unknown.append(c)
                    break
    clearance_ok = open_sides and min_clear is None and not unknown
    return PillarMeasure(min(heights) if heights else 0, open_sides, clearance_ok, min_clear, unknown)


async def measure_pillar(run: FieldRun) -> tuple[int, bool]:
    """(height of the feet above the surrounding ground, the stand is safe: open sides and every
    neighbouring surface at least ``golem.cannot_attack_above`` below, all probes readable)."""
    m = await survey_pillar(run)
    return m.height, m.safe


# --- overworld.golem_pillar ---------------------------------------------------------------------------------------------


class GolemPillarParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


async def _golem_pillar(run: FieldRun, p: GolemPillarParams) -> Outcome:
    await run.require_overworld()
    found = await find_golem(run)
    if found is None:
        raise SkillFailure("overworld.no_golem", "no iron golem in view")
    det, gpos = found
    if "aggro" in det.tags:
        raise SkillFailure("overworld.golem_not_idle", "the golem is angry: no pillar is built under attack")
    h = run.ff.golem_safe_height
    if gpos is not None:
        s, feet = await run.feet()
        d = feet.horizontal_distance(gpos)
        want = run.ocfg.golem_stand_blocks
        if abs(d - want) > 0.4 and d > 0.5:
            k = (d - want) / d
            goal = Vec3(feet.x + (gpos.x - feet.x) * k, feet.y, feet.z + (gpos.z - feet.z) * k)
            r = await run.m.move.walk_to(goal, 0.5)
            run.keep(r)
            if not r.ok and r.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    item = await held_any(run, run.cfg.building_blocks)
    if item is None:
        raise SkillFailure("survival.not_enough_blocks", "no blocks to pillar with")
    s0, feet0 = await run.feet()
    if h > run.risk.max_voluntary_drop_blocks:
        # a one-block step beside the base, away from the golem, makes the way down a drop within
        # the voluntary-drop limit; a golem standing on it is h - 1 below the feet, which must
        # still be at least the attack limit (else no safe way down exists: refuse to build)
        if h - 1 < run.ff.golem_cannot_attack_above:
            raise SkillFailure("overworld.pillar_unsafe", f"a {h}-block pillar needs a step down (drop limit {run.risk.max_voluntary_drop_blocks}); a golem on it would be {h - 1} below, under the {run.ff.golem_cannot_attack_above:g}-block attack limit")
        if await place_step(run, feet_block(feet0), gpos) is None:
            raise SkillFailure("overworld.pillar_unsafe", f"no step beside the base: the way down a {h}-block pillar would be a drop over {run.risk.max_voluntary_drop_blocks}", partial=bool(run.evidence))
    r = await run.m.move.pillar_up(h, item)
    run.keep(r)
    s1, feet1 = await run.feet()
    rise = round(feet1.y - feet0.y)
    if rise < h:
        raise SkillFailure("overworld.pillar_too_low", f"pillar {rise} of {h} blocks ({r.reason})", partial=bool(run.evidence))
    m = await survey_pillar(run)
    run.data.update({"clearance_ok": m.clearance_ok, "min_clearance": m.min_clearance, "open_sides": m.open_sides, "unknown_cells": [_triple(c) for c in m.unknown]})
    if not m.safe:
        why = "unreadable cells beside it" if m.unknown else ("a block beside the top" if not m.open_sides else f"a surface {m.min_clearance:g} below the feet")
        raise SkillFailure("overworld.pillar_unsafe", f"the {rise}-block pillar is not a safe stand ({why}; the attack limit is {run.ff.golem_cannot_attack_above:g})", partial=bool(run.evidence))
    again = await find_golem(run, pitches=(30.0, 60.0))
    engaged = again is not None and "aggro" in again[0].tags
    top = feet_block(feet1)
    run.publish(PillarBuilt(skill=run.name, dimension=Dimension.OVERWORLD.value, top=_triple(top), height_blocks=rise, built_before_engagement=not engaged, tick=run.now_tick()))
    run.add_evidence([s1.f3_evidence(f"feet {feet0.y:.0f} -> {feet1.y:.0f} on a {rise}-block pillar")])
    run.data.update({"top": _triple(top), "height": rise, "built_before_engagement": not engaged})
    return run.succeeded(f"{rise}-block pillar by the golem (safe height {h})")


GOLEM_PILLAR = FieldSkill(
    field_spec("overworld.golem_pillar", "Pillar up the gated safe golem height beside the idle golem before any hit", GolemPillarParams, 600, 1800, risk=RiskClass.LOW),
    _golem_pillar,
)


async def place_step(run: FieldRun, base: BlockPos, away_from: Vec3 | None) -> BlockPos | None:
    """Place one block on the ground beside ``base`` on the side away from ``away_from``."""
    sides = [(1, 0), (-1, 0), (0, 1), (0, -1)]
    if away_from is not None:
        sides.sort(key=lambda d: -math.hypot(base.x + 0.5 + d[0] - away_from.x, base.z + 0.5 + d[1] - away_from.z))
    b = Builder(run)
    for dx, dz in sides:
        c = BlockPos(base.x + dx, base.y, base.z + dz)
        try:
            if await b.place(c, stands=()):
                return c
            if b.solid(c) is True:
                return c
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            continue
    run.note("no step beside the pillar base")
    return None


# --- overworld.kill_golem -------------------------------------------------------------------------------------------------


class KillGolemParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    descend: bool = True
    collect: bool = True


def in_reach(run: FieldRun, feet: Vec3, golem_center: Vec3, *, slack: float = 0.0) -> bool:
    """The golem's box (its centre, facts golem.height and golem.width) is within entity reach of the eye."""
    eye = run.mc.eye(feet)
    half_w = run.ff.golem_width / 2.0
    top = golem_center.y + run.ff.golem_height / 2.0
    bottom = golem_center.y - run.ff.golem_height / 2.0
    hx = max(abs(eye.x - golem_center.x) - half_w, 0.0)
    hz = max(abs(eye.z - golem_center.z) - half_w, 0.0)
    vy = max(eye.y - top, bottom - eye.y, 0.0)
    return math.sqrt(hx * hx + hz * hz + vy * vy) <= run.ff.entity_reach - 0.1 + slack


async def _hit_signs(run: FieldRun, before: Detection | None) -> bool:
    """A swing landed: a hurt subtitle, or the golem tagged angry where it was not before."""
    s = await run.snap(F3, DETECTIONS, SUBTITLES)
    for key in run.ocfg.golem_hurt_subtitles:
        if s.subtitle(key) is not None:
            return True
    dets = s.detections_of(GOLEM)
    if dets and before is not None:
        d = min(dets, key=lambda x: x.distance_est or 1e9)
        if "aggro" in d.tags and "aggro" not in before.tags:
            return True
    return False


@dataclass
class DeathCheck:
    """One look for the golem's death: ``golem`` (seen again: alive), ``evidence`` (a death
    subtitle or drops: dead), ``readable`` (at least one capture had detections)."""

    golem: tuple[Detection, Vec3 | None] | None
    evidence: str | None
    readable: bool


async def death_evidence(run: FieldRun, last_pos: Vec3 | None, last_yaw: float | None) -> DeathCheck:
    """Look for the golem and for signs of its death: its death subtitle, or its drops (iron
    ingots, poppies) near where it stood. The look includes the foot of the pillar (pitch
    straight down) and the bearing it was last seen on."""
    s = await run.snap(F3, SUBTITLES)
    for key in run.ocfg.golem_death_subtitles:
        if s.subtitle(key) is not None:
            run.add_evidence([s.evidence(SUBTITLES, EvidenceKind.SUBTITLE, f"golem death subtitle {key}")])
            return DeathCheck(None, f"subtitle {key}", True)
    prefixes = (GOLEM,) + tuple(run.ocfg.golem_drop_classes)
    res = await sweep_checked(run, pitches=(85.0,), step_deg=90.0, prefixes=prefixes)
    seen = list(res.seen)
    readable = not res.blind
    if last_yaw is not None:
        near = await sweep_checked(run, pitches=(50.0, 70.0, 30.0), step_deg=30.0, prefixes=prefixes, center_yaw=last_yaw, span_deg=90.0)
        seen += near.seen
        readable = readable or not near.blind
    golems = [x for x in seen if x.det.cls.startswith(GOLEM)]
    if golems:
        best = min(golems, key=lambda x: x.det.distance_est if x.det.distance_est is not None else 1e9)
        return DeathCheck((best.det, best.pos), None, True)
    radius = run.ocfg.golem_collect_radius_blocks
    for x in seen:
        if x.det.cls.startswith(GOLEM):
            continue
        if last_pos is None or (x.pos is not None and x.pos.horizontal_distance(last_pos) <= radius):
            what = f"{x.det.cls} where the golem stood"
            if x.yaw is not None and x.pitch is not None:
                await run.m.aim.look_to(Facing(x.yaw, x.pitch), tol_deg=1.0, stepping=None)
                s2 = await run.snap(F3, DETECTIONS)
                if s2.detections_of(x.det.cls):
                    run.add_evidence([s2.detection_evidence(what)])
            return DeathCheck(None, what, True)
    return DeathCheck(None, None, readable)


async def climb_down(run: FieldRun, height: int) -> None:
    """Leave a pillar without a drop over the voluntary-drop limit: off the side with the step
    block (``overworld.golem_pillar`` placed it) when the pillar is higher than the limit."""
    s, feet = await run.feet()
    top = feet_block(feet)
    limit = run.risk.max_voluntary_drop_blocks
    sides = [(1, 0), (-1, 0), (0, 1), (0, -1)]
    if height > limit:
        base_y = top.y - height
        steps = []
        for dx, dz in sides:
            pr = await run.m.blocks.probe(BlockPos(top.x + dx, base_y, top.z + dz))
            if pr.state is CellState.SOLID:
                steps.append((dx, dz))
        if not steps:
            raise SkillFailure("overworld.not_on_pillar", f"no step beside a {height}-block pillar: the way down is a drop over {limit}", partial=bool(run.evidence))
        sides = steps
    for dx, dz in sides:
        out = Vec3(top.x + 0.5 + dx * 1.0, feet.y, top.z + 0.5 + dz * 1.0)
        r = await run.m.move.walk_to(out, 0.35, sneak=False, allow_jump=False)
        run.keep(r)
        if r.ok:
            s, f2 = await run.feet()
            if height > limit and f2.y > top.y - height + 1.5:
                # on the step: one more step off it
                o2 = Vec3(f2.x + dx * 1.2, f2.y, f2.z + dz * 1.2)
                r2 = await run.m.move.walk_to(o2, 0.4, sneak=False, allow_jump=False)
                run.keep(r2)
            return
        if r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    raise SkillFailure("motor.blocked", "could not step off the pillar", partial=bool(run.evidence))


def hits_to_kill(run: FieldRun) -> int:
    """Landed hits whose damage (fact axe.stone.damage) adds up to the golem's health (fact golem.health)."""
    return int(math.ceil(run.ff.golem_health / max(run.ff.axe_damage, 1e-6)))


async def _kill_golem(run: FieldRun, p: KillGolemParams) -> Outcome:
    await run.require_overworld()
    need = run.ff.golem_safe_height
    m = await survey_pillar(run)
    if m.height < need or not m.safe:
        why = f"unreadable: {', '.join(str(_triple(c)) for c in m.unknown[:3])}" if m.unknown else f"open sides {m.open_sides}, nearest surface {m.min_clearance if m.min_clearance is not None else 'clear'}"
        raise SkillFailure("overworld.not_on_pillar", f"standing {m.height} blocks up ({why}); the gated height is {need}, the attack limit {run.ff.golem_cannot_attack_above:g}")
    height = m.height
    s, feet = await run.feet()
    top = feet_block(feet)
    axe = await weapon(run)
    if axe is None:
        raise SkillFailure("overworld.no_tool", "no axe held (no sword: gate.weapon.no_sword)")
    iron_before = await count_of(run, "minecraft:iron_ingot") or 0
    cooldown = run.ff.axe_cooldown_ticks
    swings = landed = no_hit = 0
    waited = 0
    empty_streak = 0
    dead: str | None = None
    last_pos: Vec3 | None = None
    last_swing: int | None = None
    last_yaw: float | None = None
    budget_ticks = run.ocfg.golem_wait_ticks
    while swings < run.ocfg.golem_swing_budget and dead is None:
        if last_swing is not None:
            # full attack cooldown before the next aim (the golem moves; aim and swing back to back)
            await run.mc.wait(max(0, cooldown - (run.now_tick() - last_swing)))
        try:
            found = await find_golem(run, pitches=(50.0, 30.0, 70.0), around_yaw=last_yaw)
        except SkillFailure as f:
            if f.reason != "overworld.perception_unknown":
                raise
            found = None  # unreadable: not evidence of anything; wait on the pillar
            if waited > budget_ticks:
                raise SkillFailure("overworld.perception_unknown", f"detections unreadable on the pillar ({swings} swings, {landed} landed); staying on top", partial=bool(run.evidence))
            await run.mc.wait(20)
            waited += 20
            continue
        if found is None:
            if landed:
                chk = await death_evidence(run, last_pos, last_yaw)
                if chk.golem is not None:
                    found = chk.golem
                elif chk.evidence is not None:
                    dead = chk.evidence
                    break
                else:
                    empty_streak += 1 if chk.readable else 0
                    if empty_streak >= run.ocfg.golem_death_empty_sweeps and landed >= hits_to_kill(run):
                        dead = f"{landed} landed hits (>= {hits_to_kill(run)}) and {empty_streak} empty looks"
                        break
            if found is None:
                await run.mc.wait(20)
                waited += 20
                if waited > budget_ticks:
                    if landed:
                        raise SkillFailure("overworld.golem_survived", f"the golem left view after {landed} landed hits with no sign of death; staying on the pillar", partial=bool(run.evidence))
                    raise SkillFailure("overworld.no_golem", "the golem is out of view", partial=bool(run.evidence))
                continue
        empty_streak = 0
        det, last_pos = found
        if last_pos is not None:
            last_yaw = math.degrees(math.atan2(-(last_pos.x - feet.x), last_pos.z - feet.z))
        if last_pos is None or not in_reach(run, feet, last_pos, slack=0.5):
            # an idle golem wanders: wait for it to come within reach (an angry one comes by itself)
            if waited > budget_ticks:
                raise SkillFailure("overworld.golem_out_of_reach", f"the golem stayed out of reach of the {height}-block pillar", partial=bool(run.evidence), retryable=True)
            await run.mc.wait(10)
            waited += 10
            continue
        run.require(await run.m.items.select(axe))
        r = await run.m.aim.aim_at_detection(det)
        run.keep(r)
        if not r.ok:
            await run.mc.wait(5)
            continue
        # aim at the top of the golem's box: from the pillar top that is the nearest part
        s, feet = await run.feet()
        eye = run.mc.eye(feet)
        gtop = Vec3(last_pos.x, last_pos.y + run.ff.golem_height / 2.0 - 0.15, last_pos.z)
        dx, dy, dz = gtop.x - eye.x, gtop.y - eye.y, gtop.z - eye.z
        yaw = math.degrees(math.atan2(-dx, dz))
        pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
        rr = await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=1.0, stepping=None)
        run.keep(rr)
        if last_swing is None:
            await run.mc.wait(max(0, cooldown - 4))  # the first swing also waits out the cooldown of selecting the axe
        await run.mc.ensure_running()
        await run.mc.body.attack(1)
        last_swing = run.now_tick()
        swings += 1
        if await _hit_signs(run, det):
            landed += 1
            no_hit = 0
        else:
            no_hit += 1
            if no_hit >= run.ocfg.golem_no_hit_swings and not landed:
                raise SkillFailure("overworld.golem_out_of_reach", f"{swings} swings from a {height}-block pillar did not land", partial=bool(run.evidence))
        s = await run.snap(F3)
        if s.dead:
            raise SkillFailure("core.death", "died on the pillar")
    if dead is None and landed:
        # the swing budget ran out: one more look for the death before deciding
        chk = await death_evidence(run, last_pos, last_yaw)
        dead = chk.evidence
    run.data.update({"swings": swings, "landed": landed, "death_evidence": dead})
    if dead is None:
        raise SkillFailure("overworld.golem_survived", f"{swings} swings, {landed} landed, no sign of death; staying on the pillar", partial=bool(run.evidence))
    if p.descend:
        await climb_down(run, height)
        run.publish(PillarLeft(skill=run.name, dimension=Dimension.OVERWORLD.value, top=_triple(top)))
    if p.collect and last_pos is not None:
        await collect(run, last_pos, wanted=["minecraft:iron_ingot", "minecraft:poppy"], radius=run.ocfg.golem_collect_radius_blocks)
    iron_after = await count_of(run, "minecraft:iron_ingot") or 0
    run.data.update({"iron_before": iron_before, "iron_after": iron_after})
    if iron_after <= iron_before:
        raise SkillFailure("overworld.nothing_seen", f"the golem died but no iron was picked up ({iron_before} -> {iron_after})", partial=bool(run.evidence))
    s = await run.snap()
    run.add_evidence([s.hud_evidence(f"iron {iron_before} -> {iron_after} after the golem")])
    return run.succeeded(f"golem killed in {swings} swings ({dead}); iron {iron_before} -> {iron_after}")


KILL_GOLEM = FieldSkill(
    field_spec("overworld.kill_golem", "Fight the golem from the pillar top with an axe at full cooldown, climb down, take the iron", KillGolemParams, 1800, 4800, tags=("attack_golem", "melee", "combat"), risk=RiskClass.MEDIUM),
    _kill_golem,
)

__all__ = [
    "GOLEM_PILLAR",
    "KILL_GOLEM",
    "DeathCheck",
    "PillarMeasure",
    "clearance_levels",
    "climb_down",
    "death_evidence",
    "find_golem",
    "hits_to_kill",
    "measure_pillar",
    "place_step",
    "survey_pillar",
]
