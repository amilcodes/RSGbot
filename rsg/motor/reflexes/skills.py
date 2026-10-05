"""The ``reflex.*`` skills named in ``rsg/core/data/alarms.yaml``.

In the realtime tier the supervisor's AlarmWatchdog runs these under a REFLEX-priority body
lease (preempting the running skill); in the pause tier the alarm pauses instead and the
same skills are offered as deliberate options. They are short scripted responses that read
the threat from perception, act, and report what perception saw afterwards:

    reflex.retreat_and_eat          health drop / low health: back away from the nearest
                                    hostile, then eat (golden apple first on this path)
    reflex.creeper_evade            hiss subtitle: walk directly away to the fuse-cancel
                                    distance; shield toward it when cornered
    reflex.break_line_of_sight      blaze / ghast shooting: wall off toward the shooter,
                                    else back away out of its view
    reflex.lava_ledge_guard         lava within the margin: stop, sneak, step away from it
    reflex.extinguish               on fire: water at the feet (Overworld/End, picked up
                                    again), else fire resistance, else step off the fire
    reflex.water_bucket_save        uncontrolled fall: water on the landing block in time
    reflex.breath_avoidance         low air: swim up; dragon breath: leave the cloud
    reflex.enderman_water_or_roof   provoked enderman: look down, water at the feet, or a
                                    roof block so the space is 2 high

Numbers come from facts (creeper fuse and cancel distance, use durations, block reach and
eye height for the water-bucket window, max air, dragon-breath cloud radius, the wall-block
list) and the risk policy in force (retreat distances, margins); controller tuning (watch
windows, extra gaps) comes from :class:`~rsg.motor.context.MotorConfig`.

Moving away from a threat (:func:`retreat`) never moves blind: each candidate heading is
assessed from the snapshot taken *after* turning to it with the camera pitched down (the
walk pitch, steeper in the End), so lava, voids and drops behind the player are seen before
the first step; the first chunk after a turn is sneaked; an unknown hazard channel means
sneaking throughout.
"""

from __future__ import annotations

import math
from typing import Awaitable, Callable

from rsg.core.body import KeyState
from rsg.core.evidence import EvidenceKind
from rsg.core.items import SlotState
from rsg.core.observation import Detection, ObsChannel, SubtitleDirection
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.core.units import Dimension, Facing, Vec3, seconds_to_ticks, wrap_degrees, yaw_to

from rsg.core.errors import NotConfigured

from ..context import F3, HUD, MotorAbort, MotorContext, fail, run_primitive
from ..geometry import BlockFace, Face, Heading, feet_block
from ..primitives import items
from ..primitives.aim import look_to
from ..primitives.blocks import guard_use_target, lava_near, place_on
from ..primitives.move import HazardAssessment, _face_heading, _walk_pitch, assess_hazards
from ..result import MotorResult
from ..sense import Snapshot, keep
from ..stepping import Stepper

HAZARDS = ObsChannel.HAZARDS

HOSTILE_PREFIXES: tuple[str, ...] = (
    "entity.minecraft.zombie",
    "entity.minecraft.husk",
    "entity.minecraft.drowned",
    "entity.minecraft.skeleton",
    "entity.minecraft.stray",
    "entity.minecraft.spider",
    "entity.minecraft.cave_spider",
    "entity.minecraft.creeper",
    "entity.minecraft.witch",
    "entity.minecraft.blaze",
    "entity.minecraft.wither_skeleton",
    "entity.minecraft.ghast",
    "entity.minecraft.magma_cube",
    "entity.minecraft.slime",
    "entity.minecraft.hoglin",
    "entity.minecraft.silverfish",
    "entity.minecraft.phantom",
    "entity.minecraft.pillager",
    "entity.minecraft.vindicator",
)
"""Detection classes treated as threats (aggro-tagged piglins, zombified piglins and endermen too)."""

AGGRO_PREFIXES: tuple[str, ...] = ("entity.minecraft.piglin", "entity.minecraft.zombified_piglin", "entity.minecraft.enderman")
SHOOTER_PREFIXES: tuple[str, ...] = ("entity.minecraft.blaze", "entity.minecraft.ghast", "entity.minecraft.small_fireball", "entity.minecraft.fireball")
BREATH_PREFIX = "hazard.dragon_breath"
CREEPER = "entity.minecraft.creeper"
CREEPER_HISS = "subtitles.entity.creeper.primed"
WATER_BUCKET = "minecraft:water_bucket"
BUCKET = "minecraft:bucket"
FIRE_RES = "fire_resistance"
SHIELD = "minecraft:shield"


