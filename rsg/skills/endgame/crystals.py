"""Destroying the End crystals from range: ``endgame.shoot_crystals`` and ``endgame.caged_crystal``.

Crystals are shot, never punched (``gate.crystal.no_melee``; no skill here can attack one in
melee). Aiming is exact geometry, not trial and error:

* a crystal sits on top of a pillar of the ring (fact ``end.pillars.ring_radius``): its
  horizontal distance is where the detection's bearing ray crosses the ring
  (:func:`~.geometry.ring_intersections`, the crossing nearest the detector's own distance
  estimate), and its height follows from the detection's elevation angle;
* the launch pitch is solved with the vanilla per-tick projectile integration and the
  projectile facts (``projectile.arrow`` / ``projectile.snowball``, ``bow.power_formula``,
  ``bow.full_charge_ticks``), from the launch point just under the eye;
* a hit is read back: the crystal detection gone from that bearing, or the explosion subtitle.

``endgame.shoot_crystals``
    With at least ``min_projectiles`` arrows (and a bow) or snowballs, from more than
    ``fountain_exclusion_blocks`` from the fountain (and, by the explosion calculator, beyond
    the crystal blast's safe distance), shoot every uncaged crystal in view; after each one let
    the answering fireball land, then step out of its cloud. Up to three stations round the
    ring. ``endgame.crystals_counted`` reports what is left (caged ones are for the next skill).

``endgame.caged_crystal`` (gate exception of ``gate.dragon.never_on_pillar_while_flying``)
    Water first, at the base beside the tower (verified by the targeted fluid; publishes
    ``endgame.pillar_climb``), then pillar up beside the tower to the cage, open one bar, and
    shoot the crystal through the opening from a few blocks back (bridged out at the same
    height to the crystal blast's safe distance). Down again by stepping off into the water.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.evidence import EvidenceKind
from rsg.core.observation import Detection, ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees
from rsg.gates.signals import AimTarget
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import BlockFace, Face, Heading, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot

import logging

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import ARROW, BOW, BUCKET, SNOWBALL, WATER_BUCKET, eat_if_needed, inventory_counts, position, require_dimension
from .arrival import end_walk
from .dragon import escape_unseen_breath, step_out_of_breath
from .events import AimTargetSet, CrystalDestroyed, CrystalsCounted, PillarClimbSetup
from .geometry import angle_between, ballistic_pitch, bearing_to, point_along, ring_intersections
from .signals import CRYSTAL_CLASS

log = logging.getLogger(__name__)

NAME_SHOOT = "endgame.shoot_crystals"
NAME_CAGED = "endgame.caged_crystal"
EXPLODE_SUBTITLE = "subtitles.entity.generic.explode"
TAG_CAGED = "caged"


@dataclass
class CrystalSighting:
    bearing: float
    elevation: float  # degrees above the horizontal from the eye
    distance_est: float | None
    caged: bool
    det: Detection


@dataclass
class CrystalBook:
    """Which pillars' crystals were seen standing, caged, or destroyed (by pillar index)."""

    centres: list[tuple[float, float]]
    alive: dict[int, bool] = None  # type: ignore[assignment]
    caged: set[int] = None  # type: ignore[assignment]
    destroyed: set[int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.alive = {} if self.alive is None else self.alive
        self.caged = set() if self.caged is None else self.caged
        self.destroyed = set() if self.destroyed is None else self.destroyed

    def pillar_of(self, x: float, z: float) -> int:
        return min(range(len(self.centres)), key=lambda i: math.hypot(self.centres[i][0] - x, self.centres[i][1] - z))

    def see(self, idx: int, caged: bool) -> None:
        self.alive[idx] = True
        if caged:
            self.caged.add(idx)

    def gone(self, idx: int) -> None:
        self.alive[idx] = False
        self.destroyed.add(idx)

    @property
    def unseen(self) -> set[int]:
        return {i for i in range(len(self.centres)) if i not in self.alive}

    @property
    def standing(self) -> set[int]:
        return {i for i, a in self.alive.items() if a}


@dataclass
class Shot:
    yaw: float
    pitch: float
    horizontal: float
    height: float  # relative to the launch point
    flight_ticks: int


# --- seeing and solving --------------------------------------------------------------------------------------------


def _sighting(snap: Snapshot, d: Detection) -> CrystalSighting | None:
    f = snap.facing
    if f is None or d.pitch_offset_deg is None:
        return None
    yaw = d.world_yaw if d.world_yaw is not None else wrap_degrees(f.yaw + (d.yaw_offset_deg or 0.0))
    return CrystalSighting(yaw, -(f.pitch + d.pitch_offset_deg), d.distance_est, TAG_CAGED in d.tags, d)


async def sweep_crystals(run: EndgameRun, *, pitches: tuple[float, ...] = (-25.0, -45.0, -10.0), step_deg: float = 30.0) -> list[CrystalSighting]:
    """Look round (standing still) and collect crystal sightings, one per bearing."""
    out: list[CrystalSighting] = []
    s, pos = await position(run)
    base = s.facing.yaw if s.facing else 0.0
    for pitch in pitches:
        for k in range(int(round(360.0 / step_deg))):
            r = await run.m.aim.look_to(Facing(wrap_degrees(base + k * step_deg), pitch), tol_deg=4.0, stepping=False)
            if not r.ok:
                continue
            snap = await run.snap(F3, ObsChannel.DETECTIONS)
            for d in snap.detections_of(CRYSTAL_CLASS):
                sg = _sighting(snap, d)
                if sg is not None and all(angle_between(sg.bearing, o.bearing) > 4.0 for o in out):
                    out.append(sg)
    return out


def projectile(run: EndgameRun, item: str) -> tuple[float, float, float]:
    """(speed, gravity, drag) of the shot (bow at full charge, or a thrown snowball)."""
    if item == SNOWBALL:
        g, drag, speed = run.efacts.snowball()
        return speed, g, drag
    g, drag, full = run.efacts.arrow()
    return full * run.efacts.bow_power(run.efacts.bow_full_charge_ticks), g, drag


def sighting_pillar(run: EndgameRun, eye: Vec3, sg: CrystalSighting, book: CrystalBook) -> int | None:
    """The pillar a sighting stands on: its bearing ray's ring crossing nearest the estimate."""
    hits = ring_intersections(eye.x, eye.z, sg.bearing, run.efacts.ring_radius)
    if not hits:
        return None
    est_h = sg.distance_est * math.cos(math.radians(sg.elevation)) if sg.distance_est is not None else None
    t = min(hits, key=lambda h: abs(h - est_h)) if est_h is not None else hits[0]
    x, z = point_along(eye.x, eye.z, sg.bearing, t)
    return book.pillar_of(x, z)


def solve_shot(run: EndgameRun, eye: Vec3, sg: CrystalSighting, item: str, *, launch_drop: float = 0.1) -> Shot | None:
    """Aim for a crystal sighting: ring crossing for the range, elevation for the height."""
    ring = run.efacts.ring_radius
    est_h = sg.distance_est * math.cos(math.radians(sg.elevation)) if sg.distance_est is not None else None
    hits = ring_intersections(eye.x, eye.z, sg.bearing, ring)
    if hits:
        horizontal = min(hits, key=lambda t: abs(t - est_h)) if est_h is not None else hits[0]
    elif est_h is not None:
        horizontal = est_h
    else:
        return None
    height = math.tan(math.radians(sg.elevation)) * horizontal + launch_drop
    speed, g, drag = projectile(run, item)
    pitch = ballistic_pitch(horizontal, height, speed, g, drag)
    if pitch is None:
        return None
    return Shot(sg.bearing, pitch, horizontal, height, int(horizontal / max(0.5, speed * 0.8)) + 6)


async def fire(run: EndgameRun, item: str, shot: Shot) -> bool:
    """Look along the solution and release a full-power shot (bow) or a throw (snowball)."""
    sel = run.keep(await run.m.items.select(BOW if item == ARROW else SNOWBALL))
    if not sel.ok:
        return False
    r = await run.m.aim.look_to(Facing(wrap_degrees(shot.yaw), max(-89.0, min(89.0, shot.pitch))), tol_deg=0.2)
    if not r.ok:
        run.keep(r)
        return False
    s = await run.snap(ObsChannel.DETECTIONS)
    run.emit(AimTargetSet, target=AimTarget.END_CRYSTAL.value, provenance=s.reading(ObsChannel.DETECTIONS).provenance.value)
    if item == ARROW:
        u = await run.m.items.use(run.efacts.bow_full_charge_ticks + 1)
    else:
        u = await run.m.items.use(1, expect_count_delta=-1)
    run.keep(u)
    return u.ok


async def still_there(run: EndgameRun, sg: CrystalSighting) -> bool | None:
    """Look back along the sighting: True when a crystal is still on that bearing, None unknown."""
    r = await run.m.aim.look_to(Facing(wrap_degrees(sg.bearing), max(-89.0, min(89.0, -sg.elevation))), tol_deg=2.0, stepping=False)
    s = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)
    if not r.ok or s.detections is None:
        return None
    return any(angle_between(o.bearing, sg.bearing) <= 3.0 for o in (_sighting(s, d) for d in s.detections_of(CRYSTAL_CLASS)) if o is not None)


