"""``survival.fight_threat`` and ``survival.pillar_fight``: the fights the threat table hands on.

``survival.fight_threat`` (tags ``melee``, ``combat``): one fightable mob (a zombie, husk,
drowned, spider; a silverfish only with an axe that kills it in one blow; a skeleton after a
shielded approach), on Easy, with a shield in the offhand. The best axe only
(``gate.weapon.no_sword``); the shield is up while the mob is still closing in (farther than the
entity reach plus ``fight_shield_beyond_blocks``); closer, the axe's cooldown charges and a
full-cooldown swing lands when it is in reach (:func:`~.combat.strike`, which refuses a swing near a
piglin, zombified piglin, enderman or golem and checks that the first entity on the crosshair line is
the target). Never: piglins, zombified piglins, wither skeletons, creepers, endermen, hoglins,
witches, ghasts, blazes, golems, slimes and magma cubes (they split; a large cube has 12 armour)
(``survival.target_refused``). Health below the retreat threshold (``RiskPolicy.retreat_health_hp``;
``min_health`` for the threat table's close-contact exception, never below
``close_fight_min_health``) aborts (``survival.fight_aborted``) and asks the supervisor for
``survival.threat_response`` with ``force_seal`` through the ``survival.threat_assessed`` event;
so do lava or an edge within the margins (the gates remove ``melee`` there too). A creeper hissing
or within its blast aborts at once and hands the creeper to the threat response. The kill is never
assumed: the class's death subtitle, or the target gone after as many landed hits (hurt subtitles)
as its health needs.

Counter-timing: each blow taken or blocked is stamped with the CAPTURE tick of the frame that showed
it (pixel perception lags a few ticks behind the game), and the class's attack rhythm decides when the
next swing goes (``fight_blow_rhythm_ticks``, ``fight_blow_rhythm_by_class``: 0 swings at full
cooldown).

``survival.pillar_fight`` (tags ``melee``, ``combat``, ``climb_pillar``, ``stand_on_pillar``):
several melee mobs in the Overworld: pillar up the melee-safe height (fact
``pillar.melee_safe_height_blocks``, conflicting: conservative 3; never in the End), then swing
down at whatever stands within reach below (``swing``) or just wait it out (a hoglin), watching
for ``pillar_watch_s`` until nothing of the classes is near. :func:`pillar_refuge` is the shared
body (the threat response uses it for hoglins without swinging).
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.evidence import EvidenceKind
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.ruleset import Difficulty
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3, seconds_to_ticks, wrap_degrees
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import bearing_of, nearest
from rsg.motor.reflexes.skills import CREEPER, CREEPER_HISS
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .builder import Builder
from .checksix import ThreatCue, check_six
from .combat import FightState, ShieldStance, cooldown_ready, has_shield, hurt_seen, kill_seen, release_keys, select_axe, strike
from .events import ThreatAssessed
from .hearing import MOB_SOUNDS, blocked_line, class_of_detection, detections_of, heard
from rsg.motor.primitives.blocks import lava_near

from .terrain import edge_near
from .threat_table import CONTACT_CLASSES, FIGHTABLE_MELEE, ONE_BLOW_CLASSES, PILLAR_MELEE, REFUSED_TARGETS

ZOMBIE_LIKE: frozenset[str] = frozenset({"zombie", "husk", "zombie_villager", "drowned"})
LAUNCHERS: frozenset[str] = frozenset({"hoglin", "zoglin"})

FIGHT_NAME = "survival.fight_threat"
PILLAR_NAME = "survival.pillar_fight"
THREAT_SKILL = "survival.threat_response"
DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
HAZARDS = ObsChannel.HAZARDS
LOST_FRAMES = 3


class FightParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_cls: str | None = None
    """The mob class to fight (``hearing.MOB_SOUNDS`` key); None: the nearest fightable one in view."""
    bearing: float | None = None
    distance: float | None = Field(None, ge=0.0)
    approach: Literal["hold", "shielded"] = "hold"
    max_s: float | None = Field(None, ge=1.0, le=300.0)
    min_health: float | None = Field(None, ge=1.0, le=20.0)
    ground_ok: bool = False
    """The threat table's hoglin last resort (T8's one exception): a hoglin or zoglin on top of the player on
    flat ground, lava and edges outside the wider hoglin margin (re-checked here). Never set otherwise."""
    """The threat table's close-contact exception (one mob already on top of the player): fight down to
    this health (never below ``close_fight_min_health``). None: the risk policy's retreat threshold."""


class PillarParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    height: int | None = Field(None, ge=2, le=6)
    swing: bool = True
    max_s: float | None = Field(None, ge=1.0, le=300.0)
    classes: tuple[str, ...] = ()


def _ask_seal(run: SurvivalRun, cls: str | None, why: str) -> None:
    """Hand the threat back to the threat response, forced to seal (the supervisor offers it next)."""
    run.publish(
        ThreatAssessed(
            skill=run.name,
            row="abort",
            act="seal",
            mob_class=cls,
            follow_up_skill=THREAT_SKILL,
            follow_up_params={"forbid_fight": True, "force_seal": True},
            detail=why,
        )
    )


def _creeper_cue(run: SurvivalRun, s: Snapshot) -> dict | None:
    """A creeper hissing (any age under 1.5 s) or within its blast radius: the cue for the threat response."""
    lang = run.ctx.extras.get("lang")
    sub = s.subtitle(CREEPER_HISS)
    if sub is None:
        subs = heard(s.subtitles, "creeper", kinds=("attack",), max_age_s=1.5, lang=lang)
        sub = subs[0] if subs else None
    c = nearest(s.detections_of(CREEPER))
    close = c is not None and c.distance_est is not None and c.distance_est <= run.cfg.creeper_shield_blocks
    if sub is None and not close:
        return None
    f = s.facing
    cue = {"mob_class": "creeper", "severity": "attack", "threat_kind": "explosive", "health": s.health, "tick": s.tick}
    if sub is not None:
        cue["arrow"] = sub.direction.value
    if f is not None:
        cue.update({"yaw": f.yaw, "pitch": f.pitch})
    return {k: v for k, v in cue.items() if v is not None}


def _ask_threat(run: SurvivalRun, cue: dict, why: str) -> None:
    """Hand a new threat (a creeper) to the threat response, with its cue (the supervisor offers it next)."""
    run.publish(
        ThreatAssessed(
            skill=run.name,
            row="abort",
            act="creeper",
            mob_class="creeper",
            follow_up_skill=THREAT_SKILL,
            follow_up_params={"cues": [cue], "mode": "pause" if run.mc.pause_tier else "realtime"},
            detail=why,
        )
    )


def _resolved(run: SurvivalRun, cls: str, why: str) -> None:
    run.publish(ThreatAssessed(skill=run.name, row="fight", act="fight", mob_class=cls, status="localised", resolved=True, quiet_classes=(cls,), detail=why))


def _pitch_to(s: Snapshot, d) -> float:  # noqa: ANN001 - a Detection
    f = s.facing
    if f is None or d.pitch_offset_deg is None:
        return 0.0
    return max(-85.0, min(85.0, f.pitch + d.pitch_offset_deg))


async def _hazards_clear(run: SurvivalRun, extra: float = 0.0) -> bool:
    """Lava and edges are known and outside the margins (+ ``extra``) on a fresh read (else no fight:
    knockback ignores sneaking). One capture, no probing: the fight starts at once."""
    s = await run.snap(F3, HAZARDS)
    pos = s.position
    if pos is None or not s.hazards_known:
        return False
    if lava_near(run.mc, s, pos, margin=run.risk.lava_avoid_margin_blocks + 1.0 + extra):
        return False
    return edge_near(run, s, pos, extra=extra) is False


def _fight_classes(cls: str) -> tuple[str, ...]:
    """The classes fought together with ``cls`` (a zombie and a husk side by side are one fight)."""
    if cls in ZOMBIE_LIKE:
        return tuple(sorted(ZOMBIE_LIKE))
    return (cls,)


