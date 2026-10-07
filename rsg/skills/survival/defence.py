"""The shield wall: face the nearest threat with the shield raised and hold until it is over.

When a mob is too close to build anything (a plug cell or a shelter wall would land on it) and
must not be fought (an angry piglin or zombified piglin, a hoglin, anything beside lava or an
edge, a creeper about to blow), the shield is the answer: a raised shield blocks melee hits,
arrows and a creeper's blast from the front half-plane (fact ``shield.block_arc``; blocking
knocks the attacker back, not the player). :func:`shield_wall` keeps the shield up and turned to
the nearest threat (re-aimed when it drifts more than ``shield_wall_reaim_deg``), never swings,
and ends when

* ``quiet``: no threat of the classes within ``shield_wall_clear_blocks`` and none of their
  attack lines (an angry snort, a growl) heard for ``quiet_s``, read on OK readings only;
* ``exploded``: an explosion line after a creeper hissed (the blast was taken on the shield);
* ``far`` (``until_far``): the nearest threat backed off past building distance (blocked blows knock
  the attacker back), so the caller can seal in now: the shield only buys the time to build;
* the time limit (still threatened: the caller decides what is next).

:func:`bolt` runs from a threat along the safest heading: sprinting only where no edge is near (an
edge or lava within the sneak margin: ``gates.near_edge`` removes sprinting, so it sneak-walks), and it
stops at once when the hazard reading becomes unknown or shows lava, a void or a deep drop ahead.

It reports the hits that got through (health lost while walling: the threat flanked it).
"""

from __future__ import annotations

from dataclasses import dataclass

from rsg.core.body import KeyState, LookMode
from rsg.core.observation import Detection, ObsChannel, ReadingStatus
from rsg.core.units import Facing, seconds_to_ticks, wrap_degrees
from rsg.motor.primitives.move import assess_hazards
from rsg.motor.context import F3, HUD
from rsg.motor.reflexes.skills import bearing_of, nearest
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun
from .checksix import ThreatCue, check_six
from .combat import ShieldStance
from .common import is_threat
from .hearing import EXPLOSION, blocked_line, detections_of, heard, heard_any, normalise_key

DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
HAZARDS = ObsChannel.HAZARDS
CHUNK = 2
BOLT_CHUNK = 3
FLIP_STEPS = (180.0, 90.0, 180.0, 90.0)  # from the first side: behind, then a flank, its opposite, back to the first


@dataclass
class WallResult:
    resolved: bool
    exploded: bool
    seen: bool
    hits: int
    lost: float
    waited: int
    bearing: float | None
    snap: Snapshot
    settled: bool = False  # detections unknown and no hit for ``settle_s``: time to build (the caller seals)
    far: bool = False  # ``until_far``: the threat backed off past that distance (the caller seals)


def _targets(s: Snapshot, classes: tuple[str, ...]) -> list[Detection]:
    if s.detections is None:
        return []
    if classes:
        return detections_of(s.detections, classes)
    return [d for d in s.detections if is_threat(d)]


def _pitch_to(s: Snapshot, d: Detection) -> float:
    f = s.facing
    if f is None or d.pitch_offset_deg is None:
        return 0.0
    return max(-85.0, min(85.0, f.pitch + d.pitch_offset_deg))