async def let_fireball_land(run: EndgameRun) -> None:
    """After a crystal falls the dragon answers with a fireball at the shooter: wait for its
    cloud to land, then step out of it (never step early). Health dropping with no cloud in
    view also means a cloud at the feet: back off."""
    waited = 0
    last_hp = (await run.snap(HUD)).health
    while waited < run.ecfg.fireball_watch_ticks:
        s, pos = await position(run)
        await run.m.aim.look_to(Facing(s.facing.yaw if s.facing else 0.0, 70.0), tol_deg=5.0, stepping=False)
        if await step_out_of_breath(run):
            return
        hp = (await run.snap(HUD)).health
        if hp is not None and last_hp is not None and hp < last_hp - 0.5:
            await escape_unseen_breath(run, None)
            return
        last_hp = hp
        await run.mc.wait(5)
        waited += 5


async def _ammo(run: EndgameRun) -> tuple[str, int]:
    counts = await inventory_counts(run)
    arrows, snow = counts.get(ARROW, 0), counts.get(SNOWBALL, 0)
    if counts.get(BOW, 0) > 0 and arrows >= run.ecfg.min_projectiles:
        return ARROW, arrows
    if snow >= run.ecfg.min_projectiles:
        return SNOWBALL, snow
    if counts.get(BOW, 0) == 0 and arrows:
        raise SkillFailure("endgame.no_bow", f"{arrows} arrows and no bow")
    raise SkillFailure("endgame.no_projectiles", f"{arrows} arrows, {snow} snowballs (need {run.ecfg.min_projectiles})")


