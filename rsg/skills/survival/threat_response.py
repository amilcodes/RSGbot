"""``survival.threat_response``: a mob was heard, seen walking up, or hit the player unseen; get safe.

The pause-tier answer to "in a cave or the Nether you hear a mob behind you". The alarm watchdog
pauses on the warning (``alarm.hostile.*`` subtitles and detections, ``alarm.hit_taken``,
``alarm.health_drop``, ``alarm.low_health``, ``alarm.creeper_hiss``) and the supervisor offers this
skill with the cues it read (class, kind, severity, key, the subtitle arrow and the yaw it was read
at, age, health). In the realtime tier the supervisor runs it at once as the reflex. The skill:

1. **checks six** (:mod:`.checksix`): turns in steps of at most 90 degrees, pausing between them,
   until the mob is seen, the arrows pin a bearing, or the step budget is spent; searches close
   (at the feet, then up a wall) after a hit; counts others when the first is far; faces it;
2. **reads the ground** (:mod:`.terrain`): a 1-wide tunnel, a cave, the open; lava and edges;
3. reads the **gear** (shield, axe, blocks, fire resistance, gold armour, warped fungus) and the HUD;
4. **decides** with the table in :mod:`.threat_table` and **acts**: tunnel plugs, a pocket dug into
   rock and plugged behind, the INV-F box, cover from shooters (a wall toward one once it shows
   itself), gold armour for an angry piglin, the shield wall (:mod:`.defence`) for a threat already
   on top of the player that must not be fought, a pillar against several melee mobs. A hissing
   creeper skips all of that (the fuse may have under a second left): the shield toward it, or two
   sprinting ticks clear and then the shield.

It never swings a weapon itself and never climbs a pillar itself: a fight or a pillar is handed on as
a follow-up skill call (``survival.fight_threat`` / ``survival.pillar_fight``, whose gate tags then
apply) through the ``survival.threat_assessed`` event, so the gates can still remove it (lava behind,
the dragon perch) and the fallback (a forced seal) replaces it then. A hand-off decided while acting
is published only when the act succeeded.

Every branch fails safe: unknown detections or unknown health lead to plugging, sealing or the
shield, never to a fight; unknown hazards forbid fights (and stop a sprint); a fight needs the
shield, a known Easy difficulty and at most ``max_hostiles_engaged`` mobs; subtitle silence counts
only from an OK reading. A plug or wall holds after ``threat_no_damage_s`` without damage (a mob may
keep groaning behind it); a box is reopened after ``threat_listen_s`` of silence, never on the
surface at night. The long quiet window (``threat_walled_quiet_s``, presence lines only) is asked
for only behind a two-layer plug, a pocket or a closed box; a one-layer column, a fungus or a
reopened box gets the short one. A failed tunnel plug is read as "the mob stands in that end" only
on evidence (a placement the game refused, a blow while plugging), never from running out of blocks.
While an angry piglin or zombified piglin was heard, nothing is dug (``SurvivalRun.never_hit``,
``Builder.dig_guard``): holding attack would hit it.

Gate tags ``shelter`` and ``hide`` (it seals and breaks line of sight; the dragon's first perch
removes it, which is right: no sealing in during the perch). It never declares ``melee``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.items import GOLD_ARMOUR_ITEMS
from rsg.core.observation import ObsChannel, ReadingStatus, SubtitleDirection
from rsg.core.evidence import EvidenceKind
from rsg.core.outcome import Outcome
from rsg.core.ruleset import Difficulty
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, seconds_to_ticks, wrap_degrees
from rsg.gates.policy import danger_value
from rsg.gates.predicates import gold_armour_not_verified
from rsg.gates.signals import EXTRA_ARMOR_WORN as ARMOR_WORN_EXTRA
from rsg.motor import run_primitive
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import Heading, bearing_of, cell_gap, nearest
from rsg.motor.primitives.blocks import lava_near
from rsg.motor.reflexes.skills import CREEPER, CREEPER_HISS, enderman_water_or_roof, retreat, retreat_from
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .builder import Builder
from .checksix import Hypothesis, LocStatus, Localisation, ThreatCue, check_six, found, newest_health
from .combat import ShieldStance, has_shield
from .eat import eat_to
from .events import ThreatAssessed
from .hearing import EXPLOSION, MOB_SOUNDS, blocked_line, class_of_detection, class_of_key, detections_of, heard, heard_any, normalise_key
from .plugs import find_wall, heading_toward, plug_toward, pocket_into_wall
from .shelter import ShelterResult, build_box_shelter, open_shelter
from .sight import MOB_SHOOTERS, break_line_of_sight
from .terrain import TerrainKind, TerrainReading, read_terrain
from .threat_table import FIGHT_SKILL, PILLAR_MELEE, PILLAR_SKILL, Act, Plan, Situation, decide, fight_allowed
from .defence import bolt, heard_class, shield_wall

NAME = "survival.threat_response"
DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
HAZARDS = ObsChannel.HAZARDS
FATAL = frozenset({"core.death", "motor.took_damage", "motor.fell"})
FIRE_RES_POTION = "minecraft:potion"
WARPED_FUNGUS = "minecraft:warped_fungus"
WAIT_CHUNK = 10
NEVER_HIT = ("piglin", "zombified_piglin")
"""Heard or seen in this response: no digging while one may be on the crosshair line (``Builder.clear``)."""


class ThreatParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cues: tuple[ThreatCue, ...] = Field(default=(), max_length=4)
    mode: Literal["pause", "realtime"] = "pause"
    forbid_fight: bool = False
    force_seal: bool = False


# --- reading the situation -----------------------------------------------------------------------------------------


def cues_from_view(run: SurvivalRun, s: Snapshot) -> tuple[ThreatCue, ...]:
    """Cues read from the subtitles on screen now (when the skill is called without any)."""
    lang = run.ctx.extras.get("lang")
    out: list[ThreatCue] = []
    yaw = s.facing.yaw if s.facing is not None else None
    for cls in MOB_SOUNDS:
        for sub in heard(s.subtitles, cls, max_age_s=run.facts.subtitle_display_s, lang=lang)[:1]:
            out.append(ThreatCue(mob_class=cls, key=sub.key, arrow=sub.direction, yaw=yaw, age_s=sub.age_s, health=s.health, severity="presence"))
    if not out:
        out.append(ThreatCue(mob_class=None, yaw=yaw, health=s.health, severity="damage"))
    return tuple(out[:4])


def _with_class(c: ThreatCue) -> ThreatCue:
    """A cue whose alarm named no class gets the class its subtitle key belongs to."""
    if c.mob_class is not None or c.key is None:
        return c
    k = class_of_key(c.key)
    return c if k is None else c.model_copy(update={"mob_class": k[0]})


def _gear(run: SurvivalRun, s: Snapshot) -> dict[str, Any]:
    inv = run.view.inventory

    def held(item: str) -> bool:
        if s.hotbar_index_of(item, any_variant=True) is not None:
            return True
        return bool(inv.known and (inv.count(item) or 0) > 0)

    effects = s.hud.effects if s.hud is not None else None
    axe = next((a for a in run.cfg.axes if held(a)), None)
    gold_missing = gold_armour_not_verified(run.view, {"min_confidence": run.risk.min_perception_confidence})
    return {
        "has_shield": has_shield(s),
        "has_axe": axe is not None,
        "axe_damage": None if axe is None else run.facts.axe_damage(axe),
        "fire_res": s.hotbar_index_of(FIRE_RES_POTION, run.cfg.fire_resistance_variant) is not None,
        "fire_res_active": bool(effects) and any(e.effect.endswith(run.cfg.fire_resistance_variant) for e in effects or ()),
        "gold_worn": None if gold_missing is None else not gold_missing,
        "gold_held": next((g for g in sorted(GOLD_ARMOUR_ITEMS) if s.hotbar_index_of(g) is not None), None),
        "warped_fungus": s.hotbar_index_of(WARPED_FUNGUS) is not None,
    }


def _primary(cues: tuple[ThreatCue, ...], loc: Localisation) -> ThreatCue | None:
    """The cue the response is about: the localised class's, else the most severe."""
    rank = {"attack": 0, "damage": 1, "presence": 2, None: 3}
    if loc.cls is not None:
        for c in cues:
            if c.mob_class == loc.cls:
                return c
    return min(cues, key=lambda c: rank.get(c.severity, 3)) if cues else None