async def _regroup(run: SurvivalRun, s: Snapshot, targets: list, *, blind: bool = False) -> bool:  # noqa: ANN001
    """Two mobs on opposite sides (seen, or ``blind``: hit from behind while the shield faced the
    target): a few steps across their line, so both end up on one side, in front of the shield.
    True when the player moved."""
    pos = s.position
    if pos is None:
        return False
    bs = [b for d in targets[:2] if (b := bearing_of(s, d)) is not None]
    if not blind and (len(bs) < 2 or abs(wrap_degrees(bs[0] - bs[1])) < run.cfg.fight_regroup_spread_deg):
        return False
    if not bs:
        return False
    base = wrap_degrees(bs[0] + 90.0)
    for yaw in (base, wrap_degrees(base + 180.0)):
        y = math.radians(yaw)
        k = run.cfg.fight_regroup_blocks
        goal = Vec3(pos.x - math.sin(y) * k, pos.y, pos.z + math.cos(y) * k)
        r = await run.m.move.walk_to(goal, 0.6, max_ticks=int(k * 8))
        run.keep(r)
        if r.reason in ("core.death", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=True)
        s2 = await run.snap(F3)
        if s2.position is not None:
            # progress across the line (not along it: a tunnel has no room to step aside)
            across = -(s2.position.x - pos.x) * math.sin(y) + (s2.position.z - pos.z) * math.cos(y)
            if across >= 1.5:
                run.note(f"regrouped {across:.1f} blocks across the mobs' line")
                return True
    return False