async def shoot_at(run: EndgameRun, item: str, sg: CrystalSighting) -> tuple[bool, int]:
    """Shoot one crystal (retrying with small pitch corrections); (destroyed, shots)."""
    s, pos = await position(run)
    eye = run.mc.eye(pos)
    shot = solve_shot(run, eye, sg, item)
    if shot is None:
        return False, 0
    shots = 0
    for dp in (0.0, -0.5, 0.5, -1.0, 1.0)[: run.ecfg.shot_retries + 1]:
        tryshot = Shot(shot.yaw, shot.pitch + dp, shot.horizontal, shot.height, shot.flight_ticks)
        if not await fire(run, item, tryshot):
            return False, shots
        shots += 1
        await run.mc.wait(tryshot.flight_ticks)
        there = await still_there(run, sg)
        if there is False:
            return True, shots
    return False, shots


# --- endgame.shoot_crystals -------------------------------------------------------------------------------------------


class ShootParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stations: int = Field(6, ge=1, le=12)


async def _station(run: EndgameRun, k: int, n: int) -> None:
    """Stand well inside the ring, far from the fountain (a crystal two blocks above a wide
    pillar top is seen from the ground only at a shallow angle, i.e. from across the island),
    at the ``k``-th of ``n`` bearings round it."""
    cfg = run.ecfg
    s, pos = await position(run)
    cx, cz = run.efacts.exit_center_xz
    r = max(cfg.fountain_exclusion_blocks + 4.0, run.efacts.ring_radius - cfg.station_ring_margin_blocks)
    ang = bearing_to(cx, cz, pos.x, pos.z) + 360.0 * k / max(1, n)
    tx, tz = point_along(cx, cz, wrap_degrees(ang), r)
    if math.hypot(pos.x - tx, pos.z - tz) > 2.0:
        for detour in (0.0, 12.0, -12.0):
            tx, tz = point_along(cx, cz, wrap_degrees(ang + detour), r)
            if await end_walk(run, tx, tz, tol=2.0):
                return