async def _situation(run: SurvivalRun, p: ThreatParams, cues: tuple[ThreatCue, ...], loc: Localisation, t: TerrainReading, s: Snapshot, b: Builder) -> Situation:
    risk = run.risk
    gear = _gear(run, s)
    cue = _primary(cues, loc)
    cls = loc.cls or (cue.mob_class if cue is not None else None)
    if cls is None and loc.detection is not None:
        cls = class_of_detection(loc.detection.cls)
    lang = run.ctx.extras.get("lang")
    hiss = s.subtitle(CREEPER_HISS) is not None or bool(heard(s.subtitles, "creeper", kinds=("attack",), max_age_s=run.facts.subtitle_display_s, lang=lang))
    creepers = s.detections_of(CREEPER)
    c_near = nearest(creepers)
    stare = bool(heard(s.subtitles, "enderman", kinds=("attack",), max_age_s=run.facts.subtitle_display_s, lang=lang))
    engaged = 0
    if s.detections is not None and cls is not None:
        engaged = sum(1 for d in detections_of(s.detections, (cls,)) if d.distance_est is not None and d.distance_est <= run.cfg.threat_engaged_radius_blocks)
    try:
        fuse = run.mc.facts.creeper_fuse()
        cancel = float(fuse["cancel_blocks"])
    except Exception:  # noqa: BLE001 - a missing fact: the risk policy's retreat distance
        cancel = float(risk.creeper_retreat_blocks)
    try:
        blocks = await b.stock()
    except SkillFailure:
        blocks = 0
    # blind (detections unknown): a hit at the cue with no shooter heard was a mob on top of the player,
    # even when no second hit came during the look-around (building beside it only takes its hits)
    blind = not (loc.detections_known and s.detections is not None)
    shooter_heard = any(c.mob_class in MOB_SHOOTERS or c.threat_kind == "ranged" for c in cues) or cls in MOB_SHOOTERS
    contact = loc.contact or (blind and not shooter_heard and any(c.severity == "damage" for c in cues))
    return Situation(
        f3_known=s.position is not None and s.facing is not None,
        mob_class=cls,
        threat_kind=cue.threat_kind if cue is not None else None,
        severity=cue.severity if cue is not None else None,
        loc=loc.status,
        bearing=loc.bearing_deg,
        distance=loc.distance,
        count=loc.seen_count,
        engaged=engaged,
        contact=contact,
        health=s.health,
        hunger=s.hunger,
        dimension=s.dimension,
        night=run.facts.is_night(run.view.clock.day_time_ticks) if s.dimension is Dimension.OVERWORLD else False,
        terrain=t.kind,
        axis_yaw=t.axis_yaw,
        near_lava=t.near_lava,
        edge=t.edge,
        detections_known=loc.detections_known and s.detections is not None,
        has_shield=gear["has_shield"],
        has_axe=gear["has_axe"],
        blocks=blocks,
        fire_res=gear["fire_res"],
        fire_res_active=gear["fire_res_active"],
        gold_worn=gear["gold_worn"],
        gold_held=gear["gold_held"] is not None,
        warped_fungus=gear["warped_fungus"],
        creeper_hissing=hiss,
        creeper_distance=c_near.distance_est if c_near is not None else None,
        enderman_provoked=stare or loc.enderman_seen and any(c.mob_class == "enderman" for c in cues),
        forbid_fight=p.forbid_fight,
        force_seal=p.force_seal,
        easy=_easy(run),
        axe_damage=gear["axe_damage"],
        one_blow_hp=run.facts.mob_health("silverfish") or 8.0,
        cleared_all=loc.cleared_all,
        retreat_hp=risk.retreat_health_hp,
        max_engaged=risk.max_hostiles_engaged,
        pre_fight_hunger=risk.pre_fight_min_hunger,
        creeper_cancel_blocks=cancel,
        plug_min_gap=run.cfg.plug_min_gap_blocks,
        pillar_blocks=run.facts.pillar_safe_height,
    )


def _cue_age_s(cues: tuple[ThreatCue, ...], s: Snapshot) -> float:
    now = s.tick
    ticks = [c.tick for c in cues if c.tick is not None]
    if now is None or not ticks:
        return 0.0
    return (now - max(ticks)) / 20.0


def _stale_hit(run: SurvivalRun, cues: tuple[ThreatCue, ...], s: Snapshot) -> bool:
    """Row T3s's evidence: every cue a bare hit (no class, kind or subtitle) carrying its tick and health,
    the newest at least ``threat_stale_hit_s`` old, health now not below the cue's, and an OK subtitle
    reading with no hostile line. Anything unknown is not stale."""
    if not cues or any(c.mob_class is not None or c.key is not None or c.threat_kind is not None or c.severity != "damage" or c.tick is None or c.health is None for c in cues):
        return False
    if s.tick is None or s.health is None or _cue_age_s(cues, s) < run.cfg.threat_stale_hit_s:
        return False
    if s.health < min(c.health for c in cues if c.health is not None) - 0.01:
        return False
    if s.reading(SUBTITLES).status is not ReadingStatus.OK:
        return False
    return not heard_any(s.subtitles, tuple(MOB_SOUNDS), max_age_s=run.facts.subtitle_display_s, lang=run.ctx.extras.get("lang"))


def _easy(run: SurvivalRun) -> bool | None:
    """The run's difficulty is Easy (the ruleset's; every fight's damage budget assumes it)."""
    d = getattr(run.ctx.ruleset, "difficulty", None)
    return None if d is None else d is Difficulty.EASY


# --- listening ----------------------------------------------------------------------------------------------------


@dataclass
class Watch:
    damage: bool
    silent: bool
    waited: int
    snap: Snapshot


async def watch(run: SurvivalRun, classes: tuple[str, ...], *, min_s: float, quiet_s: float, max_s: float, health0: float | None) -> Watch:
    """Wait at least ``min_s``; stop at the first health loss, else once ``classes`` were silent for
    ``quiet_s`` (after ``min_s``) or at ``max_s``. Silence counts only on frames whose subtitle reading
    is OK: a LOW_CONFIDENCE or unknown reading proves nothing."""
    lang = run.ctx.extras.get("lang")
    need_min = seconds_to_ticks(min_s)
    need_quiet = seconds_to_ticks(quiet_s)
    limit = max(need_min, seconds_to_ticks(max_s))
    waited = quiet = 0
    last_h = health0
    s = await run.snap(HUD, SUBTITLES)
    while True:
        await run.mc.wait(WAIT_CHUNK)
        waited += WAIT_CHUNK
        s = await run.snap(HUD, SUBTITLES)
        if s.dead:
            raise SkillFailure("core.death", "died while walled off")
        h = s.health
        if h is not None and last_h is not None and h < last_h - 0.01:
            return Watch(True, False, waited, s)
        if h is not None:
            last_h = h
        if s.reading(SUBTITLES).status is not ReadingStatus.OK:
            quiet = 0
        elif classes and heard_any(s.subtitles, classes, max_age_s=0.75, lang=lang):
            quiet = 0
        else:
            quiet += WAIT_CHUNK
        if waited >= need_min and quiet >= need_quiet:
            return Watch(False, True, waited, s)
        if waited >= limit:
            return Watch(False, quiet >= need_quiet, waited, s)


# --- acts ----------------------------------------------------------------------------------------------------------


class _Ctx:
    """What the acts share: the run, params, cues, localisation, terrain, situation, builder and stance."""

    def __init__(self, run: SurvivalRun, p: ThreatParams, cues: tuple[ThreatCue, ...], loc: Localisation, terrain: TerrainReading, sit: Situation, b: Builder, stance: ShieldStance, health0: float | None) -> None:
        self.run, self.p, self.cues, self.loc, self.t, self.sit, self.b, self.stance = run, p, cues, loc, terrain, sit, b, stance
        self.health0 = health0
        self.shelter: ShelterResult | None = None
        self.plugged: list[Heading] = []
        self.resolved = False
        self.quiet_s: float | None = None
        self.quiet: tuple[str, ...] = tuple(c for c in dict.fromkeys((sit.mob_class, *(c.mob_class for c in cues))) if c)
        self.follow: tuple[str, dict[str, Any], tuple[str, dict[str, Any]] | None] | None = None  # a hand-off decided while acting
        self.blind_built = False  # a blind shield wall settled once and the seal was tried
        self.plug_fail: str = ""  # the last plug failure (reason and detail)
        self.plug_mob_sign = False  # the last failed plug showed the mob in its cells (refused placement, a blow)

    @property
    def classes(self) -> tuple[str, ...]:
        return self.quiet