async def _fight(run: SurvivalRun, p: FightParams) -> Outcome:
    risk = run.risk
    cfg = run.cfg
    s = await run.snap(F3, HUD, DETECTIONS)
    cls = p.target_cls
    if cls is None:
        if s.detections is None:
            raise SkillFailure("survival.perception_unknown", "detections unknown: no target to pick")
        t0 = nearest(detections_of(s.detections, FIGHTABLE_MELEE))
        cls = class_of_detection(t0.cls) if t0 is not None else None
        if cls is None:
            raise SkillFailure("survival.no_threat", "no fightable mob in view")
    launcher = cls in LAUNCHERS and p.ground_ok
    if (cls in REFUSED_TARGETS and not launcher) or cls in CONTACT_CLASSES or cls not in MOB_SOUNDS:
        raise SkillFailure("survival.target_refused", f"{cls} is never fought")
    if s.health is None or s.facing is None:
        raise SkillFailure("survival.perception_unknown", "health or facing unknown: no fight")
    if getattr(run.ctx.ruleset, "difficulty", None) is not Difficulty.EASY:
        _ask_seal(run, cls, "difficulty not Easy: the fight's damage budget does not hold")
        raise SkillFailure("survival.fight_aborted", "difficulty is not Easy")
    if not has_shield(s):
        _ask_seal(run, cls, "no shield in the offhand: no fight")
        raise SkillFailure("survival.fight_aborted", "no shield in the offhand (every fight is behind the shield)")
    floor = risk.retreat_health_hp if p.min_health is None else max(p.min_health, cfg.close_fight_min_health)
    if s.health < floor:
        _ask_seal(run, cls, "health too low before the fight")
        raise SkillFailure("survival.fight_aborted", f"health {s.health:g} below {floor:g}")
    if not await _hazards_clear(run, cfg.hoglin_hazard_extra_blocks if launcher else 0.0):
        _ask_seal(run, cls, "lava or an edge near (or unknown): no fight")
        raise SkillFailure("survival.fight_aborted", "lava or an edge within the margins (or the hazard channel unknown)")
    fs = FightState()
    if await select_axe(run, fs) is None:
        raise SkillFailure("survival.no_weapon", "no axe carried (never a sword)")
    if cls in ONE_BLOW_CLASSES:
        hp1 = run.facts.mob_health(cls)
        dmg = run.facts.axe_damage(fs.weapon)
        if hp1 is None or dmg < hp1:
            _ask_seal(run, cls, f"{fs.weapon} does {dmg:g}: not a one-blow kill")
            raise SkillFailure("survival.target_refused", f"a {cls} survives one blow of {fs.weapon} ({dmg:g} < {hp1}) and wakes the others")
    stance = ShieldStance(run, fs)
    reach = run.mc.facts.entity_reach
    classes = _fight_classes(cls)
    hp = run.facts.mob_health(cls)
    needed = None if hp is None else max(1, int(math.ceil(hp / max(1e-6, run.facts.axe_damage(fs.weapon)))))
    deadline = run.now_tick() + seconds_to_ticks(p.max_s if p.max_s is not None else cfg.fight_max_s)
    bearing = p.bearing
    lost = unknown = 0
    killed = 0
    regrouped = 0
    last_h = s.health
    last_d: float | None = p.distance
    lang = run.ctx.extras.get("lang")
    last_blow: int | None = None  # IGT tick of the last blow taken or blocked (the mob's attack rhythm)
    block_age: float | None = None  # age of the "Shield blocks" line last read (a younger one is a new blow)
    rhythm = int(cfg.fight_blow_rhythm_by_class.get(cls, cfg.fight_blow_rhythm_ticks))
    window = max(1, rhythm - run.mc.facts.shield_raise_ticks - cfg.fight_counter_margin_ticks)
    try:
        while run.now_tick() < deadline:
            s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
            if s.dead:
                raise SkillFailure("core.death", "died in the fight", partial=True)
            creeper = _creeper_cue(run, s)
            if creeper is not None:
                await stance.lower()
                _ask_threat(run, creeper, f"creeper during the {cls} fight")
                raise SkillFailure("survival.fight_aborted", f"a creeper hissing or within its blast during the {cls} fight", partial=bool(run.evidence))
            # a hit while the shield faced the target came from something else (behind); judged at the
            # frame's capture tick (a lagging frame shows a blow taken before the shield came up)
            flanked = (
                stance.ready_at(s.tick if s.tick is not None and s.tick <= run.now_tick() else None)
                and s.health is not None
                and last_h is not None
                and s.health < last_h - 0.01
                and bearing is not None
                and s.facing is not None
                and abs(wrap_degrees(bearing - s.facing.yaw)) <= 45.0
            )
            now = run.now_tick()
            seen_at = s.tick if s.tick is not None and s.tick <= now else now  # the blow happened by the capture
            if s.health is not None and last_h is not None and s.health < last_h - 0.01:
                last_blow = seen_at
            bl = blocked_line(s.subtitles, lang)
            if bl is not None and (block_age is None or bl.age_s is None or bl.age_s < block_age - 1e-6):
                last_blow = seen_at
            block_age = None if bl is None else (bl.age_s if bl.age_s is not None else 0.0)
            if s.health is not None:
                last_h = s.health
            targets = sorted(detections_of(s.detections, classes), key=lambda d: d.distance_est if d.distance_est is not None else 99.0) if s.detections is not None else []
            engaged = [d for d in targets if d.distance_est is None or d.distance_est <= cfg.threat_engaged_radius_blocks]
            if s.health is not None and s.health < floor:
                await stance.lower()
                _ask_seal(run, cls, f"health {s.health:g} in the fight with {len(engaged)} engaged")
                raise SkillFailure("survival.fight_aborted", f"health {s.health:g} with {len(engaged)} engaged", partial=bool(run.evidence))
            if any(kill_seen(run, s, c) for c in classes):
                killed = max(killed, 1)
            if s.detections is None:
                unknown += 1
                if unknown >= LOST_FRAMES:
                    _ask_seal(run, cls, "detections unknown in the fight")
                    raise SkillFailure("survival.perception_unknown", "detections unknown: no blind swings", partial=bool(run.evidence))
                await run.mc.wait(2)
                continue
            unknown = 0
            if not targets:
                if killed or (needed is not None and fs.landed >= needed):
                    ev = [s.detection_evidence(f"no {cls} in view after {fs.swings} swings ({fs.landed} landed)")]
                    if killed:
                        ev.append(s.evidence(SUBTITLES, EvidenceKind.READING, f"{cls} death subtitle"))
                    run.add_evidence(ev)
                    _resolved(run, cls, f"{cls} killed")
                    run.data.update({"swings": fs.swings, "landed": fs.landed, "killed": True})
                    return run.succeeded(f"{cls} killed in {fs.swings} swings")
                lost += 1
                if lost > LOST_FRAMES:
                    break
                await stance.lower()
                near = last_d is not None and last_d <= reach + 1.0
                sev = "damage" if near else None  # last seen in reach: look for it close (at the feet, then above)
                loc = await check_six(run, [ThreatCue(mob_class=c, yaw=s.facing.yaw if s.facing else None, severity=sev) for c in classes[:4]], mode="pause" if run.mc.pause_tier else "realtime", max_steps=4)
                run.add_evidence(loc.evidence)
                if loc.bearing_deg is not None:
                    bearing = loc.bearing_deg
                continue
            lost = 0
            if (len(engaged) >= 2 or flanked) and regrouped < cfg.fight_max_regroups:
                await stance.lower()
                if await _regroup(run, s, engaged, blind=flanked):
                    regrouped += 1
                    last_h = None
                    continue
            t = targets[0]
            b = bearing_of(s, t)
            if b is not None:
                bearing = b
            d = t.distance_est
            last_d = d
            face = Facing(bearing if bearing is not None else s.facing.yaw, _pitch_to(s, t))  # type: ignore[union-attr]
            if d is None or d > reach + 0.3:
                if p.approach == "shielded" and d is not None and d > reach + 1.0 and b is not None:
                    await stance.lower()
                    pos = s.position
                    if pos is not None:
                        y = math.radians(b)
                        step = min(2.0, d - reach)
                        goal = Vec3(pos.x - math.sin(y) * step, pos.y, pos.z + math.cos(y) * step)
                        r = await run.m.move.walk_to(goal, 0.5, max_ticks=20)
                        if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
                            raise SkillFailure.from_motor(r, partial=True)
                    await stance.raise_(face)
                    await run.mc.wait(4)
                    continue
                if fs.weapon is not None and s.held_item() != fs.weapon and not stance.up:
                    run.keep(await run.m.items.select(fs.weapon, any_variant=True))
                    fs.ready_tick = run.now_tick() + run.facts.axe_cooldown_ticks(fs.weapon)
                await stance.hold(2, face)  # shield up while it closes in (the axe's cooldown charges)
                continue
            since = None if last_blow is None else run.now_tick() - last_blow
            wait_counter = (
                rhythm > 0 and stance.ready() and since is not None and window < since <= rhythm + cfg.fight_counter_margin_ticks
            )
            if wait_counter and cooldown_ready(run, fs, s):
                # blows come on a rhythm: let the shield take the next one, then swing right after it
                if b is not None and s.facing is not None and abs(wrap_degrees(b - s.facing.yaw)) > 20.0:
                    await stance.raise_(face)
                await run.mc.wait(1)
                continue
            if cooldown_ready(run, fs, s) and await strike(run, fs, stance, t):
                await run.mc.wait(1)
                s2 = await run.snap(SUBTITLES)
                tc = class_of_detection(t.cls) or cls
                if hurt_seen(run, s2, tc) or kill_seen(run, s2, tc):
                    fs.landed += 1
                if kill_seen(run, s2, tc):
                    killed += 1
                await stance.raise_(face)  # straight back behind the shield
                continue
            # in reach, cooldown still charging (or the swing was refused): shield toward it
            if not stance.up:
                await stance.raise_(face)
            elif b is not None and s.facing is not None and abs(wrap_degrees(b - s.facing.yaw)) > 20.0:
                await stance.raise_(face)  # re-aim the shield at it
            await run.mc.wait(2)
    finally:
        await release_keys(run)
    run.data.update({"swings": fs.swings, "landed": fs.landed, "refused": fs.refused[-4:]})
    if fs.refused and not fs.swings:
        raise SkillFailure("survival.fight_aborted", f"every swing was refused ({fs.refused[-1]} on the line)", partial=bool(run.evidence))
    raise SkillFailure("survival.threat_unresolved", f"the {cls} was not killed ({fs.swings} swings, {fs.landed} landed)", partial=bool(run.evidence))


