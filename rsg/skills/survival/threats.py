"""``survival.evade_threat``: get clear of a melee threat (a creeper at the base) and stay clear.

Not one of the required names, but the answer the playbook gives for a creeper ("walk 7
blocks away") stretched to what a slow agent needs: hostile mobs keep following an aggro'd
player within their follow range, so a creeper merely pushed past the 7-block fuse-cancel
distance comes back. The skill retreats until the threat is past ``evade_distance_blocks``
(dead reckoning on F3 while it is behind the player), looks back to confirm the distance
from the detection, then optionally keeps watch (re-retreating when it is seen closer than
``evade_min_blocks``) and optionally seals in where it stands.

Terrain: each flee heading is probed briefly first; a heading the ground stops is remembered
for that spot and the legs follow the obstacle sideways (the side that gains distance), keep
the last heading that worked (no zigzag), and climb (pillar one block at a time) when a wall
stands straight across the way out. While watching, the subtitles are read every few ticks:
a hiss sends the player straight away for the fuse time; a threat out of sight is not taken
as gone (trees and slopes hide one walking up), so the player keeps adding distance from
where it was last seen. A creeper heard exploding ends the skill (PARTIAL/FAILED
``reflex.still_threatened``: it is gone, but it was not evaded).

Evidence: the detection's distance estimate when it is in view, the F3 position change
otherwise. A creeper that is never seen again counts only together with F3 evidence that the
player moved at least the evade distance away from its last estimated position (or, when
terrain stops the flight, ``evade_min_blocks`` with nothing in view in any direction).

Gate tag ``shelter``: with ``seal`` the skill closes a roofed box, which breaks line of sight
to the dragon. It never pillars in the End (the climb-out is skipped there), so it needs no
``climb_pillar`` tag.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.observation import ObsChannel, SubtitleDirection
from rsg.core.evidence import EvidenceKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3, seconds_to_ticks, wrap_degrees, yaw_to
from rsg.motor.context import F3
from rsg.motor.result import MotorResult
from rsg.motor.geometry import bearing_of, estimate_position, nearest
from rsg.motor.reflexes.skills import CREEPER, CREEPER_HISS, away_from_subtitle, look_back, retreat
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .builder import Builder
from .common import is_threat, unsneaked_ok
from .shelter import build_box_shelter

NAME = "survival.evade_threat"
EXPLOSION = "subtitles.entity.generic.explode"


class EvadeParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    watch_s: float = Field(0.0, ge=0.0, le=120.0)
    seal: bool = False
    distance: float | None = Field(None, ge=8.0, le=48.0)


def _threats(s: Snapshot, cls: str | None) -> list:
    return [d for d in (s.detections or ()) if (d.cls.startswith(cls) if cls else is_threat(d))]


async def _look_for_threat(run: SurvivalRun, s: Snapshot) -> Snapshot:
    """Nothing in view and no hiss: turn round (right, back, left) at eye level once to find the threat."""
    if _threats(s, None) or s.subtitle(CREEPER_HISS) is not None or s.facing is None:
        return s
    yaw0 = s.facing.yaw
    for off in (90.0, 180.0, -90.0):
        await run.m.aim.look_to(Facing(wrap_degrees(yaw0 + off), 0.0), 5.0, stepping=False)
        s = await run.snap(F3)
        if _threats(s, None):
            return s
    return s


@dataclass
class _FleeMemory:
    """What the flee legs learned so far: headings the ground blocked (where) and the last
    heading that worked (kept while it still leads away, so legs do not zigzag)."""

    blocked: list[tuple[Vec3, float]] = field(default_factory=list)
    last_yaw: float | None = None

    def is_blocked(self, pos: Vec3, yaw: float) -> bool:
        return any(pos.horizontal_distance(p) <= 2.5 and abs(wrap_degrees(yaw - y)) < 30.0 for p, y in self.blocked)


def _fatal(run: SurvivalRun, r: MotorResult) -> None:
    """Death, damage or a fall during a flee walk ends the evasion."""
    if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))


def _ahead(pos: Vec3, yaw: float, blocks: float) -> Vec3:
    """The point ``blocks`` ahead of ``pos`` on heading ``yaw`` (Minecraft yaw: 0 = +z, 90 = -x)."""
    y = math.radians(yaw)
    return Vec3(pos.x - math.sin(y) * blocks, pos.y, pos.z + math.cos(y) * blocks)


async def _flee_leg(run: SurvivalRun, point: Vec3, memory: _FleeMemory | None = None) -> tuple[Snapshot, float]:
    """One leg of a few blocks away from ``point``. The last heading that worked is tried first
    while it still leads away; when the ground blocks a heading it is remembered (for this
    spot) and the heading swings to the sides. Returns (snapshot, distance from ``point``)."""
    mem = memory if memory is not None else _FleeMemory()
    s = await run.snap(F3)
    pos = s.position
    if pos is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    away = yaw_to(point, pos) if pos.horizontal_distance(point) > 1e-3 else (s.facing.yaw if s.facing else 0.0)
    leg = run.cfg.evade_leg_blocks
    queue = [wrap_degrees(away + off) for off in (0.0, 35.0, -35.0, 70.0, -70.0, 105.0, -105.0)]
    if mem.last_yaw is not None and abs(wrap_degrees(mem.last_yaw - away)) <= 110.0:
        queue.insert(0, mem.last_yaw)
    tried: list[float] = []
    start = pos
    good: float | None = None  # the last heading walked without being stopped, that gained
    while queue and len(tried) < 6:
        yaw = queue.pop(0)
        if mem.is_blocked(pos, yaw) or any(abs(wrap_degrees(yaw - t)) < 20.0 for t in tried):
            continue
        tried.append(yaw)
        goal = _ahead(pos, yaw, leg)
        probe = min(run.cfg.evade_probe_ticks, run.cfg.evade_leg_ticks)
        r = await run.m.move.walk_to(goal, 0.8, max_ticks=probe)
        _fatal(run, r)
        s = await run.snap(F3)
        if not r.ok and s.position is not None and s.position.horizontal_distance(pos) >= 0.5 and run.cfg.evade_leg_ticks > probe:
            r = await run.m.move.walk_to(goal, 0.8, max_ticks=run.cfg.evade_leg_ticks - probe)
            _fatal(run, r)
            s = await run.snap(F3)
        if s.position is None:
            raise SkillFailure("motor.f3_unreadable", "position unknown while fleeing")
        moved = s.position.horizontal_distance(pos)
        gain = s.position.horizontal_distance(point) - pos.horizontal_distance(point)
        stopped = not r.ok and s.position.horizontal_distance(goal) > 0.5 * leg
        if not stopped and gain > 0.0:
            good = yaw
        total = s.position.horizontal_distance(point) - start.horizontal_distance(point)
        if total >= 0.5 * leg or (moved >= 0.6 * leg and gain >= 0.1 * leg):
            break
        if stopped:
            # the ground stops this heading: remember it here, then follow the obstacle sideways
            mem.blocked.append((pos, yaw))
            if s.position.horizontal_distance(goal) > 0.75 * leg and abs(wrap_degrees(yaw - away)) <= 40.0:
                # a wall straight across the way out (no step to jump): going sideways or back
                # brings the threat nearer, so climb it now while there is time
                climbed = await _climb_out(run, point, mem, away)
                if climbed is not None:
                    s, good = climbed[1], climbed[2]
                    break
            here = s.position
            queue[0:0] = sorted((wrap_degrees(yaw + 90.0), wrap_degrees(yaw - 90.0)), key=lambda a: -_ahead(here, a, leg).horizontal_distance(point))
            if sum(1 for p_, _ in mem.blocked if pos.horizontal_distance(p_) <= 2.5) >= 2:
                break  # boxed in here: climbing beats walking back toward the threat
        pos = s.position
    if s.position is not None and s.position.horizontal_distance(point) - start.horizontal_distance(point) < 0.25 * leg and mem.blocked:
        climbed = await _climb_out(run, point, mem, away)
        if climbed is not None:
            s, good = climbed[1], climbed[2]
    mem.last_yaw = good
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown while fleeing")
    if s.position.horizontal_distance(start) < 0.5 and not tried:
        # every heading was remembered as blocked here: forget this spot
        mem.blocked = [(p, y) for p, y in mem.blocked if start.horizontal_distance(p) > 2.5]
    return s, s.position.horizontal_distance(point)


async def _climb_out(run: SurvivalRun, point: Vec3, mem: _FleeMemory, away: float) -> tuple[float, Snapshot, float] | None:
    """Cornered by walls too high to jump (a pit, a shore step): pillar up one block at a time
    (at most two) and walk on along the blocked heading that leads most directly away.
    Returns (gain, snapshot, heading) when that gained distance, else ``None``."""
    s = await run.snap(F3)
    pos = s.position
    if pos is None or s.dimension is None or s.dimension is Dimension.END:
        return None  # no pillaring in the End (gate.dragon.never_on_pillar_while_flying)
    here = [y for p, y in mem.blocked if pos.horizontal_distance(p) <= 4.0]
    if not here:
        return None
    yaw = min(here, key=lambda y: abs(wrap_degrees(y - away)))
    try:
        item = await Builder(run).material()
    except SkillFailure:
        return None
    start = pos.horizontal_distance(point)
    for _ in range(2):
        r = run.keep(await run.m.move.pillar_up(1, item))
        if not r.ok and not r.partial:
            return None
        s = await run.snap(F3)
        if s.position is None:
            return None
        r = await run.m.move.walk_to(_ahead(s.position, yaw, run.cfg.evade_leg_blocks), 0.8, max_ticks=run.cfg.evade_leg_ticks)
        _fatal(run, r)
        s = await run.snap(F3)
        if s.position is None:
            return None
        gain = s.position.horizontal_distance(point) - start
        if gain >= 0.25 * run.cfg.evade_leg_blocks:
            run.note(f"climbed out of a corner toward heading {yaw:.0f}")
            mem.blocked = [(p, y) for p, y in mem.blocked if s.position.horizontal_distance(p) > 2.5]
            return gain, s, yaw
    return None


def _exploded(s: Snapshot) -> bool:
    """An explosion subtitle is showing (a creeper that blew up is gone)."""
    return s.subtitle(EXPLOSION) is not None


def _gone_after_explosion(run: SurvivalRun, s: Snapshot, cls: str | None) -> SkillFailure:
    """The creeper exploded: it is no longer a threat, but the evasion did not keep clear of it."""
    run.add_evidence([s.evidence(ObsChannel.SUBTITLES, EvidenceKind.READING, "explosion subtitle"), s.hud_evidence(f"health {s.health}")])
    return SkillFailure("reflex.still_threatened", f"the {cls or 'threat'} exploded before the evasion got clear", partial=True, data={"threat_gone": True})


async def _alert_wait(run: SurvivalRun, ticks: int) -> tuple[Snapshot, int, bool]:
    """Wait ``ticks`` in short steps, reading the subtitles each step. Returns (last snapshot,
    ticks waited, alarmed): alarmed when a creeper hiss or an explosion was heard."""
    waited = 0
    s = await run.snap(F3)
    while waited < ticks:
        n = min(run.cfg.evade_alert_ticks, ticks - waited)
        await run.mc.wait(n)
        waited += n
        s = await run.snap(F3)
        if s.subtitle(CREEPER_HISS) is not None or _exploded(s):
            return s, waited, True
    return s, waited, False


def _away_from_hiss(s: Snapshot) -> float | None:
    """Heading away from a hissing creeper: from the creeper when it is in view, else from the
    subtitle arrow (no arrow and nothing in view ahead: it is behind, so keep facing)."""
    pos = s.position
    c = nearest(s.detections_of(CREEPER))
    if c is not None and pos is not None:
        b = bearing_of(s, c)
        if b is not None:
            return wrap_degrees(b + 180.0)
    hiss = s.subtitle(CREEPER_HISS)
    if hiss is None or s.facing is None:
        return None
    if hiss.direction is SubtitleDirection.BOTH and s.detections is not None:
        return s.facing.yaw  # nothing in view ahead: the sound is behind
    return away_from_subtitle(s, hiss.direction)


async def _hiss_escape(run: SurvivalRun, s: Snapshot) -> Vec3:
    """A creeper hissed within its fuse range: walk straight away for the fuse time, then
    return the estimated threat point (where the player stood, the creeper being within reach)."""
    if _exploded(s) and s.subtitle(CREEPER_HISS) is None:
        raise _gone_after_explosion(run, s, CREEPER)
    pos = s.position
    away = _away_from_hiss(s)
    if pos is None or away is None:
        raise SkillFailure("motor.f3_unreadable", "position or facing unknown at the creeper hiss")
    fuse = run.mc.facts.creeper_fuse()
    ticks = seconds_to_ticks(float(fuse["fuse_s"]))
    # walk (not the reflex retreat, whose first chunk after a turn is sneaked): the fuse leaves
    # no time to spare. Unsneaked only when a fresh hazard read shows no lava or deep drop
    # within the edge margin (gate.edge.sneak_near_edge); walk_to stops before lava or a drop
    goal = _ahead(pos, away, 2.0 * float(fuse["cancel_blocks"]))
    sneak = False if await unsneaked_ok(run, goal) else None
    r = await run.m.move.walk_to(goal, 0.8, sneak=sneak, max_ticks=ticks)
    _fatal(run, r)
    s2 = await run.snap(F3)
    moved = s2.position.horizontal_distance(pos) if s2.position is not None else 0.0
    if moved < 0.5 * float(fuse["cancel_blocks"]):
        s2, more = await retreat(run.mc, away, ticks)  # blocked straight away: let the reflex find a side
        moved += more
    run.add_evidence([s.evidence(ObsChannel.SUBTITLES, EvidenceKind.READING, "creeper hiss"), s2.f3_evidence(f"backed {moved:.1f} blocks away from the hiss")])
    if _exploded(s2):
        raise _gone_after_explosion(run, s2, CREEPER)
    return pos


async def _watch_for_threat(run: SurvivalRun, ticks: int) -> tuple[Snapshot, object]:
    """Turn round every ``evade_check_ticks`` until a threat is seen or heard (returned; a hiss
    returns no detection) or ``ticks`` pass."""
    waited = 0
    s = await run.snap(F3)
    while waited < ticks:
        s = await _look_for_threat(run, s)
        t = nearest(_threats(s, None))
        if t is not None and estimate_position(run.mc, s, t) is not None:
            return s, t
        s, n, alarmed = await _alert_wait(run, min(run.cfg.evade_check_ticks, ticks - waited))
        waited += n
        if alarmed:
            return s, None
    return s, None


async def _get_clear(run: SurvivalRun, point: Vec3, cls: str | None, gap: float) -> tuple[Vec3, Snapshot, bool]:
    """Flee from ``point`` until ``gap`` blocks (looking back every other leg to update it).
    Returns (threat point, snapshot, confirmed clear).

    Stalls (no new best distance for three legs, as when terrain corners the player) end with
    a look all round: nothing in view while F3 puts the player at least ``evade_min_blocks``
    from the last estimate counts as clear; anything else fails. A creeper heard exploding
    ends the evasion (it is gone, but it was not evaded)."""
    mem = _FleeMemory()
    s = await run.snap(F3)
    best = s.position.horizontal_distance(point) if s.position is not None else 0.0
    stalled = 0
    for i in range(run.cfg.evade_rounds * 4):
        s, dist = await _flee_leg(run, point, mem)
        if cls == CREEPER and _exploded(s) and not _threats(s, cls):
            raise _gone_after_explosion(run, s, cls)
        if dist > best + 1.0:
            best, stalled = dist, 0
        else:
            stalled += 1
        if dist < gap and i % 2 == 0 and stalled < 3:
            continue
        s = await look_back(run.mc, point, pitch=0.0)
        t = nearest(_threats(s, cls))
        if t is None:
            if cls == CREEPER and _exploded(s):
                raise _gone_after_explosion(run, s, cls)
            here = s.position.horizontal_distance(point) if s.position is not None else 0.0
            if s.position is not None and here >= gap - 0.5 and s.detections is not None:
                run.add_evidence([s.f3_evidence(f"moved {here:.1f} blocks from the {cls or 'threat'}"), s.detection_evidence(f"no {cls or 'threat'} in view toward its last position")])
                return point, s, True
            if stalled >= 3:
                s = await _look_for_threat(run, s)
                t = nearest(_threats(s, cls))
                if t is None:
                    here = s.position.horizontal_distance(point) if s.position is not None else 0.0
                    if s.detections is not None and s.position is not None and here >= run.cfg.evade_min_blocks:
                        run.add_evidence([s.f3_evidence(f"moved {here:.1f} blocks from the {cls or 'threat'}'s last position"), s.detection_evidence(f"no {cls or 'threat'} in view in any direction")])
                        return point, s, True
                    raise SkillFailure("reflex.still_threatened", f"cornered {here:.1f} blocks from the {cls or 'threat'}'s last position", partial=bool(run.evidence))
            else:
                continue
        if t.distance_est is not None and t.distance_est >= gap - 2.0:
            run.add_evidence([s.detection_evidence(f"{t.cls} at {t.distance_est:.1f} blocks", after=t.distance_est)])
            return estimate_position(run.mc, s, t) or point, s, True
        new = estimate_position(run.mc, s, t)
        if new is not None and new.horizontal_distance(point) > 1.0:
            point, mem.last_yaw = new, None
            best = s.position.horizontal_distance(point) if s.position is not None else best
            stalled = 0
    return point, s, False


async def _evade(run: SurvivalRun, p: EvadeParams) -> Outcome:
    cfg = run.cfg
    gap = p.distance if p.distance is not None else cfg.evade_distance_blocks
    s = await run.snap(F3)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    s = await _look_for_threat(run, s)
    creepers = s.detections_of(CREEPER)
    cls = CREEPER if creepers else None
    t = nearest(creepers or _threats(s, None))
    point = estimate_position(run.mc, s, t) if t is not None else None
    if point is None and s.subtitle(CREEPER_HISS) is None and p.watch_s > 0:
        # nothing seen yet (behind terrain?): keep watching for the watch time
        s, t = await _watch_for_threat(run, seconds_to_ticks(p.watch_s))
        if t is None and s.subtitle(CREEPER_HISS) is None:
            if _exploded(s):
                raise _gone_after_explosion(run, s, CREEPER)
            if s.detections is None:
                raise SkillFailure("survival.perception_unknown", "detections unknown while watching")
            run.add_evidence([s.detection_evidence("no threat in view in any direction during the watch")])
            return run.succeeded(f"no threat appeared during {p.watch_s:g} s of watching")
        creepers = s.detections_of(CREEPER)
        cls = CREEPER if creepers else None
        point = estimate_position(run.mc, s, t) if t is not None else None
    if point is None:
        hiss = s.subtitle(CREEPER_HISS)
        if hiss is None:
            raise SkillFailure("survival.no_threat", "no threat visible and no creeper hiss")
        away = away_from_subtitle(s, hiss.direction)
        if away is None:
            raise SkillFailure("motor.f3_unreadable", "facing unknown")
        fuse_s = float(run.mc.facts.creeper_fuse()["fuse_s"])
        s, moved = await retreat(run.mc, away, seconds_to_ticks(cfg.evade_unseen_fuse_multiple * fuse_s))
        run.add_evidence([s.f3_evidence(f"backed {moved:.1f} blocks away from an unseen creeper")])
        cls = CREEPER
        s = await run.snap(F3)
        t = nearest(_threats(s, cls))
        point = estimate_position(run.mc, s, t) if t is not None else None
        if point is None:
            # moved (F3 says so) but the creeper was never seen: the distance is not verified
            return run.unverified("moved away from an unseen creeper (direction from its subtitle)")
    point, s, clear = await _get_clear(run, point, cls, gap)
    if not clear:
        raise SkillFailure("reflex.still_threatened", f"could not get {gap:g} blocks clear", partial=bool(run.evidence))
    watch = seconds_to_ticks(p.watch_s)
    waited = 0
    watch_mem = _FleeMemory()
    while waited < watch:
        s, n, alarmed = await _alert_wait(run, min(cfg.evade_check_ticks, watch - waited))
        waited += n
        if alarmed:
            point = await _hiss_escape(run, s)
            point, s, clear = await _get_clear(run, point, CREEPER, gap)
            if not clear:
                raise SkillFailure("reflex.still_threatened", "the creeper came back and could not be left behind", partial=True)
            continue
        s = await look_back(run.mc, point, pitch=0.0)
        if not _threats(s, cls):
            s = await _look_for_threat(run, s)  # it may come back from another side
        t = nearest(_threats(s, cls))
        if t is not None and t.distance_est is not None and t.distance_est < cfg.evade_min_blocks:
            point = estimate_position(run.mc, s, t) or point
            point, s, clear = await _get_clear(run, point, cls, gap)
            if not clear:
                raise SkillFailure("reflex.still_threatened", "the threat closed in again", partial=True)
        elif t is None and s.position is not None and s.position.horizontal_distance(point) < gap + 2.0 * cfg.evade_leg_blocks:
            # out of sight is not out of reach (terrain or trees may hide it walking up):
            # keep adding distance from where it was last seen while watching
            s, _ = await _flee_leg(run, point, watch_mem)
    if p.seal:
        await build_box_shelter(run)
    run.data.update({"threat_point": (point.x, point.y, point.z), "watched_ticks": waited})
    return run.succeeded(f"clear of the {cls or 'threat'} by {gap:g} blocks" + (" and sealed in" if p.seal else ""))


EVADE_THREAT = SurvivalSkill(
    make_spec(NAME, "Walk clear of a melee threat (a creeper) past its follow range, confirm, optionally watch or seal in", EvadeParams, 600, 6000, tags=("shelter",), risk=RiskClass.LOW),
    _evade,
)