def _cue_bearing(x: _Ctx) -> float | None:
    b = x.loc.bearing_deg
    if b is not None:
        return b
    if x.t.kind is TerrainKind.TUNNEL_1W and len(x.t.open_ends) == 1:
        return x.t.open_ends[0].yaw  # a dead end (or one end plugged): it can only be at the open end
    cue = next((c for c in x.cues if c.yaw is not None), None)
    if cue is not None and cue.arrow is SubtitleDirection.LEFT:
        return wrap_degrees(cue.yaw - 90.0)  # type: ignore[operator]
    if cue is not None and cue.arrow is SubtitleDirection.RIGHT:
        return wrap_degrees(cue.yaw + 90.0)  # type: ignore[operator]
    return None


async def _shield_toward_bearing(x: _Ctx) -> bool:
    """Shield up toward the threat: pitched at the detection when it was seen (a spider at the feet is
    64 degrees down, out of view at eye level), else level toward the cue's bearing."""
    b = _cue_bearing(x)
    pitch = 0.0
    d = x.loc.detection
    if d is not None and d.pitch_offset_deg is not None:
        s = await x.run.snap(F3)
        if s.facing is not None:
            pitch = max(-85.0, min(85.0, s.facing.pitch + d.pitch_offset_deg)) if x.loc.steps == 0 else s.facing.pitch
    return await x.stance.raise_(Facing(b, pitch) if b is not None else None)


def _close(x: _Ctx) -> bool:
    """Too close to build: a hit was taken during the look-around, or the threat is within reach soon."""
    d = x.loc.distance
    return x.sit.contact or (d is not None and d < x.run.cfg.close_threat_blocks)


async def _plug(x: _Ctx, heading: Heading, *, layers: int | None = None, width: int = 1) -> bool:
    """Plug toward ``heading``; on failure record why and whether the mob showed itself in those cells:
    a placement the game silently refused (``motor.place_unverified``: an entity stands in the cell), a
    hit, or a new "Shield blocks" line while plugging. Running out of blocks, reach or perception is not."""
    run = x.run
    lang = run.ctx.extras.get("lang")
    s0 = await run.snap(HUD, SUBTITLES)
    bl0 = blocked_line(s0.subtitles, lang)
    try:
        await plug_toward(run, x.b, heading, layers=layers, width=width)
    except SkillFailure as f:
        if f.reason in FATAL:
            raise
        s1 = await run.snap(HUD, SUBTITLES)
        bl1 = blocked_line(s1.subtitles, lang)
        hit = s0.health is not None and s1.health is not None and s1.health < s0.health - 0.01
        blocked = bl1 is not None and (bl0 is None or (bl1.age_s is not None and bl0.age_s is not None and bl1.age_s < bl0.age_s - 1e-6))
        refused = "place_unverified" in f"{f.reason} {f.detail}"
        x.plug_fail = f"{f.reason} {f.detail}"
        x.plug_mob_sign = f.reason != "survival.not_enough_blocks" and (refused or hit or blocked)
        run.note(f"plug {heading.name.lower()} failed: {f.reason}" + (" (the mob is in it)" if x.plug_mob_sign else ""))
        return False
    x.plugged.append(heading)
    return True


def _plug_cell_count(x: _Ctx, layers: int | None = None) -> int:
    """Blocks one 1-wide, 2-high plug takes."""
    return 2 * (x.run.cfg.plug_layers if layers is None else layers)


def _tunnel_ends_toward(x: _Ctx) -> list[Heading]:
    """Tunnel ends to plug: the one toward the bearing, or both when the threat is unlocalised."""
    t = x.t
    if t.axis is None:
        return []
    ends = [h for h in (t.axis, t.axis.opposite) if h in t.open_ends]
    if x.loc.bearing_deg is not None and x.loc.status is not LocStatus.UNLOCALISED:
        h = heading_toward(x.loc.bearing_deg)
        if h in ends:
            return [h]
    return ends


async def _eat_up(x: _Ctx) -> None:
    run = x.run
    s = await run.snap(HUD)
    if s.hunger is None or s.hunger >= run.facts.max_hunger:
        return
    try:
        start, end, eaten = await eat_to(run, run.facts.max_hunger)
        run.data.update({"hunger_before": start, "hunger_after": end, "eaten": eaten})
    except SkillFailure as f:
        if f.reason in FATAL:
            raise
        run.note(f"eating stopped: {f.reason}")


def _fightable_now(x: _Ctx) -> bool:
    """The mob on top of the player may be fought behind the shield: a fightable class, axe and shield,
    Easy, known detections, no hazard (:func:`~.threat_table.fight_allowed`), health at least
    ``close_fight_min_health``."""
    sit = x.sit
    return fight_allowed(sit) and sit.health is not None and sit.health >= x.run.cfg.close_fight_min_health


def _single(x: _Ctx) -> bool:
    return max(x.sit.count, x.sit.engaged) <= max(1, x.sit.max_engaged)


def _pillarable(x: _Ctx) -> bool:
    sit = x.sit
    cls = sit.mob_class
    return (
        cls in (PILLAR_MELEE | {"hoglin", "zoglin"})
        and x.t.kind is TerrainKind.OPEN
        and sit.dimension in (Dimension.OVERWORLD, Dimension.NETHER)
        and sit.blocks >= sit.pillar_blocks
        and not sit.hazardous
    )


def _hand_pillar(x: _Ctx, *, swing: bool, classes: tuple[str, ...], why: str) -> None:
    """Hand the pillar on as ``survival.pillar_fight`` (its gate tags ``climb_pillar`` and
    ``stand_on_pillar`` apply; a forced seal replaces it when a gate removes it)."""
    x.follow = (PILLAR_SKILL, {"swing": swing, "classes": list(classes)}, (NAME, {"forbid_fight": True, "force_seal": True}))
    x.run.note(f"pillar handed on ({why})")


async def _wall_with_shield(x: _Ctx, *, max_s: float | None = None, attack_only: bool = False, what: str = "shield wall", until_far: float | None = None) -> Outcome:
    """The shield toward the threat until it is quiet. ``until_far``: stop as soon as the nearest threat is
    farther than this (detections known) and seal in then: the shield only buys the time to build."""
    run = x.run
    settle = None if x.blind_built else run.cfg.blind_settle_s
    w = await shield_wall(run, x.stance, x.classes, max_s=max_s or run.cfg.threat_seal_max_s, quiet_s=run.cfg.threat_listen_s, bearing=_cue_bearing(x), attack_only=attack_only, settle_s=settle, until_far=until_far)
    run.data.update({"shield_hits": w.hits, "shield_ticks": w.waited})
    if (w.settled or w.far) and not x.blind_built:
        # blind: nothing has hit for a while, so nothing is on top of the player now; or the threat backed off
        # past building distance: seal in rather than hold the shield until the time limit
        x.blind_built = True
        run.note(f"{what}: " + ("the threat backed off" if w.far else f"no hit for {run.cfg.blind_settle_s:g} s with nothing in view") + ": sealing in")
        return await _seal_now(x)
    if not w.resolved:
        raise SkillFailure("survival.threat_unresolved", f"{what}: still threatened after {w.waited} ticks ({w.hits} hits through)", partial=True)
    x.resolved = True
    return run.succeeded(f"{what}: quiet after {w.waited} ticks, {w.hits} hits through")


