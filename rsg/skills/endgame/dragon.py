"""The perched-dragon fight: first-perch watch, axe melee on the head, the optional shielded
bed, and the exit portal.

All ten crystals are down before any of this (``gate.dragon.perched_only``; the attacking
skills also refuse unless :func:`crystals_cleared_verified` holds: pillars never seen are
unknown, never zero). The dragon's mode comes from :func:`read_dragon` (detection
tags ``perched`` / ``flying`` / ``dying``, else a body seen still over the exit bowl, and the
boss bar), the same rules as :class:`~.signals.DragonTracker`.

``endgame.first_perch_watch``
    Stand in the open (sky above, out of the exit bowl) 9-16 blocks from the fountain with the
    fountain in view, until the dragon perches: the first vision check is reused for every
    later perch, so a hidden first perch makes every perch end after a few seconds. The spot is
    confirmed before the wait (``endgame.watch_position``) and again when the perch starts
    (``endgame.first_perch_hidden``); success credits ``dragon.first_perch``.

``endgame.perch_melee``
    About five full-cooldown axe swings to the head per perch (the calculators' perch plan:
    the hit that takes the sitting damage past the take-off threshold ends the perch): stand
    beside the head (out of the breath cloud's footprint in front of it), never jump (the
    dragon is immune to critical hits), step out of any breath cloud (detections with their
    radius, else the fact radius; never jumping, and stopping with ``endgame.breath_blocked``
    after ``max_failed_escapes`` failed escapes), retreat out of breath range and eat at low
    health (checked first, every round). Every swing is checked against the boss bar. A landed
    perch credits no milestone: it is not the kill.

``endgame.perch_bed`` (optional, V06)
    Only with the dragon perched, no crystal in view or recorded standing, health at least
    ``bed_min_health_hp`` and two obsidian (fact ``bed.blast_shield_block``) held: the bed is laid
    across the line to the head (placed from beside it), two obsidian on the floor between the
    click stance and the pillow; the F3 targeted block on the eye-to-pillow line must be the
    obsidian (``endgame.bed_cover``) before the foot is clicked with an empty hand. The first
    hit during the set-up abandons it. Bed damage to a perched dragon is unmeasured
    (conservative 0) until V06 runs.

``endgame.exit_portal``
    Only on positive evidence of the death (:func:`death_evidence`: a ``dying`` tag or the boss
    bar at zero, a dying dragon recorded this run, the death subtitle, or exit-portal blocks):
    after the death animation (``dragon.death_animation_ticks``) the exit portal blocks appear
    in the fountain; walk into them; the credits screen is the evidence and credits both
    ``dragon.killed`` and ``dragon.exit_portal_entered``.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from rsg.calculators.dragon import melee_hits_until_takeoff
from rsg.core.evidence import EvidenceKind
from rsg.core.items import is_bed
from rsg.core.observation import Detection, ObsChannel, ScreenType
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees
from rsg.gates.signals import EXTRA_CRYSTALS_ALIVE, MS_CRYSTALS_CLEARED, AimTarget, DragonMode
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import BlockFace, Face, Heading, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import DEADLY

from .arrival import HITBOX_TAG, ensure_hitboxes, note_hitbox_tags, press_hitboxes_once
from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .combat import strike
from .common import AXES, OBSIDIAN, detection_position, eat_if_needed, first_owned, inventory_counts, position, require_dimension
from .events import AimTargetSet, BedCoverCleared, BedCoverRead, ExitPortalEntered, PerchSwing
from .geometry import bearing_to, melee_stances, point_along
from .memory import memory_for
from .signals import BREATH_CLASS, CRYSTAL_CLASS, DRAGON_BODY, DRAGON_CLASSES, DRAGON_HEAD, TAG_DYING, TAG_FLYING, TAG_PERCHED, DragonTracker

log = logging.getLogger(__name__)

NAME_WATCH = "endgame.first_perch_watch"
NAME_MELEE = "endgame.perch_melee"
NAME_BED = "endgame.perch_bed"
NAME_EXIT = "endgame.exit_portal"
EXIT_PORTAL_CLS = "block.minecraft.end_portal"
DEATH_SUBTITLE = "subtitles.entity.ender_dragon.death"
PORTAL_SUBTITLE = "subtitles.block.end_portal.spawn"
BED_SHIELD_BLOCKS = 2
"""Obsidian blocks in a row between the click stance and the pillow (:func:`_bed_layout`)."""


# --- reading the dragon ---------------------------------------------------------------------------------------------


@dataclass
class DragonRead:
    mode: DragonMode | None
    body: Detection | None
    head: Detection | None
    fraction: float | None
    snap: Snapshot

    @property
    def perched(self) -> bool:
        return self.mode is DragonMode.PERCHED


def _mode_from_tags(dets: list[Detection]) -> DragonMode | None:
    tags = {t for d in dets for t in d.tags}
    if TAG_DYING in tags:
        return DragonMode.DYING
    if TAG_FLYING in tags:
        return DragonMode.FLYING
    if TAG_PERCHED in tags:
        return DragonMode.PERCHED
    return None


async def read_dragon(run: EndgameRun, *, look: bool = True, still_ticks: int = 10) -> DragonRead:
    """Find the dragon (looking toward the fountain, then round) and decide its mode. A dying
    dragon (tag or boss bar at zero) is remembered for the run (``EndgameMemory.dragon_dying_tick``)."""
    s = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.BOSSBAR)
    dets = [d for d in s.detections_of("") if d.cls.startswith(DRAGON_CLASSES)]
    if not dets and look:
        pos = s.position
        cx, cz = run.efacts.exit_center_xz
        base = bearing_to(pos.x, pos.z, cx, cz) if pos is not None else (s.facing.yaw if s.facing else 0.0)
        for k, pitch in ((0, -20.0), (0, 10.0), (1, -20.0), (-1, -20.0), (2, -20.0), (2, 10.0)):
            await run.m.aim.look_to(Facing(wrap_degrees(base + 90.0 * k), pitch), tol_deg=5.0, stepping=False)
            s = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.BOSSBAR)
            dets = [d for d in s.detections_of("") if d.cls.startswith(DRAGON_CLASSES)]
            if dets:
                break
    note_hitbox_tags(run, s)
    boss = s.value(ObsChannel.BOSSBAR)
    frac = boss.fraction if boss is not None else None
    body = next((d for d in dets if d.cls == DRAGON_BODY), None)
    head = next((d for d in dets if d.cls == DRAGON_HEAD), None)
    mode = _mode_from_tags(dets)
    if frac is not None and frac <= 0.0:
        mode = DragonMode.DYING
    if mode is None and body is not None:
        p1 = detection_position(run, s, body)
        await run.mc.wait(still_ticks)
        s2 = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.BOSSBAR)
        b2 = next((d for d in s2.detections_of(DRAGON_BODY)), None)
        p2 = detection_position(run, s2, b2) if b2 is not None else None
        if p1 is not None and p2 is not None:
            cx, cz = run.efacts.exit_center_xz
            over = math.hypot(p2.x - cx, p2.z - cz) <= run.efacts.exit_bowl_radius + DragonTracker.PERCH_MARGIN_BLOCKS
            mode = DragonMode.PERCHED if over and p1.distance(p2) <= 0.6 else DragonMode.FLYING
        s = s2
    if mode is DragonMode.DYING:
        mem = memory_for(run)
        if mem.dragon_dying_tick is None:
            mem.dragon_dying_tick = run.now_tick()
    return DragonRead(mode, body, head, frac, s)


def crystals_in_view(snap: Snapshot) -> int:
    return len(snap.detections_of(CRYSTAL_CLASS))


def crystals_recorded_standing(run: EndgameRun) -> bool:
    """This run's crystal bookkeeping (``endgame.shoot_crystals`` / ``caged_crystal``) still has a
    crystal standing (an unrecorded End visit says nothing either way: see
    :func:`crystals_cleared_verified`)."""
    return any(state == "standing" for state, _ in memory_for(run).crystals.values())


def crystals_cleared_verified(run: EndgameRun, snap: Snapshot) -> tuple[bool, str]:
    """Are all the crystals verified down (the card's "crystals at 0")? Fail closed: no crystal
    in view AND one of: every pillar (fact count) recorded destroyed in this run's crystal
    record, the ``dragon.crystals_cleared`` milestone, or an ``endgame.crystals_alive`` reading of
    0. Pillars never seen count as unknown, never as cleared. Returns (verified, why)."""
    n = crystals_in_view(snap)
    if n:
        return False, f"{n} crystal(s) in view"
    if crystals_recorded_standing(run):
        return False, "a crystal is recorded standing"
    states = memory_for(run).crystals
    count = run.efacts.pillar_count
    if sum(1 for st, _ in states.values() if st == "destroyed") >= count:
        return True, f"all {count} pillars recorded destroyed"
    if run.view.milestones.reached(MS_CRYSTALS_CLEARED):
        return True, "crystals-cleared milestone"
    r = run.view.extra(EXTRA_CRYSTALS_ALIVE)
    if r is not None and r.known and r.value == 0:
        return True, "endgame.crystals_alive reads 0"
    return False, f"crystal count unverified ({sum(1 for st, _ in states.values() if st == 'destroyed')} of {count} recorded destroyed)"


def _breath_clouds(run: EndgameRun, snap: Snapshot) -> list[tuple[Vec3, float]]:
    out = []
    for d in snap.detections_of(BREATH_CLASS):
        p = detection_position(run, snap, d)
        if p is None:
            continue
        r = None
        for t in d.tags:
            if t.startswith("radius:"):
                try:
                    r = float(t.split(":", 1)[1])
                except ValueError:
                    r = None
        out.append((p, r if r is not None else run.efacts.breath_radius()))
    return out


_ESCAPE_TURNS = (0.0, 45.0, -45.0, 90.0, -90.0, 135.0, -135.0, 180.0)


PILLAR_CLEARANCE_BLOCKS = 7.0
"""Escape targets closer than this to a pillar's centre column are tried last: the widest tops
reach five blocks out, and a walk into a pillar stays in the cloud."""


def escape_headings(run: EndgameRun, origin: Vec3, away: float, radius: float, *, keep_out: float | None = None) -> list[float]:
    """Headings to try out of a cloud, nearest to ``away`` first, those whose rim point is clear
    of the pillars (fact ``end.pillar_centres``), outside the exit bowl and (with ``keep_out``,
    the crystal stage's fountain exclusion) farther than ``keep_out`` from the fountain
    before the rest."""
    centres = run.efacts.pillar_centres if run.efacts.has("end.pillar_centres") else []
    fx, fz = run.efacts.exit_center_xz

    def blocked(h: float) -> bool:
        tx, tz = point_along(origin.x, origin.z, h, radius)
        r = math.hypot(tx - fx, tz - fz)
        if r <= run.efacts.exit_bowl_radius + 2.0 or (keep_out is not None and r <= keep_out):
            return True
        return any(math.hypot(tx - cx - 0.5, tz - cz - 0.5) < PILLAR_CLEARANCE_BLOCKS for cx, cz in centres)

    heads = [wrap_degrees(away + t) for t in _ESCAPE_TURNS]
    return [h for h in heads if not blocked(h)] + [h for h in heads if blocked(h)]


async def _walk_out(run: EndgameRun, origin: Vec3, away: float, radius: float, *, keep_out: float | None = None) -> bool:
    """Walk from inside a circle around ``origin`` to its rim, trying headings around ``away``
    (:func:`escape_headings`): each heading gets a six-tick trial and is kept only if the
    player actually moved (a wall or a pillar beside the cloud stops the walk at once). Never
    jumps (``gate.dragon.never_jump_near``: the dragon is near whenever there is breath) and
    lets the motor sneak near edges. True when the player ends outside; False when every
    heading stalled (the caller backs off another way or stops)."""
    for heading in escape_headings(run, origin, away, radius, keep_out=keep_out):
        s, pos = await position(run)
        if math.hypot(pos.x - origin.x, pos.z - origin.z) >= radius - 1.0:
            return True
        tx, tz = point_along(origin.x, origin.z, heading, radius)
        if math.hypot(tx - pos.x, tz - pos.z) < 0.3:
            return True
        trial = run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 0.6, allow_jump=False, max_ticks=6))
        if trial.reason == "core.death":
            raise SkillFailure.from_motor(trial, partial=bool(run.evidence))
        s2, p2 = await position(run)
        if not trial.ok and math.hypot(p2.x - pos.x, p2.z - pos.z) < 0.4:
            continue
        if not trial.ok:
            r2 = run.keep(await run.m.move.walk_to(Vec3(tx, p2.y, tz), 0.6, allow_jump=False, max_ticks=30))
            if r2.reason == "core.death":
                raise SkillFailure.from_motor(r2, partial=bool(run.evidence))
            s2, p2 = await position(run)
        if math.hypot(p2.x - origin.x, p2.z - origin.z) >= radius - 1.0:
            return True
    return False


async def step_out_of_breath(run: EndgameRun, *, keep_out: float | None = None) -> bool | None:
    """When a breath / fireball cloud covers the feet, walk out of it (away from its centre).

    Returns ``None`` when no cloud in view reaches the feet, ``True`` when the player walked
    out, ``False`` when it is under a cloud and every escape heading stalled (walled in)."""
    s = await run.snap(F3, ObsChannel.DETECTIONS)
    pos = s.position
    if pos is None:
        return None
    for c, r in _breath_clouds(run, s):
        d = math.hypot(pos.x - c.x, pos.z - c.z)
        if d <= r + run.ecfg.breath_margin_blocks:
            # out of the cloud's centre; a cloud right on the player (a fireball aimed at the
            # feet) is left outward from the fountain, never toward the perch and its breath
            fx, fz = run.efacts.exit_center_xz
            away = bearing_to(c.x, c.z, pos.x, pos.z) if d > 1.0 else bearing_to(fx, fz, pos.x, pos.z)
            out_r = r + run.ecfg.breath_margin_blocks + 1.0
            return await _walk_out(run, c, away, out_r, keep_out=keep_out)
    return None


BACK_OFF_BLOCKS = 4.0
"""Back off this far from a hit whose cloud is not in view."""


async def escape_unseen_breath(run: EndgameRun, away_from: Vec3 | None, *, keep_out: float | None = None) -> bool:
    """Health is dropping with no cloud in view (the camera was up on the head): look down for
    the cloud and step out of it; with none seen, back off three blocks from ``away_from``.
    True when the player got out (or backed off)."""
    s, pos = await position(run)
    yaw = s.facing.yaw if s.facing else 0.0
    await run.m.aim.look_to(Facing(yaw, 75.0), tol_deg=4.0, stepping=False)
    got = await step_out_of_breath(run, keep_out=keep_out)
    if got is not None:
        return got
    for k in (1, 2, 3):
        await run.m.aim.look_to(Facing(wrap_degrees(yaw + 90.0 * k), 60.0), tol_deg=4.0, stepping=False)
        got = await step_out_of_breath(run, keep_out=keep_out)
        if got is not None:
            return got
    s, pos = await position(run)
    ref = away_from or Vec3(run.efacts.exit_center_xz[0], pos.y, run.efacts.exit_center_xz[1])
    ang = bearing_to(ref.x, ref.z, pos.x, pos.z)
    return await _walk_out(run, pos, ang, BACK_OFF_BLOCKS, keep_out=keep_out)


class EscapeCounter:
    """Failed breath escapes in a row: at ``max_failed_escapes`` the caller stops with
    ``endgame.breath_blocked`` instead of standing in the cloud."""

    def __init__(self, run: EndgameRun, what: str) -> None:
        self.run = run
        self.what = what
        self.failed = 0

    def note(self, result: bool | None) -> None:
        if result is False:
            self.failed += 1
            if self.failed >= self.run.ecfg.max_failed_escapes:
                raise SkillFailure("endgame.breath_blocked", f"{self.failed} breath escapes failed in a row during {self.what}", partial=bool(self.run.evidence))
        elif result is True:
            self.failed = 0


async def retreat_and_eat(run: EndgameRun, *, max_wait_ticks: int = 600) -> float | None:
    """Out of the sitting dragon's scan box (fact) toward the ring, eat, and wait for natural
    regeneration up to ``resume_health_hp``; returns the health read last."""
    s, pos = await position(run)
    cx, cz = run.efacts.exit_center_xz
    horizontal, _ = run.efacts.scan_box
    away = bearing_to(cx, cz, pos.x, pos.z)
    tx, tz = point_along(cx, cz, away, min(horizontal + 4.0, run.efacts.ring_radius - 6.0))
    run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 1.5, allow_drop=True))
    waited = 0
    health = None
    escapes = EscapeCounter(run, "the retreat")
    while waited <= max_wait_ticks:
        escapes.note(await step_out_of_breath(run))
        await eat_if_needed(run, below_hunger=19, low_health=run.efacts.max_health)
        s = await run.snap(HUD)
        health = s.health
        if health is not None and health >= run.ecfg.resume_health_hp:
            break
        await run.mc.wait(40)
        waited += 40
    return health


async def return_to_watch(run: EndgameRun, *, max_legs: int = 12) -> bool:
    """Back to the watch distance from the fountain, climbing steps (jumps) only while a look
    round finds no dragon within the jump-guard radius (``gate.dragon.never_jump_near``)."""
    from .arrival import dragon_clear

    cx, cz = run.efacts.exit_center_xz
    lo, hi = run.ecfg.watch_distance_blocks
    for _ in range(max_legs):
        s, pos = await position(run)
        d = math.hypot(pos.x - cx, pos.z - cz)
        if lo <= d <= hi:
            return True
        ang = bearing_to(cx, cz, pos.x, pos.z)
        tx, tz = point_along(cx, cz, ang, (lo + hi) / 2.0)
        jump_ok = await dragon_clear(run)
        r = run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 1.0, allow_jump=jump_ok))
        if r.ok:
            continue
        if r.reason in DEADLY:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        await step_out_of_breath(run)
        await run.mc.wait(20)
    return False


def _aim_event(run: EndgameRun, snap: Snapshot, target: AimTarget) -> None:
    r = snap.reading(ObsChannel.DETECTIONS)
    run.emit(AimTargetSet, target=target.value, provenance=r.provenance.value)


# --- endgame.first_perch_watch --------------------------------------------------------------------------------------


class WatchParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_ticks: int | None = Field(None, ge=100, le=72000)


async def _in_the_open(run: EndgameRun) -> bool:
    s = await run.snap(F3)
    yaw = s.facing.yaw if s.facing else 0.0
    await run.m.aim.look_to(Facing(yaw, -90.0), tol_deg=2.0, stepping=False)
    s = await run.snap(F3)
    return s.f3 is not None and s.targeted_block is None


async def watch_spot_ok(run: EndgameRun, dragon_y: float | None = None) -> tuple[bool, str]:
    """Is the player at a watch spot: inside the watch band round the fountain (which lies in
    the sitting dragon's horizontal scan box, fact ``dragon.sitting_scan_box``), within the
    box's vertical reach of the perched dragon (``dragon_y``, when seen), and under open sky?
    Returns (ok, why not)."""
    s, pos = await position(run)
    cx, cz = run.efacts.exit_center_xz
    lo, hi = run.ecfg.watch_distance_blocks
    horizontal, vertical = run.efacts.scan_box
    d = math.hypot(pos.x - cx, pos.z - cz)
    if not lo <= d <= min(hi, horizontal):
        return False, f"{d:.1f} blocks from the fountain (watch band {lo:g}-{min(hi, horizontal):g})"
    if dragon_y is not None and abs(pos.y - dragon_y) > vertical:
        return False, f"{abs(pos.y - dragon_y):.1f} blocks above or below the perched dragon (scan box {vertical:g})"
    if not await _in_the_open(run):
        return False, "no open sky above"
    return True, ""


async def go_watch_spot(run: EndgameRun) -> None:
    """Walk to the watch band and side-step round the fountain until the sky is open above;
    ``endgame.watch_position`` when no spot is confirmed."""
    cx, cz = run.efacts.exit_center_xz
    why = ""
    for k in range(run.ecfg.watch_open_sidesteps + 1):
        await return_to_watch(run)
        ok, why = await watch_spot_ok(run)
        if ok:
            return
        s, pos = await position(run)
        ang = bearing_to(cx, cz, pos.x, pos.z)
        side = 90.0 if k % 2 == 0 else -90.0
        tx, tz = point_along(pos.x, pos.z, wrap_degrees(ang + side), 3.0 * (1 + k // 2))
        run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 1.0, allow_jump=False))
    raise SkillFailure("endgame.watch_position", f"no watch spot confirmed: {why}", partial=bool(run.evidence))


async def _watch(run: EndgameRun, p: WatchParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    await go_watch_spot(run)
    waited = 0
    limit = p.max_ticks or cfg.watch_max_ticks
    escapes = EscapeCounter(run, "the first-perch watch")
    while waited <= limit:
        moved = await step_out_of_breath(run)
        escapes.note(moved)
        if moved is True:
            await go_watch_spot(run)  # back into the band, under open sky
        s = await run.snap(HUD)
        if s.health is not None and s.health <= cfg.retreat_health_hp:
            await eat_if_needed(run, below_hunger=19, low_health=run.efacts.max_health)
        dr = await read_dragon(run)
        if dr.perched and (dr.body is not None or dr.head is not None):
            ev = dr.snap.detection_evidence("dragon perched while the player is in view of it")
            seen = dr.body or dr.head
            dpos = detection_position(run, dr.snap, seen) if seen is not None else None
            ok, why = await watch_spot_ok(run, dpos.y if dpos is not None else None)
            if not ok:
                raise SkillFailure("endgame.first_perch_hidden", f"the dragon perched with the player out of the watch spot: {why}", partial=bool(run.evidence))
            s2, pos = await position(run)
            run.add_evidence([ev, s2.f3_evidence(f"watching from the open at {pos.x:.1f},{pos.y:.1f},{pos.z:.1f}")])
            run.data.update({"waited_ticks": waited})
            return run.succeeded(f"the dragon perched after {waited} ticks with the player in the open, in the watch band")
        await run.mc.wait(10)
        waited += 20  # the wait plus the stillness check inside read_dragon
    raise SkillFailure("endgame.watch_timeout", f"no perch in {waited} ticks", partial=bool(run.evidence))


FIRST_PERCH_WATCH = EndgameSkill(
    endgame_spec(
        NAME_WATCH,
        "Wait in the open within 20 blocks of the fountain, in the dragon's view, for the first perch",
        WatchParams,
        6000,
        72000,
        phases=("dragon",),
        milestones=("dragon.first_perch",),
        dimension=Dimension.END,
    ),
    _watch,
)


# --- endgame.perch_melee ------------------------------------------------------------------------------------------


class MeleeParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_swings: int | None = Field(None, ge=1, le=20)
    wait_for_perch_ticks: int | None = Field(None, ge=0, le=72000)


async def _melee(run: EndgameRun, p: MeleeParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    axe = await first_owned(run, AXES)
    if axe is None:
        raise SkillFailure("endgame.missing_items", "no axe for the perch")
    await ensure_hitboxes(run)
    plan = melee_hits_until_takeoff(run.efacts.axe_damage, run.efacts.takeoff_damage)
    max_swings = p.max_swings or plan
    run.data["planned_swings"] = plan
    waited = 0
    wait_limit = p.wait_for_perch_ticks if p.wait_for_perch_ticks is not None else cfg.perch_wait_ticks
    dr = await read_dragon(run)
    if not dr.perched:
        await return_to_watch(run)
        dr = await read_dragon(run)
    while not dr.perched:
        if dr.mode is DragonMode.DYING or dr.mode is DragonMode.DEAD:
            run.add_evidence([dr.snap.evidence(ObsChannel.BOSSBAR, EvidenceKind.BOSSBAR, "dragon dying")])
            return run.succeeded("the dragon is dying")
        if waited >= wait_limit:
            raise SkillFailure("endgame.not_perched", f"no perch within {waited} ticks", partial=bool(run.evidence))
        await step_out_of_breath(run)
        await run.mc.wait(10)
        waited += 10
        dr = await read_dragon(run, look=True)
    cleared, why = crystals_cleared_verified(run, dr.snap)
    if not cleared:
        raise SkillFailure("endgame.crystals_alive", f"{why}: the dragon would heal", partial=bool(run.evidence))
    start_frac = dr.fraction
    swings = 0
    landed = 0
    misses = 0
    idle = 0
    escapes = EscapeCounter(run, "the perch")
    last_hp = (await run.snap(HUD)).health
    while swings < max_swings + 4 and idle < 60:
        moved = await step_out_of_breath(run)
        escapes.note(moved)
        s = await run.snap(HUD)
        # health first: an escape that failed (walled in) or a hit must never skip the retreat
        if s.health is not None and s.health <= cfg.retreat_health_hp:
            hp = await retreat_and_eat(run)
            await return_to_watch(run)
            if hp is None or hp < cfg.resume_health_hp:
                raise SkillFailure("endgame.low_health", f"health {hp}: retreated to eat", partial=bool(run.evidence))
            last_hp = hp
            continue
        if moved is not None:
            last_hp = s.health
            continue  # out of the cloud (or still trying): read the dragon again before a swing
        if s.health is not None and last_hp is not None and s.health < last_hp - 0.5:
            hd = detection_position(run, dr.snap, dr.head) if dr.head is not None else None
            escapes.note(await escape_unseen_breath(run, hd))
            last_hp = (await run.snap(HUD)).health
            continue
        last_hp = s.health
        dr = await read_dragon(run)
        if dr.mode is DragonMode.DYING or dr.mode is DragonMode.DEAD or not dr.perched:
            break
        target = dr.head or dr.body
        if target is None:
            misses += 1
            if misses > 6:
                break
            continue
        head = detection_position(run, dr.snap, dr.head) if dr.head is not None else None
        body = detection_position(run, dr.snap, dr.body) if dr.body is not None else None
        s, pos = await position(run)
        eye = run.mc.eye(pos)
        reach = run.efacts.entity_reach
        if head is not None and eye.distance(head) > reach - 0.3:
            if body is None:
                body = Vec3(run.efacts.exit_center_xz[0], head.y, run.efacts.exit_center_xz[1])
            stances = melee_stances(head, body, cfg.melee_stance_side_blocks, cfg.melee_stance_back_blocks)
            clouds = _breath_clouds(run, dr.snap)
            free = [st for st in stances if all(math.hypot(st[0] - c.x, st[1] - c.z) > r + cfg.breath_margin_blocks for c, r in clouds)]
            log.debug("melee: head %s body %s stances %s clouds %s free %s", head, body, stances, clouds, free)
            if not free:
                # breath covers both sides of the head: wait outside it for the cloud to end
                await run.mc.wait(10)
                idle += 1
                continue
            free.sort(key=lambda st: math.hypot(st[0] - pos.x, st[1] - pos.z))
            r = run.keep(await run.m.move.walk_to(Vec3(free[0][0], pos.y, free[0][1]), 0.4, allow_jump=False))
            log.debug("melee: walk to stance %s -> %s %s", free[0], r.reason, r.detail)
            if not r.ok:
                misses += 1
                if misses > 6:
                    break
            continue
        if dr.head is None and dr.body is not None and HITBOX_TAG not in dr.body.tags:
            # the head hitbox shows only with F3+B: turn it on (once per run: it is a toggle)
            # rather than hit the body (a quarter damage); the press counts as a miss
            await press_hitboxes_once(run)
            misses += 1
            if misses > 6:
                break
            continue
        before = dr.fraction
        _aim_event(run, dr.snap, AimTarget.DRAGON_HEAD)

        hp_at_swing = last_hp

        def under_breath(snap: Snapshot) -> bool:
            if snap.health is not None and hp_at_swing is not None and snap.health < hp_at_swing - 0.5:
                return True  # hurt while winding up: a cloud (maybe out of view) reached the feet
            p0 = snap.position
            return p0 is not None and any(math.hypot(p0.x - c.x, p0.z - c.z) <= r + cfg.breath_margin_blocks for c, r in _breath_clouds(run, snap))

        if not await strike(run, target, axe=axe, abort=under_breath):
            misses += 1
            if misses > 6:
                break
            continue
        swings += 1
        await run.mc.wait(2)
        s2 = await run.snap(ObsChannel.BOSSBAR)
        boss = s2.value(ObsChannel.BOSSBAR)
        after = boss.fraction if boss is not None else None
        run.emit(PerchSwing, fraction_before=before, fraction_after=after)
        if before is not None and after is not None and after < before - 1e-6:
            landed += 1
            run.add_evidence([s2.evidence(ObsChannel.BOSSBAR, EvidenceKind.BOSSBAR, f"dragon health {before:.3f} -> {after:.3f}", before=before, after=after)])
        if landed >= max_swings:
            break
    _aim_event(run, await run.snap(ObsChannel.DETECTIONS), AimTarget.NONE)
    end = await read_dragon(run, look=False)
    run.data.update({"swings": swings, "landed": landed, "fraction_start": start_frac, "fraction_end": end.fraction, "dying": end.mode in (DragonMode.DYING, DragonMode.DEAD)})
    if landed == 0:
        if swings == 0 and end.mode is not DragonMode.PERCHED:
            raise SkillFailure("endgame.perch_ended", "the perch ended before a swing", partial=bool(run.evidence))
        raise SkillFailure("endgame.no_damage", f"{swings} swings without a boss-bar drop", partial=bool(run.evidence))
    if end.mode in (DragonMode.DYING, DragonMode.DEAD):
        return run.succeeded(f"{landed} hits landed; the dragon is dying")
    return run.succeeded(f"{landed} of {swings} swings landed ({start_frac} -> {end.fraction})")


PERCH_MELEE = EndgameSkill(
    endgame_spec(
        NAME_MELEE,
        "Perched dragon: about five full-cooldown axe swings to the head from beside it; never jump; step out of breath",
        MeleeParams,
        2400,
        12000,
        tags=("attack_dragon", "melee", "combat"),
        risk=RiskClass.MEDIUM,
        phases=("dragon",),
        milestones=(),  # a landed perch is not the kill: dragon.killed is credited by exit_portal
        dimension=Dimension.END,
    ),
    _melee,
)


# --- endgame.perch_bed --------------------------------------------------------------------------------------------


class BedParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bed: str | None = None


async def _empty_hand(run: EndgameRun) -> bool:
    s = await run.snap(HUD)
    hb = s.hotbar
    if hb is None:
        return False
    for i, sl in enumerate(hb):
        if sl.stack is None and sl.state.value == "empty":
            await run.mc.ensure_running()
            await run.ctx.body.select_slot(i)
            s = await run.snap(HUD)
            return s.selected_slot == i
    return False


async def verify_cover(run: EndgameRun, pillow: BlockPos) -> tuple[bool, str | None, Snapshot]:
    """Look from the eye at the pillow's centre: the first block on that line must be the
    shield block (fact ``bed.blast_shield_block``)."""
    s, pos = await position(run)
    await run.m.aim.look_at_point(Vec3(pillow.x + 0.5, pillow.y + 0.3, pillow.z + 0.5))
    s = await run.snap(F3)
    tb, tid = s.targeted_block, s.targeted_block_id
    ok = tid == run.efacts.bed_shield_block and tb is not None and tb != pillow
    return ok, tid, s


async def _bed_layout(run: EndgameRun, here: BlockPos, h: Heading) -> tuple[list[BlockPos], BlockPos, BlockPos, BlockPos] | None:
    """Cells of the shielded bed toward the dragon's head ``h``: two obsidian shields in a row,
    then the pillow; the foot beside the pillow, and the stand from which the bed is placed
    (beyond the foot, so the bed lies across the line). From ``here`` the eye-to-pillow line
    passes through a shield while the eye-to-foot line clears them. Every cell must be open on
    solid ground; either side of the line is tried. Returns (shields, pillow, foot, stand)."""
    shields = [h.step(here, 1), h.step(here, 2)]
    pillow = h.step(here, 3)
    for side in (h.right, h.left):
        foot = side.step(pillow)
        stand = side.step(foot)
        ok = True
        for cell in (*shields, pillow, foot, stand, stand.offset(0, 1, 0)):
            pr = await run.m.blocks.probe(cell)
            if pr.state is not CellState.EMPTY:
                ok = False
                break
        if not ok:
            continue
        for cell in (*shields, pillow, foot, stand):
            fl = await run.m.blocks.probe(cell.offset(0, -1, 0))
            if fl.state is not CellState.SOLID:
                ok = False
                break
        if ok:
            return shields, pillow, foot, stand
    return None


async def _build_bed(run: EndgameRun, stance: BlockPos, lay: tuple[list[BlockPos], BlockPos, BlockPos, BlockPos], bed: str) -> tuple[list[BlockPos], BlockPos, BlockPos] | None:
    """Place the bed across the line (from its side stand) and the two shields (far one first),
    then return to ``stance``. ``None`` when a placement was refused; a bed already placed is
    then left (it is only ever clicked behind a verified shield)."""
    shields, pillow, foot, side_stand = lay
    if not await _walk_cell(run, side_stand):
        return None
    r = run.keep(await run.m.blocks.place_on(BlockFace(foot.offset(0, -1, 0), Face.UP), bed, allow_bed=True))
    if not r.ok:
        run.note(f"bed not placed at {foot} ({r.reason})")
        await _walk_cell(run, stance)
        return None
    if not await _walk_cell(run, stance):
        return None
    for cell in reversed(shields):  # the far one first: the near one would hide its floor
        r = run.keep(await run.m.blocks.place_on(BlockFace(cell.offset(0, -1, 0), Face.UP), OBSIDIAN))
        if not r.ok:
            run.note(f"obsidian not placed at {cell} ({r.reason})")
            return None
    return shields, pillow, foot


async def _walk_cell(run: EndgameRun, cell: BlockPos) -> bool:
    """Walk (sneaking) onto the middle of ``cell`` for the bed set-up; True when the feet are in
    it. The bed is optional: the first hit during the set-up (a breath cloud on the way)
    abandons it (``endgame.breath_blocked``) after stepping out of the cloud."""
    s, pos = await position(run)
    if feet_block(pos).x == cell.x and feet_block(pos).z == cell.z:
        return True
    r = run.keep(await run.m.move.walk_to(Vec3(cell.x + 0.5, pos.y, cell.z + 0.5), 0.3, sneak=True))
    if r.reason == "core.death":
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    if r.reason == "motor.took_damage":
        if await step_out_of_breath(run) is None:
            await escape_unseen_breath(run, None)
        raise SkillFailure("endgame.breath_blocked", f"hit during the bed set-up ({r.detail}); the optional bed is abandoned", partial=bool(run.evidence))
    s, pos = await position(run)
    return feet_block(pos).x == cell.x and feet_block(pos).z == cell.z


async def _perch_bed(run: EndgameRun, p: BedParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    s = await run.snap(HUD)
    if s.health is None or s.health < cfg.bed_min_health_hp:
        raise SkillFailure("endgame.low_health", f"health {s.health} below {cfg.bed_min_health_hp:g} for a bed")
    await ensure_hitboxes(run)
    dr = await read_dragon(run)
    if not dr.perched:
        raise SkillFailure("endgame.not_perched", "the bed is used only on a perched dragon")
    cleared, why = crystals_cleared_verified(run, dr.snap)
    if not cleared:
        raise SkillFailure("endgame.crystals_alive", f"{why}: no bed while a crystal may stand")
    if dr.head is None and dr.body is not None and HITBOX_TAG not in dr.body.tags and await press_hitboxes_once(run):
        # the head hitbox shows only with F3+B (pressed at most once per run: it is a toggle)
        dr = await read_dragon(run, look=False)
    counts = await inventory_counts(run)
    bed = p.bed or next((k for k in counts if is_bed(k)), None)
    if bed is None or counts.get(bed, 0) <= 0:
        raise SkillFailure("endgame.missing_items", "no bed")
    if counts.get(OBSIDIAN, 0) < BED_SHIELD_BLOCKS:
        raise SkillFailure("endgame.missing_items", f"fewer than {BED_SHIELD_BLOCKS} obsidian for the bed shield")
    s, pos = await position(run)
    here = feet_block(pos)
    head = detection_position(run, dr.snap, dr.head) if dr.head is not None else None
    if head is None:
        raise SkillFailure("endgame.dragon_unseen", "the head hitbox is not in view (F3+B)")
    h = Heading.from_yaw(bearing_to(pos.x, pos.z, head.x, head.z))
    # the layout is tried from here and from up to two cells farther back: a block cannot go
    # where the dragon's (or a cloud's) box is, and the set-up must not stand in a cloud
    placed: tuple[list[BlockPos], BlockPos, BlockPos] | None = None
    for back in range(3):
        stance = h.opposite.step(here, back)
        if back and not await _walk_cell(run, stance):
            continue
        lay = await _bed_layout(run, stance, h)
        if lay is None:
            continue
        placed = await _build_bed(run, stance, lay, bed)
        if placed is not None:
            here = stance
            break
    if placed is None:
        raise SkillFailure("endgame.bed_cover_unverified", "the shield and the bed could not be set up toward the head", partial=bool(run.evidence))
    shields, pillow, foot = placed
    shield = shields[0]
    ok, tid, snap = await verify_cover(run, pillow)
    run.emit(BedCoverRead, block_id=tid or "unknown", between_player_and_pillow=ok, pillow=(pillow.x, pillow.y, pillow.z), cover=(shield.x, shield.y, shield.z), provenance=snap.reading(F3).provenance.value)
    if not ok:
        run.emit(BedCoverCleared)
        raise SkillFailure("endgame.bed_cover_unverified", f"{tid} on the line to the pillow, not {run.efacts.bed_shield_block}", partial=bool(run.evidence))
    run.add_evidence([snap.f3_evidence(f"shield {tid} between the eye and the pillow at {pillow}")])
    dr = await read_dragon(run, look=False)
    if not dr.perched:
        run.emit(BedCoverCleared)
        raise SkillFailure("endgame.not_perched", "the dragon took off before the bed", partial=True)
    before = dr.fraction
    if not await _empty_hand(run):
        run.emit(BedCoverCleared)
        raise SkillFailure("endgame.bed_not_exploded", "no empty hotbar slot to click the bed with", partial=True)
    # an empty hand uses the bed whether sneaking or not; standing, the eye sees the foot over
    # the shields (a sneaking eye would be under their line)
    await run.m.aim.look_at_point(Vec3(foot.x + 0.5, foot.y + 0.45, foot.z + 0.5))
    s = await run.snap(F3)
    if s.targeted_block != foot or s.targeted_block_id is None or not is_bed(s.targeted_block_id):
        run.emit(BedCoverCleared)
        raise SkillFailure("endgame.bed_not_exploded", f"the bed foot is not targeted ({s.targeted_block_id})", partial=True)
    r = await run.m.items.use(1, allow_bed=True)
    run.keep(r)
    await run.mc.wait(4)
    run.emit(BedCoverCleared)
    s = await run.snap(F3, ObsChannel.BOSSBAR, HUD)
    gone = s.targeted_block_id is None or not is_bed(s.targeted_block_id or "")
    boss = s.value(ObsChannel.BOSSBAR)
    after = boss.fraction if boss is not None else None
    run.data.update({"fraction_before": before, "fraction_after": after, "health_after": s.health})
    if not gone:
        raise SkillFailure("endgame.bed_not_exploded", "the bed is still there", partial=True)
    run.add_evidence([s.f3_evidence("bed gone after the click"), s.evidence(ObsChannel.BOSSBAR, EvidenceKind.BOSSBAR, f"dragon {before} -> {after}", before=before, after=after)])
    return run.succeeded(f"shielded bed detonated (dragon {before} -> {after})")


PERCH_BED = EndgameSkill(
    endgame_spec(
        NAME_BED,
        "Optional perch bed: only with obsidian verified between player and pillow, crystals at 0 and the dragon perched",
        BedParams,
        600,
        2400,
        tags=("uses_bed", "attack_dragon", "combat"),
        risk=RiskClass.HIGH,
        phases=("dragon",),
        dimension=Dimension.END,
    ),
    _perch_bed,
)


# --- endgame.exit_portal --------------------------------------------------------------------------------------------


class ExitParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_wait_ticks: int | None = Field(None, ge=40, le=12000)


def exit_portal_blocks(snap: Snapshot) -> list[Detection]:
    """Exit-portal block detections (exact class: ``end_portal_frame`` is not a portal block)."""
    return [d for d in snap.detections or () if d.cls == EXIT_PORTAL_CLS]


async def _look_into_bowl(run: EndgameRun) -> Snapshot:
    """Look down into the fountain from where the player stands."""
    s, pos = await position(run)
    cx, cz = run.efacts.exit_center_xz
    yaw = bearing_to(pos.x, pos.z, cx, cz)
    dist = math.hypot(pos.x - cx, pos.z - cz)
    await run.m.aim.look_to(Facing(yaw, max(30.0, math.degrees(math.atan2(2.0, max(dist, 0.5))))), tol_deg=4.0, stepping=False)
    return await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)


async def death_evidence(run: EndgameRun, dr: DragonRead) -> str | None:
    """Positive evidence that the dragon is dying or dead, else ``None`` (never assumed): a
    ``dying`` tag or the boss bar at zero, a dying dragon recorded earlier this run, the death
    subtitle, or exit-portal blocks in the fountain (they appear only after the death)."""
    if dr.mode in (DragonMode.DYING, DragonMode.DEAD):
        return f"dragon {dr.mode.value}"
    if dr.fraction is not None and dr.fraction <= 0.0:
        return "boss bar at zero"
    if dr.mode is not None or dr.fraction is not None:
        return None  # seen alive
    if memory_for(run).dragon_dying_tick is not None:
        return f"seen dying at tick {memory_for(run).dragon_dying_tick}"
    if dr.snap.subtitle(DEATH_SUBTITLE) is not None:
        return "death subtitle"
    s = await _look_into_bowl(run)
    if exit_portal_blocks(s) or s.subtitle(PORTAL_SUBTITLE) is not None:
        return "exit portal blocks in the fountain"
    return None


async def _exit_portal(run: EndgameRun, p: ExitParams) -> Outcome:
    cfg = run.ecfg
    s = await run.snap(ObsChannel.SCREEN)
    if s.screen_type is ScreenType.CREDITS:
        run.add_evidence([s.screen_evidence("credits rolling")])
        return run.succeeded("the credits are already rolling")
    await require_dimension(run, Dimension.END)
    dr = await read_dragon(run)
    why = await death_evidence(run, dr)
    if why is None:
        if dr.mode is not None or dr.fraction is not None:
            raise SkillFailure("endgame.dragon_alive", f"dragon mode {dr.mode}, boss bar {dr.fraction}")
        raise SkillFailure("endgame.dragon_state_unknown", "dragon unseen and boss bar unread: no evidence of its death")
    run.note(f"dragon death: {why}")
    limit = p.max_wait_ticks or (run.efacts.death_animation_ticks + cfg.exit_wait_ticks)
    cx, cz = run.efacts.exit_center_xz
    waited = 0
    seen = False
    while waited <= limit:
        s, pos = await position(run, ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)
        if waited >= run.efacts.death_animation_ticks and math.hypot(pos.x - cx, pos.z - cz) > run.efacts.exit_bowl_radius + 4.0:
            # the animation is over (the dragon is dead: jumping near it is harmless): look
            # into the bowl from its rim
            ang = bearing_to(cx, cz, pos.x, pos.z)
            tx, tz = point_along(cx, cz, ang, run.efacts.exit_bowl_radius + 2.5)
            run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 1.0, allow_jump=True))
        s = await _look_into_bowl(run)
        if exit_portal_blocks(s) or s.subtitle(PORTAL_SUBTITLE) is not None:
            seen = True
            break
        await run.mc.wait(20)
        waited += 20
    if not seen:
        raise SkillFailure("endgame.exit_portal_unseen", f"no exit portal blocks after {waited} ticks", partial=bool(run.evidence))
    run.add_evidence([s.detection_evidence("exit portal blocks in the fountain") or s.f3_evidence("exit portal")])
    bowl = run.efacts.exit_bowl_radius
    for attempt in range(6):
        s, pos = await position(run)
        ang = bearing_to(cx, cz, pos.x, pos.z) + 37.0 * attempt
        tx, tz = point_along(cx + 0.5, cz + 0.5, ang, max(1.5, bowl / 2.0))
        run.keep(await run.m.move.walk_to(Vec3(tx, pos.y, tz), 0.4, allow_jump=True, allow_drop=True, sneak=False))
        for _ in range(10):
            s = await run.snap(ObsChannel.SCREEN)
            if s.screen_type is ScreenType.CREDITS:
                run.add_evidence([s.screen_evidence("credits rolling")])
                run.emit(ExitPortalEntered, credits_seen=True)
                return run.succeeded("entered the exit portal; the credits are rolling")
            await run.mc.wait(4)
    run.emit(ExitPortalEntered, credits_seen=False)
    raise SkillFailure("endgame.credits_unseen", "walked into the fountain without the credits starting", partial=bool(run.evidence))


EXIT_PORTAL = EndgameSkill(
    endgame_spec(
        NAME_EXIT,
        "After the 200-tick death animation, walk into the exit portal; the credits are the evidence",
        ExitParams,
        1200,
        6000,
        tags=("enter_fountain", "unsneaked_move_near_edge"),
        phases=("dragon",),
        # the credits are the proof of both: the dragon is dead and its portal was entered
        milestones=("dragon.killed", "dragon.exit_portal_entered"),
    ),
    _exit_portal,
)

__all__ = [
    "BACK_OFF_BLOCKS",
    "DragonRead",
    "EscapeCounter",
    "crystals_cleared_verified",
    "death_evidence",
    "escape_unseen_breath",
    "exit_portal_blocks",
    "watch_spot_ok",
    "EXIT_PORTAL",
    "FIRST_PERCH_WATCH",
    "PERCH_BED",
    "PERCH_MELEE",
    "crystals_in_view",
    "read_dragon",
    "retreat_and_eat",
    "step_out_of_breath",
    "verify_cover",
]