async def shield_wall(
    run: SurvivalRun,
    stance: ShieldStance,
    classes: tuple[str, ...],
    *,
    max_s: float,
    quiet_s: float,
    bearing: float | None = None,
    attack_only: bool = False,
    until_exploded: bool = False,
    until_seen: bool = False,
    settle_s: float | None = None,
    until_far: float | None = None,
) -> WallResult:
    """Hold the shield toward the nearest threat (see the module docstring).

    ``attack_only``: only the classes' attack lines (angry, shoots) break the quiet, not their
    ambient ones (a calmed piglin keeps snorting). ``until_exploded``: a creeper: stop at the blast.
    ``until_seen``: stop as soon as a threat of the classes is in view (its bearing is in the result).
    ``settle_s``: with the detection channel unknown (quiet can never be read), stop once no hit has come
    through for this long (``settled``): nothing is attacking now, so the caller can build.
    ``until_far``: with the detection channel known, stop (``far``) once the nearest threat of the
    classes is farther than this for two reads in a row and none hit meanwhile."""
    cfg = run.cfg
    lang = run.ctx.extras.get("lang")
    limit = seconds_to_ticks(max_s)
    need = seconds_to_ticks(quiet_s)
    clear = cfg.shield_wall_clear_blocks
    waited = quiet = hits = 0
    lost = 0.0
    s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
    last_h = s.health
    hit_now = False
    b = bearing
    exploded = False
    unseen = 0
    seen = False
    flips = 0  # hits through a ready shield with nothing in view: the blow came from another side
    since_hit = 0
    block_age: float | None = None
    settled = False
    far = False
    far_reads = 0
    settle = None if settle_s is None else seconds_to_ticks(settle_s)
    while waited < limit:
        t = nearest(_targets(s, classes))
        if t is not None:
            unseen = 0
            tb = bearing_of(s, t)
            if tb is not None:
                b = tb
                if until_seen:
                    seen = True
                    break
        else:
            unseen += 1
        if t is None and s.detections is not None and (unseen >= cfg.shield_wall_reacquire_reads or hit_now):
            # out of view (it jumped over, or walked round): look round for it, shield down meanwhile.
            # Never with the detection channel unknown: looking cannot find it, and turning drops the guard
            await stance.lower()
            loc = await check_six(run, [ThreatCue(mob_class=c) for c in classes[:4]] or [ThreatCue()], mode="pause" if run.mc.pause_tier else "realtime", max_steps=4)
            unseen = 0
            if loc.bearing_deg is not None:
                b = loc.bearing_deg
            s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
            t = nearest(_targets(s, classes))
        if b is not None and s.facing is not None:
            pitch = _pitch_to(s, t) if t is not None else 0.0
            if not stance.up or abs(wrap_degrees(b - s.facing.yaw)) > cfg.shield_wall_reaim_deg:
                await stance.raise_(Facing(b, pitch))
        elif not stance.up:
            await stance.raise_(None)
        await run.mc.wait(CHUNK)
        waited += CHUNK
        s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
        if s.dead:
            raise SkillFailure("core.death", "died behind the shield")
        was_ready = stance.ready_at(s.tick if s.tick is not None and s.tick <= run.now_tick() else None)  # at the frame's capture
        hit_now = False
        if s.health is not None and last_h is not None and s.health < last_h - 0.01:
            hits += 1
            lost += last_h - s.health
            quiet = 0
            hit_now = True
            if was_ready and s.detections is None and not until_exploded:
                # blind (detections unknown): a hit through the raised shield came from outside its front
                # half-plane, so turn the shield to the next side (behind first, then each flank); a
                # "Shield blocks" line later confirms the side held
                base = b if b is not None else (s.facing.yaw if s.facing is not None else None)
                if base is not None:
                    b = wrap_degrees(base + FLIP_STEPS[flips % len(FLIP_STEPS)])
                    flips += 1
                    run.note(f"hit through the shield with nothing in view: shield turned to {b:.0f}")
        bl = blocked_line(s.subtitles, lang)
        blocked_now = bl is not None and (block_age is None or bl.age_s is None or bl.age_s < block_age - 1e-6)
        block_age = None if bl is None else (bl.age_s if bl.age_s is not None else 0.0)
        # a blow the shield took is an attack too: only no blow at all lets the caller build
        since_hit = 0 if (hit_now or blocked_now) else since_hit + CHUNK
        if settle is not None and s.detections is None and since_hit >= settle:
            settled = True
            break
        if s.health is not None:
            last_h = s.health
        if until_far is not None and s.detections is not None and not hit_now:
            tn = nearest(_targets(s, classes))
            if tn is not None and tn.distance_est is not None and tn.distance_est > until_far:
                far_reads += 1
            else:
                far_reads = 0  # out of view is not far
            if far_reads >= 2:
                far = True
                break
        if until_exploded and any(normalise_key(x.key) == EXPLOSION for x in s.subtitles or () if x.age_s is None or x.age_s <= 1.0):
            exploded = True
            break
        near = [d for d in _targets(s, classes) if d.distance_est is None or d.distance_est <= clear]
        kinds = ("attack",) if attack_only else ("presence", "attack")
        loud = bool(classes) and bool(heard_any(s.subtitles, classes, kinds=kinds, max_age_s=0.75, lang=lang))
        ok = s.reading(SUBTITLES).status is ReadingStatus.OK and s.detections is not None
        if near or loud or not ok:
            quiet = 0
        else:
            quiet += CHUNK
            if quiet >= need:
                break
    if not seen:
        await stance.lower()
    resolved = exploded or quiet >= need
    if resolved:
        run.add_evidence([s.hud_evidence(f"behind the shield: {hits} hits through in {waited} ticks", after=s.health), s.detection_evidence(f"no {', '.join(classes) or 'threat'} within {clear:g} blocks")])
    return WallResult(resolved, exploded, seen, hits, lost, waited, b, s, settled, far)