async def _close_defence(x: _Ctx, *, fight: bool = True) -> Outcome:
    """The threat is on top of the player (nothing can be built in time). A single fightable mob, localised,
    with the axe and the shield (``fight``: the T16 default and T4's documented exception: walking away
    only gives it free hits): hand on the fight behind the shield, down to ``close_fight_min_health``.
    Melee mobs still a few blocks off in the open: hand on a pillar. Else the shield, then a seal once it
    backs off. Never a fight against two or more (``max_hostiles_engaged``)."""
    run = x.run
    if fight and _fightable_now(x) and x.loc.status is LocStatus.LOCALISED and _single(x):
        cls = x.sit.mob_class
        params = {"target_cls": cls, "approach": "hold", "min_health": run.cfg.close_fight_min_health}
        x.follow = (FIGHT_SKILL, params, (NAME, {"forbid_fight": True, "force_seal": True}))
        await _shield_toward_bearing(x)
        return run.succeeded(f"{cls} too close to wall off: handed to {FIGHT_SKILL}")
    d = x.loc.distance
    if _pillarable(x) and (d is None or d >= run.cfg.pillar_min_gap_blocks) and not x.sit.contact:
        cls = x.sit.mob_class
        swing = fight and x.sit.has_axe and cls in PILLAR_MELEE and x.sit.detections_known and x.sit.easy is True
        _hand_pillar(x, swing=swing, classes=x.classes or (cls,), why="melee mobs a few blocks off in the open")  # type: ignore[arg-type]
        await _shield_toward_bearing(x)
        return run.succeeded(f"{cls} close in the open: handed to {PILLAR_SKILL}")
    return await _wall_with_shield(x, what="too close to wall off: shield toward it")


async def _tunnel_seal_unlocalised(x: _Ctx) -> tuple[bool, Heading | None, bool]:
    """Both ends of a 1-wide tunnel, the threat's side unknown (a hit or a groan, nothing seen).

    Not enough blocks for a plug: nothing is tried (``shield``). The first end is plugged; if it will not
    take its blocks AND the mob showed itself there (a placement the game refused: an entity in the cell;
    a hit or a "Shield blocks" line while plugging), the threat stands in it: sprint the other way
    (``tunnel_flee_ticks``), plug toward it, then behind. A plug that failed for any other reason (reach,
    perception) says nothing about where the mob is: the shield toward the cue instead. Returns
    (sealed, the end still open with the threat in it, use the shield toward the cue)."""
    run = x.run
    ends = _tunnel_ends_toward(x)
    try:
        stock = await x.b.stock()
    except SkillFailure:
        stock = 0
    if stock < _plug_cell_count(x):
        run.note(f"{stock} blocks: not enough for a tunnel plug")
        return False, None, True
    if len(ends) != 2:
        oks = [await _plug(x, h) for h in ends]
        bad = next((h for h, ok in zip(ends, oks) if not ok), None)
        if bad is not None and not x.plug_mob_sign:
            return False, None, True
        return bool(ends) and all(oks), bad, False
    first, other = ends
    if await _plug(x, first):
        if await _plug(x, other):
            return True, None, False
        return False, (other if x.plug_mob_sign else None), not x.plug_mob_sign
    if not x.plug_mob_sign:
        run.note(f"the {first.name.lower()} end would not close ({x.plug_fail.strip()}), no sign of the mob in it: shield toward the cue")
        return False, None, True
    run.note(f"the {first.name.lower()} end would not close: the threat is in it; running {other.name.lower()}")
    for _ in range(2):
        try:
            s, moved = await bolt(run, other.yaw, run.cfg.tunnel_flee_ticks)
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            break
        run.note(f"ran {moved:.1f} blocks {other.name.lower()}")
        x.b = Builder(run)
        if moved < 1.0:
            break
        if await _plug(x, first):
            ok = await _plug(x, other)
            return ok, None if ok else other, False
    return False, first, False


async def _seal(x: _Ctx, *, wait_s: float | None = None, reopen: bool | None = None, allow_fight: bool = True) -> Outcome:
    """T3/T16: plug the tunnel ends (both when unlocalised), else close the INV-F box; eat; listen.
    A threat already on top of the player leaves no time to build: :func:`_close_defence` (except in
    a 1-wide tunnel with the threat's side unknown, where the plugs find it: :func:`_tunnel_seal_unlocalised`)."""
    run = x.run
    tunnel_blind = x.t.kind is TerrainKind.TUNNEL_1W and x.t.axis is not None and (x.loc.status is LocStatus.UNLOCALISED or x.loc.bearing_deg is None)
    if tunnel_blind and not (_fightable_now(x) and allow_fight):
        sealed, open_end, shield = await _tunnel_seal_unlocalised(x)
        if shield:
            return await _wall_with_shield(x, what="tunnel not plugged: shield toward the cue")
        if not sealed and open_end is not None:
            w = await shield_wall(run, x.stance, x.classes, max_s=run.cfg.threat_seal_max_s, quiet_s=run.cfg.threat_listen_s, bearing=open_end.yaw)
            run.data.update({"shield_hits": w.hits})
            if w.resolved:
                x.resolved = True
                return run.succeeded(f"tunnel plugged but the {open_end.name.lower()} end, shield toward it: quiet after {w.waited} ticks")
            raise SkillFailure("survival.threat_unresolved", f"tunnel plugged but the {open_end.name.lower()} end, held behind the shield for {w.waited} ticks ({w.hits} hits through)", partial=True)
        if sealed:
            await _eat_up(x)
            return await _sealed_wait(x, wait_s=wait_s, reopen=reopen)
    if _close(x):
        return await _close_defence(x, fight=allow_fight)
    sealed = False
    if x.t.kind is TerrainKind.TUNNEL_1W:
        ends = _tunnel_ends_toward(x)
        oks = [await _plug(x, h) for h in ends]
        sealed = bool(ends) and all(oks)
        failed = [h for h, ok in zip(ends, oks) if not ok]
        if failed and any(oks) and x.plug_mob_sign:
            # the other end is closed and the mob showed itself in this one (a refused placement, a blow)
            w = await shield_wall(run, x.stance, x.classes, max_s=run.cfg.threat_seal_max_s, quiet_s=run.cfg.threat_listen_s, bearing=failed[0].yaw)
            run.data.update({"shield_hits": w.hits})
            if w.resolved:
                x.resolved = True
                return run.succeeded(f"one end plugged, shield toward the other: quiet after {w.waited} ticks")
            raise SkillFailure("survival.threat_unresolved", f"one end plugged, the other held behind the shield for {w.waited} ticks ({w.hits} hits through)", partial=True)
    if not sealed and x.t.kind is not TerrainKind.TUNNEL_1W:
        sealed = await _pocket(x)
    if not sealed:
        try:
            x.shelter = await build_box_shelter(run, builder=x.b)
            sealed = True
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            run.note(f"box not closed: {f.reason}")
            return await _close_defence(x, fight=allow_fight)
    await _eat_up(x)
    return await _sealed_wait(x, wait_s=wait_s, reopen=reopen)


async def _seal_now(x: _Ctx) -> Outcome:
    """Seal where the player stands, with nothing on top of it: tunnel plugs, else a pocket, else the box;
    then eat and wait. Nothing closed: back to the shield (once)."""
    run = x.run
    x.b = Builder(run)
    x.t = await read_terrain(run, x.b)
    sealed = False
    if x.t.kind is TerrainKind.TUNNEL_1W:
        sealed, _open, _shield = await _tunnel_seal_unlocalised(x)
    if not sealed and x.t.kind is not TerrainKind.TUNNEL_1W:
        sealed = await _pocket(x)
    if not sealed:
        try:
            x.shelter = await build_box_shelter(run, builder=x.b)
            sealed = True
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            run.note(f"box not closed: {f.reason}")
    if not sealed:
        return await _wall_with_shield(x, what="nothing closed: shield")
    await _eat_up(x)
    return await _sealed_wait(x, reopen=False)