async def _shoot(run: EndgameRun, p: ShootParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    item, have = await _ammo(run)
    book = CrystalBook(run.efacts.pillar_centres)
    shots_total = 0
    for k in range(p.stations):
        await _station(run, k, p.stations)
        s, pos = await position(run)
        cx, cz = run.efacts.exit_center_xz
        if math.hypot(pos.x - cx, pos.z - cz) <= cfg.fountain_exclusion_blocks:
            raise SkillFailure("endgame.too_close_to_fountain", "no station beyond the fountain exclusion radius", partial=bool(run.evidence))
        seen = await sweep_crystals(run)
        s, pos = await position(run)
        eye = run.mc.eye(pos)
        targets = []
        for sg in seen:
            idx = sighting_pillar(run, eye, sg, book)
            if idx is None or idx in book.destroyed:
                continue
            book.see(idx, sg.caged)
            if not sg.caged:
                targets.append((idx, sg))
        for idx, sg in sorted(targets, key=lambda t: t[1].distance_est or 99.0):
            if shots_total >= have - 2:
                break
            ok, n = await shoot_at(run, item, sg)
            shots_total += n
            if ok:
                book.gone(idx)
                s2 = await run.snap(F3, ObsChannel.DETECTIONS)
                run.add_evidence([s2.detection_evidence(f"crystal on pillar {idx} (bearing {sg.bearing:.1f}) gone after {n} shots") or s2.f3_evidence("crystal gone")])
                run.emit(CrystalDestroyed, bearing=sg.bearing, caged=False, shots=n)
                await let_fireball_land(run)
                hp = (await run.snap(HUD)).health
                if hp is not None and hp <= cfg.retreat_health_hp:
                    await eat_if_needed(run, below_hunger=19, low_health=20.0)
        if not (book.unseen | (book.standing - book.caged)) or shots_total >= have - 2:
            break
    open_left = sorted(book.standing - book.caged)
    unseen = sorted(book.unseen)
    complete = not unseen
    run.emit(CrystalsCounted, alive=len(book.standing) + len(unseen), destroyed_total=len(book.destroyed), complete=complete)
    run.data.update({"destroyed": sorted(book.destroyed), "shots": shots_total, "open_left": open_left, "caged": sorted(book.caged), "unseen": unseen, "projectile": item})
    if open_left or unseen:
        raise SkillFailure("endgame.crystals_remaining", f"standing uncaged {open_left}, never seen {unseen} after {shots_total} shots", partial=bool(run.evidence))
    if not book.destroyed:
        s = await run.snap(F3)
        run.add_evidence([s.f3_evidence("every uncaged crystal already gone")])
    return run.succeeded(f"{len(book.destroyed)} crystals shot with {shots_total} {item.split(':')[1]}s; caged left {sorted(book.caged & book.standing)}")


SHOOT_CRYSTALS = EndgameSkill(
    endgame_spec(
        NAME_SHOOT,
        "Shoot the uncaged End crystals with a bow (32+ arrows) or snowballs from beyond 20 blocks of the fountain",
        ShootParams,
        6000,
        24000,
        risk=RiskClass.MEDIUM,
        phases=("dragon",),
        milestones=(),
    ),
    _shoot,
)


# --- endgame.caged_crystal ----------------------------------------------------------------------------------------------


class CagedParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bearing: float | None = Field(None, ge=-180.0, le=180.0)


async def _place_water(run: EndgameRun, cell: BlockPos) -> bool:
    """Empty the water bucket onto ``cell``'s top; verified by the hotbar (bucket emptied) and
    the F3 targeted fluid (water in the cell above ``cell`` or flowing beside it)."""
    sel = run.keep(await run.m.items.select(WATER_BUCKET))
    if not sel.ok:
        return False
    await run.m.aim.look_at_point(Vec3(cell.x + 0.5, cell.y + 1.0, cell.z + 0.5))
    s = await run.snap(F3)
    if s.targeted_block != cell:
        return False
    r = run.keep(await run.m.items.use(1, expect_count_delta=-1))
    if not r.ok:
        return False
    await run.mc.wait(4)
    water = cell.offset(0, 1, 0)
    for dy in (0.9, 0.6, 0.3):
        await run.m.aim.look_at_point(Vec3(water.x + 0.5, water.y + dy, water.z + 0.5))
        s = await run.snap(F3)
        tf = s.targeted_fluid
        if tf is not None and "water" in tf[1] and abs(tf[0].x - water.x) + abs(tf[0].z - water.z) <= 1 and tf[0].y == water.y:
            return True
    log.debug("water check: fluid %s block %s", s.targeted_fluid, s.targeted_block)
    return False


async def _take_water_back(run: EndgameRun, cell: BlockPos) -> None:
    if not run.keep(await run.m.items.select(BUCKET)).ok:
        return
    await run.m.aim.look_at_point(Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5))
    run.keep(await run.m.items.use(1))