async def pillar_refuge(run: SurvivalRun, *, swing: bool, watch_classes: tuple[str, ...], height: int | None = None, max_s: float | None = None) -> Outcome:
    """Pillar up out of melee reach, then swing down (``swing``) or wait until the classes are gone."""
    s = await run.snap(F3, HUD)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    if s.dimension is Dimension.END:
        raise SkillFailure("survival.wrong_dimension", "no pillars in the End (gate.dragon.never_on_pillar_while_flying)")
    h = height if height is not None else run.facts.pillar_safe_height
    item = await Builder(run).material()
    y0 = s.position.y
    r = run.keep(await run.m.move.pillar_up(h, item))
    if not r.ok and not r.partial:
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    s = await run.snap(F3, HUD)
    if s.position is None or s.position.y < y0 + h - 0.5:
        raise SkillFailure("survival.threat_unresolved", f"pillar reached {0 if s.position is None else s.position.y - y0:.1f} of {h} blocks", partial=bool(run.evidence))
    run.add_evidence([s.f3_evidence(f"on a {h}-block pillar (y {y0:.1f} -> {s.position.y:.1f})", before=y0, after=s.position.y)])
    run.data["on_pillar"] = h
    fs = FightState()
    stance = ShieldStance(run, fs)
    if swing:
        await select_axe(run, fs)
    reach = run.mc.facts.entity_reach
    watch = seconds_to_ticks(max_s if max_s is not None else run.cfg.pillar_watch_s)
    quiet_need = seconds_to_ticks(run.cfg.threat_listen_s)
    settle = seconds_to_ticks(run.cfg.blind_settle_s)
    waited = quiet = since_hit = 0
    blind = False
    last_h = s.health
    yaw = s.facing.yaw if s.facing else 0.0
    try:
        while waited < watch + quiet_need and quiet < quiet_need:
            s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
            if s.dead:
                raise SkillFailure("core.death", "died on the pillar", partial=True)
            creeper = _creeper_cue(run, s)
            if creeper is not None:
                _ask_threat(run, creeper, "creeper at the pillar")
                raise SkillFailure("survival.fight_aborted", "a creeper hissing or within its blast at the pillar", partial=bool(run.evidence))
            if s.health is not None and last_h is not None and s.health < last_h - 0.01:
                quiet = 0
                since_hit = 0
            else:
                since_hit += 5
            last_h = s.health if s.health is not None else last_h
            near = detections_of(s.detections, watch_classes) if s.detections is not None else None
            if near is None:
                quiet = 0
                if since_hit >= settle:
                    blind = True  # detections unknown: quiet cannot be read; no hit for the settle time ends it
                    break
            elif near:
                quiet = 0
                t = nearest(near)
                if swing and t is not None and t.distance_est is not None and t.distance_est <= reach + 0.3:
                    if await strike(run, fs, None, t):
                        await run.mc.wait(3)
                        continue
            else:
                quiet += 5
            # look down and around in turn: the mobs gather at the foot of the pillar
            yaw = wrap_degrees(yaw + 90.0)
            await run.m.aim.look_to(Facing(yaw, 55.0), 8.0, stepping=False)
            await run.mc.wait(5)
            waited += 5
    finally:
        await release_keys(run)
    if blind:
        s = await run.snap(F3, HUD)
        run.add_evidence([s.hud_evidence(f"no hit on the {h}-block pillar for {run.cfg.blind_settle_s:g} s (detections unknown)", after=s.health)])
        run.data["blind_pillar"] = True
        return run.succeeded(f"on a {h}-block pillar, no hit for {run.cfg.blind_settle_s:g} s (nothing in view: the mobs may still be below)")
    if quiet >= quiet_need:
        s = await run.snap(F3, DETECTIONS)
        run.add_evidence([s.detection_evidence(f"no {', '.join(watch_classes)} near the pillar for {run.cfg.threat_listen_s:g} s")])
        run.publish(ThreatAssessed(skill=run.name, row="pillar", act="pillar_fight", resolved=True, quiet_classes=watch_classes, detail="pillar refuge: quiet"))
        return run.succeeded(f"on a {h}-block pillar, nothing of {', '.join(watch_classes)} near")
    raise SkillFailure("survival.threat_unresolved", f"still threatened on the pillar after {waited} ticks", partial=bool(run.evidence))