async def _pocket(x: _Ctx) -> bool:
    """A 1-wide pocket dug into the nearest wall away from the threat (and the lava), plugged behind:
    cheaper than a box (a few cells dug, ``plug_layers`` x 2 placed) and rock on every side."""
    run = x.run
    avoid = [b for b in (_cue_bearing(x),) if b is not None]
    s = await run.snap(F3, HAZARDS)
    pos = s.position
    if pos is not None:
        lava = [p for p in lava_near(run.mc, s, pos, margin=run.cfg.shelter_lava_gap_blocks + 2.0) if pos.horizontal_distance(p) > 0.5]
        if lava:
            from rsg.core.units import yaw_to

            avoid.append(yaw_to(pos, min(lava, key=pos.horizontal_distance)))  # the nearest lava, not every cell of a channel
    found_wall = await find_wall(run, avoid=avoid, max_blocks=run.cfg.pocket_max_wall_blocks, half_angle=run.cfg.pocket_avoid_half_angle_deg)
    if found_wall is None:
        return False
    try:
        await pocket_into_wall(run, x.b, found_wall[0], found_wall[1])
    except SkillFailure as f:
        if f.reason in FATAL:
            raise
        run.note(f"pocket failed: {f.reason} {f.detail}")
        x.b = Builder(run)
        return False
    x.plugged.append(found_wall[0].opposite)
    return True


async def _protected(x: _Ctx, what: str, *, sealed: bool) -> Outcome:
    """A plug or wall is verified: no health lost for ``threat_no_damage_s`` makes it hold (the mob
    may still be heard behind it: it cannot reach). ``sealed``: a two-layer plug or a pocket (a seal
    the INV-F rule accepts) asks for the long quiet window; a one-layer column or a fungus does not."""
    run = x.run
    cfg = run.cfg
    s = await run.snap(HUD)
    w = await watch(run, x.classes, min_s=cfg.threat_no_damage_s, quiet_s=cfg.threat_listen_s, max_s=cfg.threat_no_damage_s, health0=s.health)
    run.data["watched_ticks"] = w.waited
    if w.damage:
        raise SkillFailure("survival.threat_unresolved", f"{what}, but health dropped within {w.waited} ticks", partial=True)
    run.add_evidence([w.snap.hud_evidence(f"no damage for {cfg.threat_no_damage_s:g} s after: {what}", after=w.snap.health)])
    x.resolved = True
    x.quiet_s = cfg.threat_walled_quiet_s if sealed else None
    return run.succeeded(f"{what}; no damage for {cfg.threat_no_damage_s:g} s" + ("" if w.silent else " (still heard behind it)"))


async def _sealed_wait(x: _Ctx, *, wait_s: float | None = None, reopen: bool | None = None, what: str = "sealed") -> Outcome:
    """Behind a seal: wait (at least ``wait_s``: an anger timer) for silence; reopen a box once quiet
    (never on the surface at night); still heard at ``threat_seal_max_s``: stay sealed. The long quiet
    window is asked for only while the player stays sealed; a reopened box gets the short one."""
    run = x.run
    cfg = run.cfg
    s = await run.snap(HUD)
    min_s = max(cfg.threat_no_damage_s, wait_s or 0.0)
    w = await watch(run, x.classes, min_s=min_s, quiet_s=cfg.threat_listen_s, max_s=max(cfg.threat_seal_max_s, min_s + cfg.threat_listen_s), health0=s.health)
    run.data["watched_ticks"] = w.waited
    if w.damage:
        raise SkillFailure("survival.threat_unresolved", f"{what}, but health dropped after {w.waited} ticks", partial=True)
    x.resolved = True
    x.quiet_s = cfg.threat_walled_quiet_s
    night_surface = x.sit.night is True and x.t.kind is TerrainKind.OPEN and x.sit.dimension is Dimension.OVERWORLD
    do_reopen = (cfg.threat_reopen_box and not night_surface) if reopen is None else reopen
    run.add_evidence([w.snap.hud_evidence(f"no damage for {w.waited / 20:.0f} s behind the seal", after=w.snap.health)])
    if not w.silent:
        run.data["left_sealed"] = True
        return run.succeeded(f"{what}; still heard after {w.waited / 20:.0f} s without damage: left sealed")
    run.add_evidence([w.snap.evidence(SUBTITLES, EvidenceKind.READING, f"no {', '.join(x.classes) or 'threat'} line for {cfg.threat_listen_s:g} s (subtitle reading OK)")])
    if x.shelter is not None and do_reopen:
        await open_shelter(run, x.shelter.plan, builder=x.b)
        x.quiet_s = None  # open again: only the short window, and only while the player stays here
        what += " and reopened"
    elif x.shelter is not None:
        run.data["left_sealed"] = True
        what += " (left sealed: night on the surface)"
    return run.succeeded(f"{what}: quiet for {cfg.threat_listen_s:g} s")


async def _creeper(x: _Ctx) -> Outcome:
    """T1: a creeper hissing or within its blast: in a tunnel with it along the axis at least 2 away,
    one layer at foot and head height (a broken line of sight stops the fuse); close or hissing,
    the shield toward it through the fuse (a raised shield takes the whole blast); farther, walk
    clear of it."""
    run = x.run
    s = await run.snap(F3, DETECTIONS, SUBTITLES)
    c = nearest(s.detections_of(CREEPER))
    b = bearing_of(s, c) if c is not None else _cue_bearing(x)
    d = c.distance_est if c is not None else None
    if x.t.kind is TerrainKind.TUNNEL_1W and d is not None and d >= 2.0 and b is not None and heading_toward(b) in x.t.open_ends:
        if await _plug(x, heading_toward(b), layers=1):
            return await _protected(x, "creeper plugged off in the tunnel", sealed=False)
    hissing = x.sit.creeper_hissing or s.subtitle(CREEPER_HISS) is not None or heard_class(run, s, "creeper", ("attack",), 1.5)
    if d is None or d < run.cfg.creeper_shield_blocks or hissing:
        fuse = float(run.mc.facts.creeper_fuse()["fuse_s"])
        w = await shield_wall(run, x.stance, ("creeper",), max_s=3.0 * fuse + 1.0, quiet_s=fuse, bearing=b, until_exploded=True)
        run.data.update({"shield_hits": w.hits, "exploded": w.exploded})
        if w.exploded:
            x.resolved = True
            return run.succeeded(f"creeper blast taken on the shield ({w.lost:g} HP lost)")
        if w.resolved:
            x.resolved = True
            return run.succeeded("creeper backed off behind the shield")
    from .threats import EvadeParams, _evade

    return await _evade(run, EvadeParams())


async def _enderman(x: _Ctx) -> Outcome:
    r = x.run.keep(await run_primitive(enderman_water_or_roof(x.run.mc)))
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=bool(x.run.evidence))
    return x.run.succeeded(f"enderman: {r.data.get('method')}")


async def _break_contact(x: _Ctx) -> Outcome:
    """T4 (low health, or contact with several): never fight. On top of the player: pillar out of
    reach (melee mobs in the open) or shield toward it; otherwise one sneaking retreat leg away
    from the threat (a tunnel: along the axis), then seal and heal."""
    run = x.run
    if _close(x) or x.loc.status is LocStatus.LOCALISED and x.loc.distance is not None and x.loc.distance < run.cfg.close_threat_blocks + 2.0:
        return await _close_defence(x, fight=True)  # the documented exception: one fightable mob on top, shield held
    away: float | None = None
    if x.loc.bearing_deg is not None:
        away = wrap_degrees(x.loc.bearing_deg + 180.0)
        if x.t.axis is not None:
            away = heading_toward(away).yaw if heading_toward(away) in x.t.open_ends else None
    if away is not None:
        try:
            s, moved = await retreat(run.mc, away, run.mc.config.reflex_retreat_ticks)
            run.add_evidence([s.f3_evidence(f"backed {moved:.1f} blocks away from the threat")])
        except Exception as exc:  # noqa: BLE001 - a blocked retreat: seal where we stand
            run.note(f"retreat leg failed: {exc}")
        if x.t.kind is TerrainKind.TUNNEL_1W:
            x.b = Builder(run)
            x.t = await read_terrain(run, x.b)
    return await _seal(x, allow_fight=True)