async def bolt(run: SurvivalRun, away_yaw: float, ticks: int) -> tuple[Snapshot, float]:
    """Sprint straight away along the safest heading near ``away_yaw`` (no lava, void or deep drop
    within reach ahead, re-checked every chunk) for up to ``ticks``. For a creeper whose fuse is
    already burning: the motor retreat's first chunk is sneaked, which costs the blast distance.
    Near an edge or lava (``near_edge``) it sneak-walks instead of sprinting; a hazard reading that
    turns unknown stops it (the shield is the caller's next answer). Returns (last snapshot, blocks moved)."""
    s = await run.snap(F3, HAZARDS)
    start = s.position
    if start is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    left = ticks
    heading: float | None = None
    edge = False
    while left > 0:
        pos = s.position
        if pos is None:
            break
        hz_now = assess_hazards(run.mc, s, pos, heading, reach=1.5) if heading is not None else None
        if hz_now is not None and not hz_now.hazards_known:
            run.note("bolt: hazard reading unknown: stopped")
            break
        if hz_now is not None:
            edge = bool(hz_now.near_edge)
        if heading is None or _blocked(hz_now):
            heading = None
            for off in (0.0, 45.0, -45.0, 90.0, -90.0):
                yaw = wrap_degrees(away_yaw + off)
                f = s.facing
                if f is not None and abs(wrap_degrees(yaw - f.yaw)) <= 10.0 and s.hazards_known:
                    hz0 = assess_hazards(run.mc, s, pos, yaw, reach=1.5)
                    if not _blocked(hz0):
                        heading = yaw  # already facing it with a known hazard read: no turn
                        break
                if f is not None:
                    await run.mc.ensure_running()
                    await run.mc.body.look(wrap_degrees(yaw - f.yaw), 30.0 - f.pitch, LookMode.REL)
                    s = await run.snap(F3, HAZARDS)
                    if s.position is not None:
                        pos = s.position
                hz = assess_hazards(run.mc, s, pos, yaw, reach=1.5)
                if not _blocked(hz) and hz.hazards_known:
                    heading = yaw
                    edge = bool(hz.near_edge)
                    break
            if heading is None:
                break  # every way out is a hazard: stand (the shield is the caller's next answer)
        n = min(BOLT_CHUNK, left)
        # gates.near_edge removes sprinting: beside an edge or lava, sneak-walk
        await run.mc.move(KeyState(forward=True, sprint=not edge, sneak=edge), n)
        left -= n
        s = await run.snap(F3, HAZARDS)
        if s.dead:
            raise SkillFailure("core.death", "died while running from the blast")
    await run.mc.release()
    moved = 0.0 if s.position is None else s.position.horizontal_distance(start)
    run.add_evidence([s.f3_evidence(f"ran {moved:.1f} blocks from the threat")])
    return s, moved


def _blocked(hz: object) -> bool:
    """Lava, a void or a deep drop ahead, or the hazard reading unknown (never run blind)."""
    if hz is None or getattr(hz, "hazards_known", True) is False:
        return True
    return bool(getattr(hz, "lava_ahead", None)) or getattr(hz, "void_ahead", None) is not None or getattr(hz, "drop_ahead", None) is not None


def heard_class(run: SurvivalRun, s: Snapshot, cls: str, kinds: tuple[str, ...], max_age_s: float) -> bool:
    return bool(heard(s.subtitles, cls, kinds=kinds, max_age_s=max_age_s, lang=run.ctx.extras.get("lang")))


__all__ = ["WallResult", "bolt", "heard_class", "shield_wall"]