def _is_threat(d: Detection) -> bool:
    if any(d.cls.startswith(p) for p in HOSTILE_PREFIXES):
        return True
    return any(d.cls.startswith(p) for p in AGGRO_PREFIXES) and "aggro" in d.tags


def nearest(dets: list[Detection]) -> Detection | None:
    with_d = [d for d in dets if d.distance_est is not None]
    if with_d:
        return min(with_d, key=lambda d: d.distance_est)  # type: ignore[arg-type,return-value]
    return dets[0] if dets else None


def bearing_of(snap: Snapshot, d: Detection) -> float | None:
    if d.world_yaw is not None:
        return d.world_yaw
    if d.yaw_offset_deg is not None and snap.facing is not None:
        return wrap_degrees(snap.facing.yaw + d.yaw_offset_deg)
    return None


def away_from_subtitle(snap: Snapshot, direction: SubtitleDirection) -> float | None:
    """Heading away from a sound by its subtitle arrow (left arrow -> the sound is to the left)."""
    f = snap.facing
    if f is None:
        return None
    if direction is SubtitleDirection.LEFT:
        return wrap_degrees(f.yaw + 90.0)
    if direction is SubtitleDirection.RIGHT:
        return wrap_degrees(f.yaw - 90.0)
    return wrap_degrees(f.yaw + 180.0)


def _blocked(hz: HazardAssessment) -> bool:
    return bool(hz.lava_ahead) or hz.void_ahead is not None or hz.drop_ahead is not None


async def retreat(mc: MotorContext, away_yaw: float, ticks: int, *, until: Callable[[Snapshot], bool] | None = None) -> tuple[Snapshot, float]:
    """Move along the safest heading near ``away_yaw`` (no lava, void or deep drop ahead) for up
    to ``ticks`` ticks or until ``until(snapshot)``. Returns (last snapshot, horizontal
    distance moved).

    Each candidate heading (``away_yaw`` and +-45, +-90 degrees) is first screened on the
    current snapshot, then the camera turns to it at the walk pitch (steeper in the End) and
    the heading is assessed *again* on a fresh capture: lava or an edge behind the camera
    becomes visible only after the turn. A heading that now shows a hazard is dropped and
    the next is tried; with none left the reflex fails ``reflex.no_escape`` rather than move.
    The first chunk after a turn is sneaked; near edges, or with the hazard channel unknown,
    every chunk is.
    """
    s = await mc.snap(F3, HAZARDS)
    start = s.position
    if start is None:
        raise fail("motor.f3_unreadable", "position unknown")
    pos = start
    left = ticks
    chunk = max(1, mc.config.walk_chunk_ticks)
    current: float | None = None  # the heading the camera is verified to face (post-turn assessment done)
    while left > 0:
        if until is not None and until(s):
            break
        heading: float | None = None
        hz: HazardAssessment | None = None
        turned = False
        for off in (0.0, 45.0, -45.0, 90.0, -90.0):
            yaw = wrap_degrees(away_yaw + off)
            if current is not None and abs(wrap_degrees(yaw - current)) < 1e-6:
                hz = assess_hazards(mc, s, pos, yaw)  # already facing it: the snapshot is current
                if _blocked(hz):
                    continue
                heading = yaw
                break
            if _blocked(assess_hazards(mc, s, pos, yaw)):
                continue  # visible from here already
            s = await _face_heading(mc, s, yaw, _walk_pitch(mc, s, None), need=(F3, HAZARDS))
            if s.position is None:
                raise fail("motor.f3_unreadable", "position unknown while turning to retreat")
            pos = s.position
            hz = assess_hazards(mc, s, pos, yaw)
            if _blocked(hz):
                current = None
                continue
            heading, current, turned = yaw, yaw, True
            break
        if heading is None or hz is None:
            raise fail("reflex.no_escape", "every heading leads to lava, void or a drop", evidence=keep([s.f3_evidence("cornered"), s.evidence(HAZARDS, EvidenceKind.READING, "hazards around the player")]))
        sneak = turned or hz.near_edge
        n = min(chunk, left)
        await mc.move(KeyState(forward=True, sneak=sneak), n)
        left -= n
        s = await mc.snap(F3, HAZARDS)
        if s.position is None:
            raise fail("motor.f3_unreadable", "position unknown while retreating")
        if s.dead:
            raise fail("core.death", "died while retreating")
        pos = s.position
    return s, math.hypot(pos.x - start.x, pos.z - start.z)