async def _hazard_wall(x: _Ctx) -> Outcome:
    """T5 (lava or an edge near): never fight. Close: the shield toward it first, without moving (a magma
    cube in contact hits every 10 ticks with knockback toward the lava); fire resistance in the Nether
    when held, but only out of contact or with health to spare (the drink lowers the shield for 32+
    ticks). Farther: step back from the lava, a pocket into the rock, else the box or the shield."""
    run = x.run
    sit = x.sit
    close = _close(x)
    if sit.dimension is Dimension.NETHER and sit.near_lava and sit.fire_res and not sit.fire_res_active and (not close or (sit.health or 0.0) > run.cfg.fire_res_contact_min_health):
        r = await run.m.items.select(FIRE_RES_POTION, variant=run.cfg.fire_resistance_variant)
        if r.ok:
            run.keep(r)
            await run.mc.ensure_running()
            await run.mc.body.use(run.mc.facts.use_ticks("drink") + 2)
            s = await run.snap(HUD)
            eff = s.hud.effects if s.hud is not None else None
            if eff is not None and any(e.effect.endswith(run.cfg.fire_resistance_variant) for e in eff):
                run.add_evidence([s.hud_evidence("fire resistance active")])
    if close:
        return await _wall_with_shield(x, what="beside lava or an edge: shield toward it, never a swing")
    if sit.near_lava:
        await _step_back_from_lava(x)
    x.b = Builder(run)
    x.t = await read_terrain(run, x.b)
    if await _pocket(x):
        await _eat_up(x)
        return await _protected(x, "pocket dug away from the hazard, plugged behind", sealed=True)
    return await _seal(x, reopen=False, allow_fight=False)


async def _step_back_from_lava(x: _Ctx) -> None:
    """Back away until visible lava is past the room a box shelter needs (``shelter_lava_gap_blocks``)."""
    run = x.run
    s = await run.snap(F3, HAZARDS)
    pos = s.position
    if pos is None:
        return
    lava = lava_near(run.mc, s, pos, margin=run.cfg.shelter_lava_gap_blocks + 1.0)
    if not lava:
        return
    try:
        s, moved = await retreat_from(run.mc, lava, run.cfg.shelter_lava_gap_blocks, run.mc.config.reflex_retreat_ticks * 2, gap=cell_gap)
        run.add_evidence([s.f3_evidence(f"stepped {moved:.1f} blocks back from the lava")])
    except Exception as exc:  # noqa: BLE001 - cornered by lava: build where we stand (the builder refuses lava cells)
        run.note(f"lava step-back failed: {exc}")


GOLD_SLOT_ORDER = ("boots", "helmet", "leggings", "chestplate")


def _armour_slot(item: str) -> str:
    return next((k for k in GOLD_SLOT_ORDER if item.endswith(k)), "")


async def _equip_gold(x: _Ctx) -> bool:
    """Right-click a gold piece on. In 1.16.1 that only fills an EMPTY armour slot (swapping came in
    1.19.4), so a piece whose slot a complete armour reading shows taken is skipped, boots first
    otherwise, and the next held piece is tried when the armour bar did not rise."""
    run = x.run
    worn_slots: set[str] = set()
    v = danger_value(run.view.extra(ARMOR_WORN_EXTRA))
    if v is not None and getattr(v, "complete", False):
        worn_slots = {_armour_slot(str(i)) for i in getattr(v, "items", ()) or ()}
    s = await run.snap(HUD)
    held = [g for g in GOLD_ARMOUR_ITEMS if s.hotbar_index_of(g) is not None and _armour_slot(g) not in worn_slots]
    held.sort(key=lambda g: GOLD_SLOT_ORDER.index(_armour_slot(g)) if _armour_slot(g) in GOLD_SLOT_ORDER else 9)
    for item in held[:2]:
        before = s.hud.armor if s.hud is not None else None
        r = await run.m.items.select(item)
        if not r.ok:
            continue
        run.keep(r)
        await run.mc.ensure_running()
        await run.mc.body.use(1)
        await run.mc.wait(2)
        s = await run.snap(HUD)
        after = s.hud.armor if s.hud is not None else None
        if before is not None and after is not None and after > before:
            run.add_evidence([s.hud_evidence(f"armour {before} -> {after} after equipping {item}", before=before, after=after)])
            return True
        run.note(f"{item}: the armour bar did not rise (slot taken?)")
    return False


async def _wall_off_and_wait(x: _Ctx, wait_s: float, *, attack_only: bool = True) -> Outcome:
    """Plug toward the threat in a tunnel (it is not on top of us), else shield toward it until its
    anger lines stop (``wait_s`` at most): building a box beside an angry mob only takes hits."""
    if x.t.kind is TerrainKind.TUNNEL_1W and not _close(x):
        ends = _tunnel_ends_toward(x)
        if ends and all([await _plug(x, h) for h in ends]):
            return await _sealed_wait(x, wait_s=wait_s, reopen=False, what="plugged off")
    return await _wall_with_shield(x, max_s=wait_s + x.run.cfg.threat_listen_s, attack_only=attack_only, what="shield toward the angry mob, never a swing")


async def _piglin(x: _Ctx) -> Outcome:
    """T6: gold armour on when held but not worn (it calms the piglin once the anger ends); never
    hit it; plug or shield until the angry snorts stop."""
    if x.sit.gold_worn is not True and x.sit.gold_held:
        await _equip_gold(x)
    return await _wall_off_and_wait(x, x.run.facts.piglin_anger_s + 5.0)


async def _zombified_piglin(x: _Ctx) -> Outcome:
    """T7: its anger does not wear off while it sees the player, and it calls the pack: always break the
    line of sight (tunnel plugs, a pocket, the box) and wait out the forgiveness window behind it. The
    shield only while it is too close to build, until it backs off."""
    wait = x.run.facts.zombified_piglin_forgive_max_s + 5.0
    if _close(x):
        return await _wall_with_shield(x, max_s=wait + x.run.cfg.threat_listen_s, attack_only=True, what="zombified piglin too close: shield until it backs off", until_far=x.run.cfg.close_threat_blocks + 1.0)
    return await _seal(x, wait_s=wait, reopen=False, allow_fight=False)


async def _hoglin(x: _Ctx) -> Outcome:
    """T8: a 1-wide tunnel (back off past its reach, plug toward it), a warped fungus beside the
    player, a pillar in the open, else the shield. Never melee on the ground."""
    run = x.run
    if x.t.kind is TerrainKind.TUNNEL_1W and x.loc.bearing_deg is not None:
        toward = heading_toward(x.loc.bearing_deg)
        back = toward.opposite
        if back in x.t.open_ends:
            from .geometry import stand_point

            _, feet, here = await x.b.feet()
            r = run.keep(await run.m.move.walk_to(stand_point(back.step(here, run.cfg.tunnel_retreat_cells)), 0.4, sneak=True))
            if r.reason in FATAL:
                raise SkillFailure.from_motor(r, partial=True)
            x.b = Builder(run)
        if await _plug(x, toward):
            return await _protected(x, "backed into the tunnel and plugged toward the hoglin", sealed=True)
    if x.sit.warped_fungus:
        _, feet, here = await x.b.feet()
        b = _cue_bearing(x)
        if b is not None:
            side = heading_toward(b)
        else:
            sf = (await run.snap(F3)).facing
            side = Heading.from_yaw(sf.yaw if sf is not None else 0.0)
        for cell in (side.step(here), side.left.step(here), side.right.step(here), side.opposite.step(here)):
            try:
                if await x.b.place(cell, stands=[here], item=WARPED_FUNGUS):
                    run.note("warped fungus placed")
                    return await _protected(x, "warped fungus placed beside the player", sealed=False)
            except SkillFailure as f:
                if f.reason in FATAL:
                    raise
    d = x.loc.distance
    if _pillarable(x) and not _close(x) and (d is None or d >= run.cfg.hoglin_pillar_min_blocks):
        _hand_pillar(x, swing=False, classes=("hoglin", "zoglin"), why="hoglin far enough to pillar")
        await _shield_toward_bearing(x)
        where = "at an unknown distance" if d is None else f"{d:.1f} blocks off"
        return run.succeeded(f"hoglin {where} in the open: handed to {PILLAR_SKILL} (no swing)")
    if not _close(x) and (d is None or d >= run.cfg.close_threat_blocks) and await _pocket(x):
        return await _protected(x, "pocket dug into the wall (a hoglin is too wide to follow), plugged behind", sealed=True)
    sit = x.sit
    if (
        sit.has_axe
        and sit.has_shield
        and sit.easy is True
        and sit.detections_known
        and x.t.hazards_known
        and not x.t.hazardous
        and sit.health is not None
        and sit.health >= run.cfg.hoglin_fight_min_health
        and _single(x)
    ):
        # T8's one exception (the last resort, documented): on top of the player, nothing else possible, on
        # flat ground with no lava or edge within the WIDER hoglin margin (the fight re-checks it): behind
        # the shield its hits are blocked; a launch there is a hop
        x.follow = (FIGHT_SKILL, {"target_cls": sit.mob_class, "approach": "hold", "ground_ok": True}, (NAME, {"forbid_fight": True, "force_seal": True}))
        await _shield_toward_bearing(x)
        return run.succeeded(f"{sit.mob_class} on top of the player on flat ground: handed to {FIGHT_SKILL} behind the shield")
    return await _wall_with_shield(x, what="hoglin too close to pillar: shield toward it")