async def _pillar(run: SurvivalRun, p: PillarParams) -> Outcome:
    classes = tuple(p.classes) or tuple(sorted(PILLAR_MELEE))
    if any(c in REFUSED_TARGETS for c in classes) and p.swing:
        raise SkillFailure("survival.target_refused", f"never swing at {[c for c in classes if c in REFUSED_TARGETS]}")
    s = await run.snap(HUD)
    if s.health is None:
        raise SkillFailure("survival.perception_unknown", "health unknown")
    return await pillar_refuge(run, swing=p.swing, watch_classes=classes, height=p.height, max_s=p.max_s)


FIGHT_THREAT = SurvivalSkill(
    make_spec(FIGHT_NAME, "Fight one zombie-class mob (or a shooter after a shielded approach) with full-cooldown axe swings behind the shield; aborts to a seal below the retreat health", FightParams, 1200, 2400, tags=("melee", "combat"), risk=RiskClass.MEDIUM),
    _fight,
)
PILLAR_FIGHT = SurvivalSkill(
    make_spec(PILLAR_NAME, "Several melee mobs: pillar up out of their reach (melee-safe height) and swing down at those within reach, or wait them out", PillarParams, 1200, 4800, tags=("melee", "combat", "climb_pillar", "stand_on_pillar"), risk=RiskClass.MEDIUM),
    _pillar,
)

__all__ = ["FIGHT_THREAT", "FightParams", "PILLAR_FIGHT", "PillarParams", "pillar_refuge"]