def estimate_position(mc: MotorContext, snap: Snapshot, d: Detection) -> Vec3 | None:
    """World position of a detection from the eye, its bearing, pitch offset and distance."""
    pos, f = snap.position, snap.facing
    if pos is None or f is None or d.distance_est is None:
        return None
    yaw = bearing_of(snap, d)
    if yaw is None:
        return None
    pitch = f.pitch + (d.pitch_offset_deg or 0.0)
    eye = mc.eye(pos)
    dv = Facing(yaw, pitch).direction()
    return Vec3(eye.x + dv.x * d.distance_est, eye.y + dv.y * d.distance_est, eye.z + dv.z * d.distance_est)


def horizontal_gap(feet: Vec3, point: Vec3) -> float:
    return math.hypot(point.x - feet.x, point.z - feet.z)


def cell_gap(feet: Vec3, point: Vec3) -> float:
    """Horizontal gap from the feet to the block cell containing ``point``."""
    cx, cz = math.floor(point.x), math.floor(point.z)
    gx = max(cx - feet.x, 0.0, feet.x - (cx + 1))
    gz = max(cz - feet.z, 0.0, feet.z - (cz + 1))
    return math.hypot(gx, gz)


async def retreat_from(mc: MotorContext, points: list[Vec3], min_gap: float, ticks: int, *, gap: Callable[[Vec3, Vec3], float] = horizontal_gap) -> tuple[Snapshot, float]:
    """Retreat (dead reckoning on F3) until every remembered threat point is ``min_gap`` away.

    Threats behind the player are out of view, so the stop condition uses their remembered
    positions, not the (now empty) perception channel.
    """
    s = await mc.snap(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    cx = sum(p.x for p in points) / len(points)
    cz = sum(p.z for p in points) / len(points)
    if abs(cx - pos.x) < 1e-6 and abs(cz - pos.z) < 1e-6:
        away = wrap_degrees((s.facing.yaw if s.facing else 0.0) + 180.0)
    else:
        away = wrap_degrees(yaw_to(Vec3(cx, pos.y, cz), pos))

    def far(snap: Snapshot) -> bool:
        fp = snap.position
        return fp is not None and all(gap(fp, p) >= min_gap for p in points)

    return await retreat(mc, away, ticks, until=far)


async def look_back(mc: MotorContext, point: Vec3, pitch: float | None = None) -> Snapshot:
    """Face a remembered threat position again so perception can confirm the distance."""
    s = await mc.snap(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    if horizontal_gap(pos, point) > 1e-6:
        yaw = yaw_to(pos, point)
        p = pitch if pitch is not None else max(-60.0, min(60.0, -math.degrees(math.atan2(point.y - mc.eye(pos).y, horizontal_gap(pos, point)))))
        await look_to(mc, Facing(yaw, p), tol_deg=3.0, stepping=False, max_steps=4)
    return await mc.snap(F3)


class Reflex:
    """A reflex skill: realtime-safe, short budget, safe idle = stand still sneaking."""

    def __init__(self, name: str, summary: str, body: Callable[[MotorContext], Awaitable[MotorResult]], *, tags: tuple[str, ...] = (), budget: int = 200, max_budget: int = 600) -> None:
        self.spec = SkillSpec(
            name=name,
            summary=summary,
            default_tick_budget=budget,
            max_tick_budget=max_budget,
            gate_tags=tags,
            risk=RiskClass.LOW,
            realtime_safe_idle=True,
        )
        self._body = body

    async def run(self, ctx: SkillContext) -> Outcome:
        mc = MotorContext(ctx)
        return (await run_primitive(self._body(mc))).to_outcome(ctx.call)

    async def safe_idle(self, ctx: SkillContext) -> None:
        if not ctx.body.lease_active or ctx.clock.paused:
            return
        await ctx.body.release_all()
        await ctx.body.set_keys(KeyState(sneak=True))


# --- reflex bodies ------------------------------------------------------------------------------------------------------


async def retreat_and_eat(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3, HUD)
    start_health = s.health
    evidence = []
    data: dict[str, object] = {}
    threats = [d for d in (s.detections or ()) if _is_threat(d)]
    t = nearest(threats)
    if t is not None:
        b = bearing_of(s, t)
        if b is not None:
            s, moved = await retreat(mc, wrap_degrees(b + 180.0), mc.config.reflex_retreat_ticks)
            data["retreated_blocks"] = round(moved, 2)
            if moved > 0.5:
                evidence.append(s.f3_evidence(f"backed {moved:.1f} blocks away from {t.cls}"))
    s = await mc.snap(F3, HUD)
    hud = s.hud
    if hud is not None and (hud.on_fire or hud.in_lava_overlay):
        # never report a retreat that ended burning (or in lava) as done; no eating in the fire
        raise fail("reflex.still_threatened", "on fire after the retreat", evidence=keep([s.hud_evidence("fire overlay after retreating")]), data=data)
    hurt_more = start_health is not None and s.health is not None and start_health - s.health >= mc.risk.alarm_health_drop_hp
    try:
        r = await items.eat(mc, allow_reserved=True)
        evidence.extend(r.evidence)
        data["eaten"] = r.data.get("eaten")
    except MotorAbort as abort:
        data["eat"] = abort.result.reason
    except NotConfigured as exc:  # no food facts loaded: the retreat still counts
        data["eat"] = f"not_configured: {exc.component}"
    if hurt_more:
        data["health"] = (start_health, s.health)
        return MotorResult.failure("reflex.still_threatened", f"health kept dropping while retreating ({start_health:g} -> {s.health:g})", evidence=keep(evidence + [s.hud_evidence("health after retreating", before=start_health, after=s.health)]), partial=True, data=data)
    if not evidence:
        return MotorResult.failure("reflex.no_threat" if t is None else "reflex.still_threatened", "nothing to retreat from and nothing eaten", data=data)
    return MotorResult.success(evidence, data=data)


async def creeper_evade(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3)
    fuse = mc.facts.creeper_fuse()
    safe = max(float(mc.risk.creeper_retreat_blocks), float(fuse["cancel_blocks"]))
    budget = seconds_to_ticks(float(fuse["fuse_s"])) * 3
    creeper = nearest(s.detections_of(CREEPER))
    hiss = s.subtitle(CREEPER_HISS)
    point = estimate_position(mc, s, creeper) if creeper is not None else None
    if point is None:
        if hiss is None and creeper is None:
            raise fail("reflex.no_threat", "no creeper visible and no hiss subtitle")
        away = away_from_subtitle(s, hiss.direction) if hiss is not None else None
        if away is None:
            raise fail("motor.f3_unreadable", "facing unknown")
        s, moved = await retreat(mc, away, budget)
        return MotorResult(ok=True, reason="core.ok", detail=f"backed {moved:.1f} blocks away from an unseen creeper (unverified)", data={"moved": moved})
    moved = 0.0
    for _ in range(3):
        try:
            # extra margin: the creeper keeps walking toward the player while unseen
            s, m = await retreat_from(mc, [point], safe + mc.config.creeper_unseen_margin_blocks, budget)
            moved += m
        except MotorAbort as abort:
            if abort.result.reason != "reflex.no_escape":
                raise
            break
        s = await look_back(mc, point, pitch=0.0)
        c = nearest(s.detections_of(CREEPER))
        if c is None:
            return MotorResult(ok=True, reason="core.ok", detail="creeper not visible after retreating (unverified)", data={"moved": moved})
        if c.distance_est is not None and c.distance_est >= safe:
            return MotorResult.success([s.detection_evidence(f"creeper at {c.distance_est:.1f} blocks (safe {safe:g})", after=c.distance_est)], data={"distance": c.distance_est, "moved": moved})
        point = estimate_position(mc, s, c) or point
    s = await mc.snap(F3, HUD)
    c = nearest(s.detections_of(CREEPER))
    if c is not None:
        return await _shield_toward(mc, s, c, fuse_ticks=seconds_to_ticks(float(fuse["fuse_s"])), moved=moved)
    raise fail("reflex.still_threatened", "could not get clear of the creeper", data={"moved": moved})


def _inert_hotbar_slot(mc: MotorContext, s: Snapshot) -> int | None:
    """A hotbar slot whose item has no use action of its own (a pickaxe, an ingot ...), or an
    empty slot: holding it, use falls through to the offhand shield."""
    hb = s.hotbar
    if hb is None:
        return None
    for i, sl in enumerate(hb):
        if sl.stack is not None and mc.facts.is_inert_use_item(sl.stack.item):
            return i
    for i, sl in enumerate(hb):
        if sl.state is SlotState.EMPTY:
            return i
    return None


async def _shield_toward(mc: MotorContext, s: Snapshot, c: Detection, *, fuse_ticks: int, moved: float) -> MotorResult:
    """Cornered: raise the offhand shield toward the creeper through the fuse.

    In 1.16.1 the main hand's use action comes first (a pearl is thrown, a bucket emptied,
    food eaten, a block placed), so the main hand is first switched to an item with no use
    action (or an empty slot), verified on the HUD; use is held while sneaking, which makes
    vanilla skip any targeted block's own use. No such slot, no unreadable HUD: fail.
    """
    off = s.offhand
    if off is None or off.stack is None or off.stack.item != SHIELD:
        raise fail("reflex.no_shield", "cornered without a shield in the offhand", data={"distance": c.distance_est, "moved": moved})
    if not s.slot_known():
        raise fail("motor.hud_unreadable", "the hotbar is unreadable; the main hand cannot be cleared for the shield")
    slot = _inert_hotbar_slot(mc, s)
    if slot is None:
        raise fail("reflex.no_shield", "every hotbar slot holds an item with its own use action; the shield would not rise", data={"moved": moved})
    if s.selected_slot != slot:
        await mc.ensure_running()
        await mc.body.select_slot(slot)
        s = await mc.snap(F3, HUD)
        if s.selected_slot != slot:
            raise fail("motor.select_failed", f"hotbar slot {slot} was not selected for the shield")
    held = s.held_item()
    if held is not None and not mc.facts.is_inert_use_item(held):
        raise fail("motor.select_failed", f"the main hand shows {held}, which has its own use action")
    b = bearing_of(s, c)
    if b is not None:
        await look_to(mc, Facing(b, 0.0), tol_deg=5.0, stepping=False, max_steps=4)
    async with mc.holding(mc.keys.model_copy(update={"sneak": True})):
        s = await mc.snap(F3, HUD)
        if held is None:
            guard_use_target(mc, s)  # an empty main hand does not cancel block use even when sneaking
        await mc.ensure_running()
        await mc.body.use(fuse_ticks + mc.facts.shield_raise_ticks + 2)
    return MotorResult(ok=True, reason="core.ok", detail="cornered: shield held toward the creeper through the fuse (unverified: the HUD has no blocking indicator)", data={"shielded": True, "moved": moved, "main_hand": held, "slot": slot})


def _shooters(s: Snapshot) -> list[Detection]:
    return [d for d in (s.detections or ()) if any(d.cls.startswith(p) for p in SHOOTER_PREFIXES)]


async def break_line_of_sight(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3, HUD)
    shooter = nearest(_shooters(s))
    b = bearing_of(s, shooter) if shooter is not None else None
    if b is None:
        sub = s.subtitle("subtitles.entity.blaze.shoot") or s.subtitle("subtitles.entity.ghast.shoot")
        if sub is None:
            raise fail("reflex.no_threat", "no shooter visible or audible")
        away = away_from_subtitle(s, sub.direction)
        if away is None:
            raise fail("motor.f3_unreadable", "facing unknown")
        s, moved = await retreat(mc, away, mc.config.reflex_retreat_ticks)
        return MotorResult(ok=True, reason="core.ok", detail=f"backed {moved:.1f} blocks away from an unseen shooter", data={"moved": moved})
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    assert shooter is not None
    point = estimate_position(mc, s, shooter)
    here = feet_block(pos)
    h = Heading.from_yaw(b)
    wall_item = next((it for it in mc.facts.wall_blocks() if s.hotbar_index_of(it) is not None), None)
    placed = 0
    moved = 0.0
    if wall_item is not None:
        front = h.step(here)
        for support in (front.offset(0, -1, 0), front):
            try:
                r = await place_on(mc, BlockFace(support, Face.UP), wall_item, stepping=False)
            except MotorAbort:
                break
            if not r.ok:
                break
            placed += 1
    if placed < 2:
        # no wall: back away by dead reckoning on the shooter's remembered position (it is
        # behind the camera while retreating, so perception cannot be the stop condition)
        if point is not None:
            gap0 = horizontal_gap(pos, point)
            s, moved = await retreat_from(mc, [point], gap0 + mc.config.los_retreat_blocks, mc.config.reflex_retreat_ticks)
        else:
            s, moved = await retreat(mc, wrap_degrees(b + 180.0), mc.config.reflex_retreat_ticks)
    if point is not None:
        s = await look_back(mc, point)
    else:
        await look_to(mc, Facing(b, 0.0), tol_deg=10.0, stepping=False)
        s = await mc.snap(F3)
    if not _shooters(s) and s.detections is not None:
        ev = s.detection_evidence(f"no shooter visible toward bearing {b:.0f} (wall blocks placed: {placed}, moved {moved:.1f})")
        return MotorResult.success(keep([ev]), data={"wall_blocks": placed, "moved": moved})
    raise fail("reflex.still_threatened", "the shooter is still in view", data={"wall_blocks": placed, "moved": moved})


async def lava_ledge_guard(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3)
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    await mc.release()
    margin = mc.risk.lava_avoid_margin_blocks
    lava = lava_near(mc, s, pos, margin=margin + 1.0)
    if not lava:
        raise fail("reflex.no_threat", "no lava within the margin")
    s, moved = await retreat_from(mc, lava, margin + 0.5, mc.config.reflex_retreat_ticks, gap=cell_gap)
    cx = sum(p.x for p in lava) / len(lava)
    cz = sum(p.z for p in lava) / len(lava)
    s = await look_back(mc, Vec3(cx, min(p.y for p in lava), cz))
    feet = s.position
    if feet is not None and not lava_near(mc, s, feet) and all(cell_gap(feet, p) >= margin for p in lava):
        ev = s.evidence(ObsChannel.HAZARDS, EvidenceKind.READING, f"lava in view but beyond {margin:g} blocks after moving {moved:.1f}")
        return MotorResult.success(keep([ev, s.f3_evidence("clear of the lava margin")]), data={"moved": moved})
    raise fail("reflex.still_threatened", "lava still within the margin", data={"moved": moved})


async def _water_at_feet(mc: MotorContext) -> MotorResult:
    """Place water on the block under the feet (look straight down) and verify it from F3."""
    r = await items.select(mc, WATER_BUCKET)
    if not r.ok:
        return r
    f = (await mc.snap(F3)).facing
    await look_to(mc, Facing(f.yaw if f else 0.0, 90.0), tol_deg=2.0, stepping=False)
    await mc.ensure_running()
    await mc.body.use(1)
    await mc.wait(2)
    s = await mc.snap(F3)
    tf = s.targeted_fluid
    held = s.held_item()
    if (tf is not None and "water" in tf[1]) or held == BUCKET:
        return MotorResult.success(keep([s.f3_evidence(f"water at the feet ({tf[1] if tf else 'bucket emptied'})"), s.hud_evidence("water bucket emptied")]))
    raise fail("motor.use_unverified", "no water seen after emptying the bucket")


async def _pick_water_up(mc: MotorContext) -> None:
    s = await mc.snap(F3)
    if s.held_item() != BUCKET:
        return
    await mc.ensure_running()
    await mc.body.use(1)


async def extinguish(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3)
    hud = s.hud
    if hud is None or hud.on_fire is None:
        raise fail("motor.hud_unreadable", "fire overlay unknown")
    if not hud.on_fire:
        raise fail("reflex.no_threat", "not on fire")
    if s.dimension is not Dimension.NETHER and s.hotbar_index_of(WATER_BUCKET) is not None:
        await _water_at_feet(mc)
        await mc.wait(3)
        s = await mc.snap(F3)
        await _pick_water_up(mc)
        if s.hud is not None and s.hud.on_fire is False:
            return MotorResult.success(keep([s.hud_evidence("fire overlay gone after water at the feet", before=True, after=False)]), data={"method": "water"})
    potion = s.hotbar_index_of("minecraft:potion", FIRE_RES)
    if potion is not None:
        r = await items.select(mc, "minecraft:potion", variant=FIRE_RES)
        if r.ok:
            await mc.ensure_running()
            await mc.body.use(mc.facts.use_ticks("drink") + 2)
            s = await mc.snap(F3)
            effects = s.hud.effects if s.hud is not None else None
            if effects is not None and any(e.effect.endswith(FIRE_RES) for e in effects):
                return MotorResult.success(keep([s.hud_evidence("fire resistance active")]), data={"method": "potion"})
    f = s.facing
    s, moved = await retreat(mc, wrap_degrees((f.yaw if f else 0.0) + 180.0), mc.config.reflex_retreat_ticks // 2)
    for _ in range(mc.config.fire_wait_ticks // max(1, mc.config.walk_chunk_ticks)):
        if s.hud is not None and s.hud.on_fire is False:
            return MotorResult.success(keep([s.hud_evidence("fire overlay gone", before=True, after=False)]), data={"method": "step_off", "moved": moved})
        await mc.wait(mc.config.walk_chunk_ticks)
        s = await mc.snap(F3)
    raise fail("reflex.still_on_fire", "the fire overlay is still visible")


async def water_bucket_save(mc: MotorContext) -> MotorResult:
    """Water on the landing block during an uncontrolled fall.

    Looking straight down, the F3 targeted block is the landing block; water can be placed
    once its top is within reach of the eye: ``gap <= block_reach - eye_height`` (facts).
    Each tick is decided from a fresh F3 read; in the pause tier the fall is watched with
    move-pause-check (one tick, read, pause), so a fast fall cannot skip the window between
    two reads. When the gap jumps from above the window to below zero in one tick (too fast
    to reach) use is not pressed after landing.
    """
    s = await mc.snap(F3, HUD)
    if s.dimension is Dimension.NETHER:
        raise fail("reflex.water_evaporates", "water cannot be placed in the Nether")
    if s.hotbar_index_of(WATER_BUCKET) is None:
        raise fail("reflex.no_water", "no water bucket in the hotbar")
    start_health = s.health
    r = await items.select(mc, WATER_BUCKET)
    if not r.ok:
        return r
    f = (await mc.snap(F3)).facing
    await look_to(mc, Facing(f.yaw if f else 0.0, 90.0), tol_deg=3.0, stepping=False, max_steps=4)
    window = mc.facts.block_reach - mc.facts.eye_height
    placed = False
    landed = False
    too_late = False
    died = False
    prev_y: float | None = None
    dy_last = 0.0
    async with Stepper(mc) as st:
        for _ in range(mc.config.fall_watch_ticks):
            s = await st.step(lambda: mc.body.wait_ticks(1)) if prev_y is not None else await mc.snap(F3)
            if s.dead:
                died = True
                break
            pos = s.position
            if pos is None:
                raise fail("motor.f3_unreadable", "position unknown while falling", data={"placed": placed})
            if prev_y is not None:
                dy_last = prev_y - pos.y
                if abs(dy_last) < 1e-3:
                    landed = True
                    break
            tb = s.targeted_block
            if not placed and not too_late and tb is not None:
                gap = pos.y - (tb.y + 1)
                if gap < 0.0:
                    too_late = True  # below the landing block's top: never press use after landing
                elif gap <= window:
                    guard_use_target(mc, s)
                    await mc.ensure_running()
                    await mc.body.use(1)
                    placed = True
            prev_y = pos.y
    data = {"placed": placed, "too_late": too_late, "window_blocks": window, "last_fall_blocks_per_tick": dy_last}
    if died:
        raise fail("core.death", "the fall was fatal", data=data)
    s = await mc.snap(F3, HUD)
    if s.dead:
        raise fail("core.death", "the fall was fatal", data=data)
    await _pick_water_up(mc)
    hurt = start_health is not None and s.health is not None and s.health < start_health
    if landed and not hurt and s.health is not None:
        return MotorResult.success(keep([s.hud_evidence(f"landed without damage (health {s.health:g})", before=start_health, after=s.health), s.f3_evidence("standing")]), data=data)
    raise fail("reflex.landed_hurt" if hurt else "reflex.still_threatened", f"landed={landed} health {start_health} -> {s.health}", data=data)


async def breath_avoidance(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3)
    hud = s.hud
    clouds = s.detections_of(BREATH_PREFIX)
    if hud is not None and (hud.underwater or (hud.air is not None and hud.air < mc.facts.max_air_bubbles)):
        start_air = hud.air
        async with mc.holding(KeyState(jump=True, forward=True)):
            for _ in range(mc.config.air_recover_ticks // 2):
                await mc.wait(2)
                s = await mc.snap(F3)
                if s.hud is not None and (s.hud.underwater is False or (s.hud.air is not None and start_air is not None and s.hud.air > start_air)):
                    return MotorResult.success(keep([s.hud_evidence(f"air {start_air} -> {s.hud.air}, underwater={s.hud.underwater}")]), data={"method": "surface"})
        raise fail("reflex.still_low_air", "air did not recover")
    if clouds:
        c = nearest(clouds)
        assert c is not None
        radius = next((float(t.split(":", 1)[1]) for t in c.tags if t.startswith("radius:")), None)
        if radius is None:
            radius = mc.facts.breath_cloud_radius()  # the largest cloud radius (conservative)
        point = estimate_position(mc, s, c)
        if point is None:
            raise fail("motor.f3_unreadable", "cloud position unknown")
        s, moved = await retreat_from(mc, [point], radius + 1.0, mc.config.reflex_retreat_ticks)
        s = await look_back(mc, point)
        cc = nearest(s.detections_of(BREATH_PREFIX))
        if cc is not None and cc.distance_est is not None and cc.distance_est > radius + 0.5:
            return MotorResult.success(keep([s.detection_evidence(f"breath cloud {cc.distance_est:.1f} blocks away (radius {radius:g})")]), data={"method": "leave_cloud", "moved": moved})
        if cc is None:
            return MotorResult(ok=True, reason="core.ok", detail="cloud not visible after leaving it (unverified)", data={"method": "leave_cloud", "moved": moved})
        raise fail("reflex.still_in_breath", "still inside the breath cloud", data={"moved": moved})
    raise fail("reflex.no_threat", "air is fine and no breath cloud is visible")


async def enderman_water_or_roof(mc: MotorContext) -> MotorResult:
    s = await mc.snap(F3)
    f = s.facing
    # stop looking at heads first: camera straight down
    await look_to(mc, Facing(f.yaw if f else 0.0, 90.0), tol_deg=3.0, stepping=False)
    s = await mc.snap(F3)
    if s.dimension is not Dimension.NETHER and s.hotbar_index_of(WATER_BUCKET) is not None:
        r = await _water_at_feet(mc)
        if r.ok:
            return r.with_data(method="water")
    item = next((it for it in mc.facts.wall_blocks() if s.hotbar_index_of(it) is not None), None)
    if item is None:
        raise fail("reflex.no_blocks", "no water and no roof blocks")
    pos = s.position
    if pos is None:
        raise fail("motor.f3_unreadable", "position unknown")
    here = feet_block(pos)
    above = here.offset(0, 3, 0)
    await look_to(mc, Facing(f.yaw if f else 0.0, -90.0), tol_deg=3.0, stepping=False)
    s = await mc.snap(F3)
    if s.targeted_block == here.offset(0, 2, 0):
        return MotorResult.success(keep([s.f3_evidence(f"already roofed: {s.targeted_block_id} directly above the head")]), data={"method": "roofed"})
    if s.targeted_block != above:
        raise fail("reflex.no_escape", f"no block at {above} to hang a roof from (targeted {s.targeted_block})")
    r = await place_on(mc, BlockFace(above, Face.DOWN), item, stepping=False)
    return r.with_data(method="roof")


REFLEXES: tuple[Reflex, ...] = (
    Reflex("reflex.retreat_and_eat", "Back away from the nearest hostile, then eat (golden apple first)", retreat_and_eat, budget=200, max_budget=600),
    Reflex("reflex.creeper_evade", "Walk away from a hissing creeper past the fuse-cancel distance; shield if cornered", creeper_evade, budget=120, max_budget=300),
    Reflex("reflex.break_line_of_sight", "Wall off toward a shooting blaze or ghast, else back out of view", break_line_of_sight, tags=("hide", "shelter"), budget=160, max_budget=400),
    Reflex("reflex.lava_ledge_guard", "Stop and sneak away from lava within the margin", lava_ledge_guard, budget=80, max_budget=200),
    Reflex("reflex.extinguish", "Put the fire out: water at the feet, fire resistance, or step off", extinguish, budget=200, max_budget=400),
    Reflex("reflex.water_bucket_save", "Water on the landing block during an uncontrolled fall", water_bucket_save, budget=160, max_budget=200),
    Reflex("reflex.breath_avoidance", "Swim up for air, or leave a dragon-breath cloud", breath_avoidance, budget=120, max_budget=300),
    Reflex("reflex.enderman_water_or_roof", "Look down; water at the feet or a roof block for a 2-high space", enderman_water_or_roof, budget=120, max_budget=300),
)

REFLEX_NAMES: tuple[str, ...] = tuple(r.spec.name for r in REFLEXES)