async def _shooter(x: _Ctx, plan: Plan) -> Outcome:
    """T9-T11. A 1-wide tunnel: two-layer plugs toward it. A wither skeleton (melee, 2.4 tall): a 2-high
    pocket or the box (it cannot enter a 2-high space), never a column it walks round; too close: the
    shield until it backs off, then the seal. A witch (potions are not blocked): break the line of sight,
    else the seal. A skeleton, stray or trident drowned: a wall column toward it once it shows itself
    (never toward a guess: one not seen yet is waited for behind the shield, it shoots only with line of
    sight), else step behind cover."""
    run = x.run
    cls = x.sit.mob_class
    if x.t.kind is TerrainKind.TUNNEL_1W and not _close(x) and x.loc.status is not LocStatus.UNLOCALISED:
        ends = _tunnel_ends_toward(x)
        if ends and all([await _plug(x, h) for h in ends]):
            return await _protected(x, f"plugged toward the {cls}", sealed=True)
    if cls == "wither_skeleton":
        if _close(x):
            return await _wall_with_shield(x, what="wither skeleton too close: shield toward it (it blocks the blade and the wither effect)")
        return await _seal(x, allow_fight=False)
    if cls == "witch":
        try:
            out = await break_line_of_sight(run, classes=("witch",), bearing_hint=x.loc.bearing_deg)
            x.resolved = out.status.value == "succeeded"
            return out
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            run.note(f"no cover from the witch: {f.reason}")
        return await _seal(x, allow_fight=False)
    b = x.loc.bearing_deg if x.loc.status is LocStatus.LOCALISED else None
    if b is None:
        w = await shield_wall(run, x.stance, x.classes, max_s=run.cfg.shooter_wait_s, quiet_s=run.cfg.threat_listen_s, bearing=_cue_bearing(x), until_seen=True)
        run.data.update({"shield_hits": w.hits})
        if w.seen and w.bearing is not None:
            b = w.bearing
        elif w.resolved:
            x.resolved = True
            return run.succeeded(f"the {cls} did not show itself again: quiet behind the shield")
    if b is not None:
        await x.stance.lower()
        x.b = Builder(run)
        if await _plug(x, heading_toward(b), layers=1):
            try:
                return await _protected(x, f"walled off toward the {cls}", sealed=False)
            except SkillFailure as f:
                if f.reason != "survival.threat_unresolved":
                    raise
    if cls in MOB_SHOOTERS:
        try:
            out = await break_line_of_sight(run, classes=(cls,), bearing_hint=b)
            x.resolved = out.status.value == "succeeded"
            return out
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            run.note(f"no cover: {f.reason}")
    return await _wall_with_shield(x, what=f"no cover from the {cls}: shield toward it")


async def _tunnel_plug(x: _Ctx) -> Outcome:
    assert x.loc.bearing_deg is not None
    if not await _plug(x, heading_toward(x.loc.bearing_deg)):
        return await _seal(x)
    return await _protected(x, "tunnel plugged toward the threat", sealed=True)


async def _hand_off(x: _Ctx, plan: Plan) -> Outcome:
    """T13/T14: eat to the pre-fight hunger when the mob is not on top of us, face it shield up,
    and hand the fight on (the skill never swings)."""
    run = x.run
    sit = x.sit
    if sit.hunger is not None and sit.hunger < sit.pre_fight_hunger and (sit.distance is None or sit.distance > 5.0):
        try:
            await eat_to(run, sit.pre_fight_hunger)
        except SkillFailure as f:
            if f.reason in FATAL:
                raise
            run.note(f"pre-fight top-up stopped: {f.reason}")
    await _shield_toward_bearing(x)
    return run.succeeded(f"{plan.why}: handed to {plan.follow_up[0] if plan.follow_up else '?'}")


async def _nothing(x: _Ctx) -> Outcome:
    run = x.run
    s = await run.snap(F3, DETECTIONS)
    run.add_evidence([s.detection_evidence(f"no {', '.join(x.classes) or 'threat'} in view after looking all round")])
    x.resolved = True
    return run.succeeded("nothing in view in any direction and no damage: heard through the walls")


# --- the skill ----------------------------------------------------------------------------------------------------


async def _threat_response(run: SurvivalRun, p: ThreatParams) -> Outcome:
    s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES, HAZARDS)
    cues = tuple(_with_class(c) for c in p.cues) or cues_from_view(run, s)
    health0 = newest_health(cues, s.health)
    stance = ShieldStance(run)
    if s.position is None or s.facing is None:
        # T0: do not move blind; sneak, shield toward the cue
        await run.mc.set_keys(run.mc.keys.model_copy(update={"sneak": True}))
        await stance.raise_(None)
        raise SkillFailure("motor.f3_unreadable", "F3 unreadable: holding still, sneaking, shield up")
    c_det = nearest(s.detections_of(CREEPER))
    if any(c.mob_class == "creeper" for c in cues) or (c_det is not None and c_det.distance_est is not None and c_det.distance_est <= run.cfg.creeper_shield_blocks):
        return await _creeper_now(run, p, tuple(cues), s, stance, health0)
    if not p.force_seal and _stale_hit(run, cues, s):
        plan = decide(Situation(f3_known=True, health=s.health, dimension=s.dimension, stale_hit=True))
        if plan.act is Act.NOTHING:
            loc = Localisation(LocStatus.UNLOCALISED, detections_known=s.detections is not None)
            x = _Ctx(run, p, tuple(cues), loc, TerrainReading(TerrainKind.UNKNOWN), Situation(health=s.health, dimension=s.dimension, stale_hit=True), Builder(run), stance, health0)
            run.data.update({"row": plan.row, "act": plan.act.value})
            run.add_evidence([s.hud_evidence(f"health {s.health:g}, none lost since the hit", after=s.health), s.evidence(SUBTITLES, EvidenceKind.READING, "no hostile subtitle line (reading OK)")])
            x.resolved = True
            _publish(run, plan, x)
            return run.succeeded(f"no threat: the hit was {_cue_age_s(cues, s):.0f} s ago, nothing lost or heard since")
    if p.force_seal:
        loc = Localisation(LocStatus.UNLOCALISED, detections_known=s.detections is not None)
        t = nearest(found(s, tuple(c.mob_class for c in cues if c.mob_class)))
        if t is not None:
            loc = Localisation(LocStatus.LOCALISED, bearing_deg=bearing_of(s, t), arc_deg=0.0, distance=t.distance_est, cls=class_of_detection(t.cls), detection=t, seen_count=1, detections_known=True)
    else:
        loc = await check_six(run, cues, mode=p.mode, health0=health0)
    run.add_evidence(loc.evidence)
    run.never_hit = tuple(c for c in NEVER_HIT if any(q.mob_class == c for q in cues) or loc.cls == c)
    b = Builder(run)
    terrain = await read_terrain(run, b)
    s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
    sit = await _situation(run, p, tuple(cues), loc, terrain, s, b)
    plan = decide(sit)
    run.data.update(
        {
            "row": plan.row,
            "act": plan.act.value,
            "localisation": loc.summary(),
            "terrain": terrain.summary(),
            "mob_class": sit.mob_class,
            "follow_up": plan.follow_up[0] if plan.follow_up else None,
        }
    )
    d = "?" if sit.distance is None else f"{sit.distance:.1f}"
    run.note(f"{sit.mob_class} {sit.loc.value} d={d} n={max(sit.count, sit.engaged)} {terrain.summary()} det={sit.detections_known} hp={sit.health}")
    run.note(f"{plan.row} {plan.act.value}: {plan.why}")
    x = _Ctx(run, p, tuple(cues), loc, terrain, sit, b, stance, health0)
    if plan.follow_up is not None:
        _publish(run, plan, x)  # before acting: a slow act must not lose the hand-off
    ok = False
    try:
        out = await _act(x, plan)
        ok = out.status.is_success
    finally:
        if plan.follow_up is None:
            # a hand-off decided while acting is published only when the act succeeded (a failed or
            # cancelled act must not leave a fight queued behind it); a resolution always is
            _publish(run, plan, x, follow=ok)
    return out