async def _caged(run: EndgameRun, p: CagedParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    item, have = await _ammo(run)
    counts = await inventory_counts(run)
    if counts.get(WATER_BUCKET, 0) <= 0:
        raise SkillFailure("endgame.caged_setup_failed", "no water bucket for the base of the climb")
    blocks = next((b for b in run.cfg.building_blocks if counts.get(b, 0) >= 24), None)
    if blocks is None:
        raise SkillFailure("endgame.missing_items", "not enough blocks to climb beside the tower")
    seen = await sweep_crystals(run)
    caged = [sg for sg in seen if sg.caged and (p.bearing is None or angle_between(sg.bearing, p.bearing) <= 10.0)]
    if not caged:
        raise SkillFailure("endgame.no_crystal_visible", "no caged crystal in view")
    sg = caged[0]
    s, pos = await position(run)
    eye = run.mc.eye(pos)
    hits = ring_intersections(eye.x, eye.z, sg.bearing, run.efacts.ring_radius)
    if not hits:
        raise SkillFailure("endgame.no_crystal_visible", "the caged crystal's bearing misses the ring")
    dist = hits[0]
    tower = Vec3(*(lambda xz: (xz[0], 0.0, xz[1]))(point_along(eye.x, eye.z, sg.bearing, dist)))
    crystal_y = eye.y + math.tan(math.radians(sg.elevation)) * dist
    top = min(run.efacts.caged_tops, key=lambda t: abs((t + 1.0) - crystal_y))
    # 1. stand on the inward side of the tower, next to it (verified by F3 before anything else)
    inward = bearing_to(tower.x, tower.z, *run.efacts.exit_center_xz)
    stood = False
    sx = sz = 0.0
    for off in (3.5, 4.5, 5.5):
        sx, sz = point_along(tower.x, tower.z, inward, off)
        if await end_walk(run, sx, sz, tol=0.5):
            stood = True
            break
    if not stood:
        raise SkillFailure("endgame.caged_setup_failed", f"could not stand beside the tower at {tower.x:.0f},{tower.z:.0f}", partial=bool(run.evidence))
    s, pos = await position(run)
    here = feet_block(pos)
    # 2. water at the base, in the next cell away from the tower (the landing cell)
    away = Heading.from_yaw(wrap_degrees(inward))
    water_floor = away.step(here).offset(0, -1, 0)
    if not await _place_water(run, water_floor):
        await _take_water_back(run, water_floor.offset(0, 1, 0))
        raise SkillFailure("endgame.caged_setup_failed", "the water at the base was not verified", partial=bool(run.evidence))
    run.emit(PillarClimbSetup, water_at_base=True, water_cell=(water_floor.x, water_floor.y + 1, water_floor.z))
    run.add_evidence([(await run.snap(F3)).f3_evidence(f"water at the base {water_floor.offset(0, 1, 0)}")])
    # 3. climb beside the tower to the cage's middle bar height (feet at top + 2)
    n = (top + 2) - here.y
    climb = run.keep(await run.m.move.pillar_up(max(1, n), blocks, allow_in_end=True))
    if not climb.ok and not climb.partial:
        raise SkillFailure("endgame.caged_setup_failed", f"climb: {climb.reason}", partial=bool(run.evidence))
    # 4. open one bar toward the crystal
    s, pos = await position(run)
    feet = feet_block(pos)
    toward = Heading.from_yaw(bearing_to(pos.x, pos.z, tower.x, tower.z))
    opened = None
    log.debug("caged: tower %s top %s stand %s feet %s toward %s climb %s", tower, top, (sx, sz), feet, toward, climb.reason)
    for k in range(1, 4):
        cell = toward.step(feet, k).offset(0, 1, 0)
        pr = await run.m.blocks.probe(cell)
        log.debug("caged: probe %s -> %s %s", cell, pr.state, pr.block_id)
        if pr.state is CellState.SOLID and pr.block_id == "minecraft:iron_bars":
            br = run.keep(await run.m.blocks.break_target(cell))
            if br.ok:
                opened = cell
            break
        if pr.state is not CellState.EMPTY:
            break
    if opened is None:
        raise SkillFailure("endgame.cage_not_opened", "no iron bar broken toward the crystal", partial=bool(run.evidence))
    # 5. back off along a short bridge to the crystal blast's safe distance, then shoot through the gap
    safe = run.efacts.explosion_safe_distance(run.efacts.crystal_explosion_power, hp=(await run.snap(HUD)).health, margin_hp=cfg.crystal_explosion_margin_hp)
    s, pos = await position(run)
    cdist = math.hypot(pos.x - tower.x, pos.z - tower.z)
    back = max(0, int(math.ceil(safe - cdist)) + 1)
    if back > 0:
        br = run.keep(await run.m.move.sneak_bridge(toward.opposite, back, blocks, stop_at_ground=False))
        if not br.ok:
            raise SkillFailure("endgame.caged_setup_failed", f"back-off bridge: {br.reason}", partial=bool(run.evidence))
    s, pos = await position(run)
    eye = run.mc.eye(pos)
    target = Vec3(tower.x, top + 1.0 + run.efacts.crystal_size[1] / 2.0, tower.z)
    sg2 = CrystalSighting(bearing_to(eye.x, eye.z, target.x, target.z), math.degrees(math.atan2(target.y - eye.y, math.hypot(target.x - eye.x, target.z - eye.z))), math.dist((eye.x, eye.y, eye.z), (target.x, target.y, target.z)), True, sg.det)
    ok, shots = await shoot_at(run, item, sg2)
    run.data.update({"tower": (tower.x, tower.z), "top": top, "shots": shots, "opened": (opened.x, opened.y, opened.z)})
    if ok:
        run.emit(CrystalDestroyed, bearing=sg.bearing, caged=True, shots=shots)
        run.add_evidence([(await run.snap(ObsChannel.DETECTIONS)).detection_evidence("caged crystal gone")])
    # 6. down: back to the pillar top and step off into the water
    s, pos = await position(run)
    water = water_floor.offset(0, 1, 0)
    run.keep(await run.m.move.walk_to(Vec3(feet.x + 0.5, pos.y, feet.z + 0.5), 0.3, sneak=True, allow_outside_ring=True))
    down = run.keep(await run.m.move.walk_to(Vec3(water.x + 0.5, pos.y, water.z + 0.5), 0.3, sneak=False, allow_drop=True, allow_outside_ring=True))
    await run.mc.settle(60)
    s, pos = await position(run)
    if run.keep(await run.m.items.select(BUCKET)).ok:
        await run.m.aim.look_to(Facing(s.facing.yaw if s.facing else 0.0, 90.0), tol_deg=3.0, stepping=False)
        run.keep(await run.m.items.use(1))
    run.emit(PillarClimbSetup, water_at_base=False, water_cell=None)
    if not ok:
        raise SkillFailure("endgame.crystal_not_destroyed", f"{shots} shots through the opened bar", partial=bool(run.evidence))
    return run.succeeded(f"caged crystal on the {top} tower shot through an opened bar ({shots} shots)")


CAGED_CRYSTAL = EndgameSkill(
    endgame_spec(
        NAME_CAGED,
        "Caged crystal: water at the base first, pillar beside the tower, open one bar, shoot from a few blocks back",
        CagedParams,
        6000,
        24000,
        tags=("climb_pillar", "stand_on_pillar"),
        risk=RiskClass.HIGH,
        phases=("dragon",),
    ),
    _caged,
)

__all__ = [
    "CAGED_CRYSTAL",
    "CagedParams",
    "CrystalSighting",
    "SHOOT_CRYSTALS",
    "Shot",
    "ShootParams",
    "fire",
    "let_fireball_land",
    "projectile",
    "shoot_at",
    "solve_shot",
    "sweep_crystals",
]