async def _creeper_now(run: SurvivalRun, p: ThreatParams, cues: tuple[ThreatCue, ...], s: Snapshot, stance: ShieldStance, health0: float | None) -> Outcome:
    """T1 without the slow parts: a hissing creeper leaves 1.5 s or less (less after a fall), so no
    terrain probes. Seen two or more blocks off: the shield toward it through the fuse (a raised shield
    takes the whole blast). On top of the player or above it: sprint straight away. Not in view after
    two look steps: sprint away from where the arrow puts it."""
    cfg = run.cfg
    c = nearest(s.detections_of(CREEPER))
    # not in view: no look-around (the fuse may have under a second left); a few sprinting ticks away
    # from where the arrow puts it, then turn round and shield (below)
    b = bearing_of(s, c) if c is not None else None
    d = c.distance_est if c is not None else None
    sit = Situation(mob_class="creeper", creeper_hissing=True, health=s.health, dimension=s.dimension)
    plan = Plan("T1", Act.CREEPER, "creeper: shield toward it two or more blocks off, else sprint clear of the blast")
    x = _Ctx(run, p, cues, Localisation(LocStatus.LOCALISED if c is not None else LocStatus.UNLOCALISED, bearing_deg=b, distance=d), TerrainReading(TerrainKind.UNKNOWN), sit, Builder(run), stance, health0)
    fuse = float(run.mc.facts.creeper_fuse()["fuse_s"])
    try:
        if c is not None and d is not None and d >= cfg.creeper_shield_min_blocks and b is not None:
            w = await shield_wall(run, stance, ("creeper",), max_s=3.0 * fuse + 1.0, quiet_s=fuse, bearing=b, until_exploded=True)
            run.data.update({"shield_hits": w.hits, "exploded": w.exploded})
            x.resolved = w.exploded or w.resolved
            if w.exploded:
                return run.succeeded(f"creeper blast taken on the shield ({w.lost:g} HP lost)")
            if w.resolved:
                return run.succeeded("creeper backed off behind the shield")
        else:
            if b is not None:
                away = wrap_degrees(b + 180.0)
            else:
                cue = next((q for q in cues if q.mob_class == "creeper"), None)
                f = s.facing
                fy = f.yaw if f is not None else 0.0
                if cue is not None and cue.yaw is not None and cue.arrow in (SubtitleDirection.LEFT, SubtitleDirection.RIGHT):
                    # the middle of what the arrow allows under both overlay geometries (side to behind, 30+
                    # degrees off the look): the shield's half-plane centred there also covers a creeper above
                    # the look whose arrow shows only 15 or so degrees off it
                    h = Hypothesis()
                    h.intersect_arrow(cue.arrow, cue.yaw)
                    mid, _arc = h.centre()
                    away = wrap_degrees((mid if mid is not None else cue.yaw) + 180.0)
                elif s.detections is not None:
                    away = fy  # no arrow and nothing in view ahead (a known channel): it is behind or above
                else:
                    # no arrow and the view unknown: vanilla puts it AHEAD (within 60 degrees of the look),
                    # the union model ahead or behind, or it is on top of the player. Never run along the
                    # look axis: a step sideways, then the shield back toward where the player stood; its
                    # front half-plane then covers on top, ahead and behind alike
                    away = wrap_degrees(fy + 90.0)
            # a step or two clear (a creeper on top of the player is behind the shield's half-plane),
            # then turn round: it followed, or it fell where the player stood, in front now
            moved = 0.0
            if cfg.creeper_unseen_bolt_ticks > 0:
                s2, moved = await bolt(run, away, cfg.creeper_unseen_bolt_ticks)
                run.data["bolted_blocks"] = round(moved, 2)
                if any(normalise_key(q.key) == EXPLOSION for q in s2.subtitles or () if q.age_s is None or q.age_s <= 1.5):
                    x.resolved = True
                    return run.succeeded(f"ran {moved:.1f} blocks before the creeper blew")
            w = await shield_wall(run, stance, ("creeper",), max_s=3.0 * fuse + 1.0, quiet_s=fuse, bearing=wrap_degrees(away + 180.0), until_exploded=True)
            run.data.update({"shield_hits": w.hits, "exploded": w.exploded})
            x.resolved = w.exploded or w.resolved
            if w.exploded:
                return run.succeeded(f"ran {moved:.1f} blocks, then took the blast on the shield ({w.lost:g} HP lost)")
            if w.resolved:
                return run.succeeded("creeper backed off behind the shield")
        from .threats import EvadeParams, _evade

        return await _evade(run, EvadeParams())
    finally:
        _publish(run, plan, x)


async def _act(x: _Ctx, plan: Plan) -> Outcome:
    act = plan.act
    if act is Act.HOLD:
        await _shield_toward_bearing(x)
        raise SkillFailure("motor.f3_unreadable", "holding still")
    if act is Act.CREEPER:
        return await _creeper(x)
    if act is Act.ENDERMAN:
        return await _enderman(x)
    if act is Act.SEAL:
        return await _seal(x, allow_fight=plan.row == "T16")  # T3 (forced, unknown) never fights
    if act is Act.BREAK_CONTACT_SEAL:
        return await _break_contact(x)
    if act is Act.HAZARD_WALL:
        return await _hazard_wall(x)
    if act is Act.PIGLIN:
        return await _piglin(x)
    if act is Act.ZOMBIFIED_PIGLIN:
        return await _zombified_piglin(x)
    if act is Act.HOGLIN:
        return await _hoglin(x)
    if act in (Act.WITHER_SKELETON, Act.WITCH, Act.SHOOTER):
        return await _shooter(x, plan)
    if act is Act.TUNNEL_PLUG:
        return await _tunnel_plug(x)
    if act in (Act.FIGHT, Act.PILLAR_FIGHT):
        return await _hand_off(x, plan)
    return await _nothing(x)


def _publish(run: SurvivalRun, plan: Plan, x: _Ctx, *, follow: bool = True) -> None:
    fu = plan.follow_up
    fb = plan.fallback
    if fu is None and x.follow is not None and follow:
        fu = (x.follow[0], x.follow[1])
        fb = x.follow[2]
    run.publish(
        ThreatAssessed(
            skill=run.name,
            row=plan.row,
            act=plan.act.value,
            mob_class=x.sit.mob_class,
            status=x.loc.status.value,
            bearing=x.loc.bearing_deg,
            distance=x.loc.distance,
            count=x.loc.seen_count,
            follow_up_skill=fu[0] if fu else None,
            follow_up_params={k: v for k, v in (fu[1] if fu else {}).items() if v is not None},
            fallback_skill=fb[0] if fb else None,
            fallback_params=dict(fb[1]) if fb else {},
            resolved=x.resolved,
            quiet_classes=x.classes if x.resolved else (),
            quiet_s=x.quiet_s,
            detail=plan.why,
        )
    )


THREAT_RESPONSE = SurvivalSkill(
    make_spec(
        NAME,
        "A mob was heard or the player was hurt by something unseen: look around in short paused steps, then plug, seal, take cover or hand on a fight by the threat table",
        ThreatParams,
        2400,
        6000,
        tags=("shelter", "hide"),
        risk=RiskClass.LOW,
    ),
    _threat_response,
)


__all__ = ["NAME", "THREAT_RESPONSE", "ThreatParams", "Watch", "cues_from_view", "watch"]
