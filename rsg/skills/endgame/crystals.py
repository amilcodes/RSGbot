"""Destroying the End crystals from range: ``endgame.shoot_crystals`` and ``endgame.caged_crystal``.

Crystals are shot, never punched (``gate.crystal.no_melee``; no skill here can attack one in
melee). Aiming is exact geometry, not trial and error:

* a sighting is matched to its pillar by the bearing against the fact pillar centres
  (``end.pillar_centres``, :func:`match_pillar`; pillars not recorded destroyed first), which
  also gives the range and the crystal's world point (:func:`crystal_point`); without a match
  the bearing's crossing of the pillar ring nearest the detector's distance estimate does;
* the height follows from the detection's elevation angle, the launch pitch from the vanilla
  per-tick projectile integration with the projectile facts (``projectile.arrow`` /
  ``projectile.snowball``, ``bow.power_formula``, ``bow.full_charge_ticks``);
* every sweep counts its readable looks (:class:`CrystalSweep`): an unreadable detection
  channel is never "no crystal here";
* a hit is confirmed from wherever the player stands after the flight (:func:`confirm_gone`:
  two readable looks without the crystal and a readable sweep round its spot with none on its
  pillar); an explosion heard is never the proof, an unreadable look back never a kill. A
  fresh sighting on a pillar recorded destroyed revives it.

``endgame.shoot_crystals``
    With at least ``min_projectiles`` arrows (and a bow) or snowballs, from stations more than
    ``fountain_exclusion_blocks`` from the fountain (re-checked before every shot): across the
    island from each pillar still to be seen, between two pillars. The view is swept again
    before every shot; every flight is waited out guarding the feet; after each crystal the
    answering fireball is let land, then stepped out of. SUCCEEDED only when every pillar is
    recorded destroyed (``dragon.crystals_cleared``); otherwise PARTIAL
    ``endgame.crystals_remaining`` with ``data["climb"]``; nothing readable: UNAVAILABLE;
    nothing ever sighted: FAILED ``endgame.no_crystal_visible``.

``endgame.caged_crystal`` (gate exception of ``gate.dragon.never_on_pillar_while_flying``)
    The climb of a caged tower (and, only with the ``climb_hidden_towers`` opt-in, of a tower
    whose crystal was never seen from the ground): water first, at the base beside the climb
    (verified by the targeted fluid, deepened into a column; publishes
    ``endgame.pillar_climb``), then pillar up beside the tower to its top or cage, never past
    :func:`climb_ceiling`, open a window in a cage, bridge out to the crystal blast's safe
    distance, shoot every other tower's crystal in view (dodging the fireballs between the
    bridge's ends) and this tower's last. Down by stepping off into the water column. Every
    spot, water cell and bridge end lies inside the pillar ring. SUCCEEDED only when every
    pillar is recorded destroyed.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import KeyState
from rsg.core.ledger import CoordKind
from rsg.core.observation import Detection, ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees
from rsg.gates.signals import AimTarget
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import Heading, column_fit_tol, feet_block
from rsg.motor.primitives.blocks import CellState
from rsg.motor.sense import Snapshot

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import ARROW, BOW, BUCKET, OBSIDIAN, PICKAXES, SNOWBALL, WATER_BUCKET, eat_if_needed, first_owned, inventory_counts, position, propose, require_dimension
from .arrival import end_walk
from .dragon import EscapeCounter, escape_unseen_breath, step_out_of_breath
from .events import AimTargetSet, CrystalDestroyed, CrystalsCounted, PillarClimbSetup
from .geometry import angle_between, angle_of, arc_waypoints, ballistic_pitch, bearing_to, direction_xz, on_circle, opposite_station_angle, point_along, ring_intersections
from .memory import memory_for
from .signals import CRYSTAL_CLASS, entries

log = logging.getLogger(__name__)

NAME_SHOOT = "endgame.shoot_crystals"
NAME_CAGED = "endgame.caged_crystal"
EXPLODE_SUBTITLE = "subtitles.entity.generic.explode"
TAG_CAGED = "caged"
CRYSTAL_ATTR = "end_crystal_pillar"
BARS_ID = "minecraft:iron_bars"
BEDROCK_ID = "minecraft:bedrock"


@dataclass
class CrystalSighting:
    """A crystal seen from where the player stands (world bearing, elevation from the eye)."""

    bearing: float
    elevation: float  # degrees above the horizontal from the eye
    distance_est: float | None
    caged: bool
    det: Detection
    pillar: int | None = None  # set by sighting_pillar
    horizontal: float | None = None  # horizontal distance along the bearing to the matched pillar


@dataclass
class CrystalBook:
    """Which pillars' crystals were seen standing, caged, or destroyed (by pillar index)."""

    centres: list[tuple[float, float]]
    alive: dict[int, bool] = None  # type: ignore[assignment]
    caged: set[int] = None  # type: ignore[assignment]
    destroyed: set[int] = None  # type: ignore[assignment]
    climb_only: set[int] = None  # type: ignore[assignment]
    """Seen standing only from a climb and missed from there: shot only from another climb."""

    def __post_init__(self) -> None:
        self.alive = {} if self.alive is None else self.alive
        self.caged = set() if self.caged is None else self.caged
        self.destroyed = set() if self.destroyed is None else self.destroyed
        self.climb_only = set() if self.climb_only is None else self.climb_only

    def pillar_of(self, x: float, z: float) -> int:
        return min(range(len(self.centres)), key=lambda i: math.hypot(self.centres[i][0] - x, self.centres[i][1] - z))

    def see(self, idx: int, caged: bool) -> None:
        self.alive[idx] = True
        if caged:
            self.caged.add(idx)

    def gone(self, idx: int) -> None:
        self.alive[idx] = False
        self.destroyed.add(idx)

    def revive(self, idx: int, caged: bool) -> None:
        """A fresh sighting on a pillar recorded destroyed: the record was wrong, it stands."""
        self.destroyed.discard(idx)
        self.see(idx, caged)

    @property
    def cleared(self) -> bool:
        """Every pillar's crystal recorded destroyed (the card's "crystals at 0")."""
        return len(self.destroyed) >= len(self.centres)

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


@dataclass
class CrystalSweep:
    """One look round for crystals: the sightings, and how many looks had a readable detection
    channel (known, at the perception confidence floor). Unreadable looks prove nothing: a
    sweep that read nothing is never "no crystal here"."""

    sightings: list[CrystalSighting]
    looks: int = 0
    readable: int = 0
    snap: Snapshot | None = None  # the last readable snapshot (evidence)

    @property
    def mostly_readable(self) -> bool:
        return self.looks > 0 and 2 * self.readable > self.looks

    def add(self, other: "CrystalSweep") -> None:
        self.looks += other.looks
        self.readable += other.readable
        self.snap = other.snap or self.snap


async def sweep_view(run: EndgameRun, *, pitches: tuple[float, ...] = (-25.0, -45.0, -10.0), step_deg: float = 30.0, center_yaw: float | None = None, span_deg: float = 360.0) -> CrystalSweep:
    """Look round (standing still) and collect crystal sightings, one per bearing; with
    ``center_yaw`` only the ``span_deg`` wide arc round it. Counts the readable looks."""
    out = CrystalSweep([])
    s, pos = await position(run)
    if center_yaw is None:
        base = s.facing.yaw if s.facing else 0.0
        yaws = [wrap_degrees(base + k * step_deg) for k in range(int(round(360.0 / step_deg)))]
    else:
        n = max(0, int(span_deg / (2.0 * step_deg)))
        yaws = [wrap_degrees(center_yaw + k * step_deg) for k in range(-n, n + 1)]
    for pitch in pitches:
        for yaw in yaws:
            r = await run.m.aim.look_to(Facing(yaw, max(-89.0, min(89.0, pitch))), tol_deg=4.0, stepping=False)
            if not r.ok:
                continue
            snap = await run.snap(F3, ObsChannel.DETECTIONS)
            out.looks += 1
            if snap.detections is None:
                continue
            out.readable += 1
            out.snap = snap
            for d in snap.detections_of(CRYSTAL_CLASS):
                sg = _sighting(snap, d)
                if sg is not None and all(angle_between(sg.bearing, o.bearing) > 4.0 for o in out.sightings):
                    out.sightings.append(sg)
    return out


async def sweep_crystals(run: EndgameRun, *, pitches: tuple[float, ...] = (-25.0, -45.0, -10.0), step_deg: float = 30.0) -> list[CrystalSighting]:
    """Look round (standing still) and collect crystal sightings, one per bearing (the
    sightings of :func:`sweep_view`; use that to know whether the looks were readable)."""
    return (await sweep_view(run, pitches=pitches, step_deg=step_deg)).sightings


def projectile(run: EndgameRun, item: str) -> tuple[float, float, float]:
    """(speed, gravity, drag) of the shot (bow at full charge, or a thrown snowball)."""
    if item == SNOWBALL:
        g, drag, speed = run.efacts.snowball()
        return speed, g, drag
    g, drag, full = run.efacts.arrow()
    return full * run.efacts.bow_power(run.efacts.bow_full_charge_ticks), g, drag


PILLAR_MATCH_BLOCKS = 2.5
"""A sighting belongs to a pillar when its bearing passes within this many blocks of the
pillar's centre column (the fact centres can be a block off a generated world's)."""


def match_pillar(eye: Vec3, sg: CrystalSighting, centres: list[tuple[float, float]], *, exclude: set[int] | frozenset[int] = frozenset()) -> tuple[int, float] | None:
    """The pillar a crystal sighting stands on and the horizontal distance to it along the
    bearing: the pillar centres (fact ``end.pillar_centres``) whose column the bearing passes
    within :data:`PILLAR_MATCH_BLOCKS` of; among several on one bearing, the one whose distance
    agrees best with the detector's (noisy) estimate, else the nearest. Pillars in ``exclude``
    are not candidates."""
    dx, dz = direction_xz(sg.bearing)
    est_h = sg.distance_est * math.cos(math.radians(sg.elevation)) if sg.distance_est is not None else None
    best: tuple[float, int, float] | None = None
    for i, (cx, cz) in enumerate(centres):
        if i in exclude:
            continue
        px, pz = cx + 0.5 - eye.x, cz + 0.5 - eye.z
        along = px * dx + pz * dz
        if along <= 1.0:
            continue
        off = abs(px * dz - pz * dx)
        if off > PILLAR_MATCH_BLOCKS:
            continue
        cost = off / PILLAR_MATCH_BLOCKS + (abs(along - est_h) / max(8.0, 0.3 * est_h) if est_h is not None else along / 1000.0)
        if best is None or cost < best[0]:
            best = (cost, i, along)
    return None if best is None else (best[1], best[2])


def sighting_pillar(run: EndgameRun, eye: Vec3, sg: CrystalSighting, book: CrystalBook) -> int | None:
    """The pillar a sighting stands on (:func:`match_pillar`, pillars not recorded destroyed
    first; a sighting that matches only a destroyed pillar means that record was wrong);
    without a match, the bearing ray's ring crossing nearest the distance estimate. The match
    also fixes ``sg.horizontal``."""
    m = match_pillar(eye, sg, book.centres, exclude=book.destroyed) or match_pillar(eye, sg, book.centres)
    if m is not None:
        sg.pillar, sg.horizontal = m
        return m[0]
    hits = ring_intersections(eye.x, eye.z, sg.bearing, run.efacts.ring_radius)
    if not hits:
        return None
    est_h = sg.distance_est * math.cos(math.radians(sg.elevation)) if sg.distance_est is not None else None
    t = min(hits, key=lambda h: abs(h - est_h)) if est_h is not None else hits[0]
    x, z = point_along(eye.x, eye.z, sg.bearing, t)
    return book.pillar_of(x, z)


def solve_shot(run: EndgameRun, eye: Vec3, sg: CrystalSighting, item: str, *, launch_drop: float = 0.1) -> Shot | None:
    """Aim for a crystal sighting: the range from its matched pillar (else the ring crossing
    nearest the estimate), the height from its elevation, the pitch from the projectile facts."""
    est_h = sg.distance_est * math.cos(math.radians(sg.elevation)) if sg.distance_est is not None else None
    if sg.horizontal is not None:
        horizontal = sg.horizontal
    else:
        hits = ring_intersections(eye.x, eye.z, sg.bearing, run.efacts.ring_radius)
        if hits:
            horizontal = min(hits, key=lambda t: abs(t - est_h)) if est_h is not None else hits[0]
        elif est_h is not None:
            horizontal = est_h
        else:
            return None
    height = math.tan(math.radians(sg.elevation)) * horizontal + launch_drop
    if run.ecfg.ballistics_v2 and item == ARROW:  # flag OFF by default (docs/BOT_ADVANTAGES.md item 3)
        v2 = _solve_shot_v2(run, eye, sg, horizontal)
        if v2 is not None:
            return v2
    speed, g, drag = projectile(run, item)
    pitch = ballistic_pitch(horizontal, height, speed, g, drag)
    if pitch is None:
        return None
    return Shot(sg.bearing, pitch, horizontal, height, int(horizontal / max(0.5, speed * 0.8)) + 6)


def _solve_shot_v2(run: EndgameRun, eye: Vec3, sg: CrystalSighting, horizontal: float) -> Shot | None:
    """``ballistics_v2``: the crystal over its matched pillar's centre, its height snapped to the
    spike heights, the pitch that maximises P(hit) under the arrow spread and the F3 look
    tolerance (rsg.calculators.ballistics). None (fall back) when out of range."""
    from rsg.calculators.ballistics import AimUncertainty, best_aim, crystal_box, snap_crystal_y

    cy_est = eye.y + math.tan(math.radians(sg.elevation)) * horizontal
    feet_y, off = snap_crystal_y(cy_est)
    snapped = off <= 1.0
    if not snapped:
        feet_y = cy_est - 1.0
    centres = run.efacts.pillar_centres if run.efacts.has("end.pillar_centres") else []
    if sg.pillar is not None and 0 <= sg.pillar < len(centres):
        cx, cz = centres[sg.pillar][0] + 0.5, centres[sg.pillar][1] + 0.5
        range_sigma = 1.0  # the fact centres can be a block off
    else:
        cx, cz = point_along(eye.x, eye.z, sg.bearing, horizontal)
        range_sigma = 3.0
    unc = AimUncertainty(yaw_halfwidth_deg=0.2, pitch_halfwidth_deg=0.2, range_sigma_blocks=range_sigma, height_sigma_blocks=0.0 if snapped else 0.7)
    sol = best_aim((eye.x, eye.y - 1.62, eye.z), crystal_box(cx, feet_y, cz), unc=unc, n=1500)
    if sol is None:
        return None
    run.data.setdefault("shot_v2", []).append({"p_hit": round(sol.p_hit, 3), "p_hit_centre": round(sol.p_hit_centre, 3), "snapped_feet_y": feet_y if snapped else None, "horizontal": round(sol.horizontal, 1)})
    yaw = sol.yaw if sg.pillar is not None else sg.bearing
    height = (feet_y + 1.0) - (eye.y - 0.1)
    return Shot(yaw, sol.pitch, sol.horizontal, height, sol.flight_ticks if sol.flight_ticks > 0 else int(horizontal / 2.4) + 6)


AIM_CONFIRM_DEG = 3.0
"""A crystal detection within this of where the shot's crosshair expects it confirms the aim."""


def crystal_point(eye: Vec3, sg: CrystalSighting, centres: list[tuple[float, float]]) -> Vec3 | None:
    """Where the sighted crystal is in the world: over its matched pillar's centre column (else
    along the bearing at the matched or estimated horizontal distance), at the height its
    elevation gives from ``eye``. ``None`` without a range."""
    if sg.horizontal is not None:
        h = sg.horizontal
    elif sg.distance_est is not None:
        h = sg.distance_est * math.cos(math.radians(sg.elevation))
    else:
        return None
    y = eye.y + math.tan(math.radians(sg.elevation)) * h
    if sg.pillar is not None and 0 <= sg.pillar < len(centres):
        cx, cz = centres[sg.pillar]
        return Vec3(cx + 0.5, y, cz + 0.5)
    x, z = point_along(eye.x, eye.z, sg.bearing, h)
    return Vec3(x, y, z)


def direction_to(eye: Vec3, point: Vec3) -> tuple[float, float]:
    """(world bearing, elevation above the horizontal) from ``eye`` to ``point``."""
    h = math.hypot(point.x - eye.x, point.z - eye.z)
    return bearing_to(eye.x, eye.z, point.x, point.z), math.degrees(math.atan2(point.y - eye.y, max(h, 1e-6)))


async def fire(run: EndgameRun, item: str, shot: Shot, sg: CrystalSighting | None = None) -> bool:
    """Look along the solution and release a full-power shot (bow) or a throw (snowball).

    ``endgame.aim_target`` is set to ``end_crystal`` only when the aimed snapshot shows a
    crystal where the solution expects it (``AIM_CONFIRM_DEG``: the crosshair sits above the
    crystal by the drop), and reset to ``none`` after the release."""
    sel = run.keep(await run.m.items.select(BOW if item == ARROW else SNOWBALL))
    if not sel.ok:
        return False
    pitch = max(-89.0, min(89.0, shot.pitch))
    r = await run.m.aim.look_to(Facing(wrap_degrees(shot.yaw), pitch), tol_deg=0.2)
    if not r.ok:
        run.keep(r)
        return False
    s = await run.snap(ObsChannel.DETECTIONS)
    confirmed = False
    if sg is not None and s.detections is not None:
        want = -sg.elevation - pitch  # the crystal's pitch offset from the crosshair
        confirmed = any(d.yaw_offset_deg is not None and d.pitch_offset_deg is not None and abs(d.yaw_offset_deg) <= AIM_CONFIRM_DEG and abs(d.pitch_offset_deg - want) <= AIM_CONFIRM_DEG for d in s.detections_of(CRYSTAL_CLASS))
    if confirmed:
        run.emit(AimTargetSet, target=AimTarget.END_CRYSTAL.value, provenance=s.reading(ObsChannel.DETECTIONS).provenance.value)
    if item == ARROW:
        u = await run.m.items.use(run.efacts.bow_full_charge_ticks + 1)
    else:
        u = await run.m.items.use(1, expect_count_delta=-1)
    run.keep(u)
    if confirmed:
        run.emit(AimTargetSet, target=AimTarget.NONE.value, provenance=s.reading(ObsChannel.DETECTIONS).provenance.value)
    return u.ok


async def crystal_at(run: EndgameRun, bearing: float, elevation: float) -> bool | None:
    """Look along (bearing, elevation): True when a crystal is there (both within 3 degrees:
    crystals on other pillars can share a bearing), False when a readable look shows none,
    None when the look or the detection channel failed."""
    r = await run.m.aim.look_to(Facing(wrap_degrees(bearing), max(-89.0, min(89.0, -elevation))), tol_deg=2.0, stepping=False)
    s = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)
    if not r.ok or s.detections is None:
        return None
    return any(angle_between(o.bearing, bearing) <= 3.0 and abs(o.elevation - elevation) <= 3.0 for o in (_sighting(s, d) for d in s.detections_of(CRYSTAL_CLASS)) if o is not None)


async def still_there(run: EndgameRun, sg: CrystalSighting) -> bool | None:
    """Look back along the sighting's own bearing and elevation (:func:`crystal_at`)."""
    return await crystal_at(run, sg.bearing, sg.elevation)


async def confirm_gone(run: EndgameRun, sg: CrystalSighting, point: Vec3 | None, *, retries: int = 3) -> bool | None:
    """Is the shot crystal destroyed? The direction is recomputed from where the player stands
    now (a dodge during the flight moves the player; the crystal's world point is known from
    its pillar). Destroyed only when two readable looks there show no crystal AND a readable
    sweep round that spot shows none on its pillar; False when a crystal is still seen; None
    when nothing readable was seen (never assumed destroyed)."""
    s, pos = await position(run)
    eye = run.mc.eye(pos)
    bearing, elev = direction_to(eye, point) if point is not None else (sg.bearing, sg.elevation)
    there = await crystal_at(run, bearing, elev)
    for _ in range(retries):
        if there is not None:
            break
        await run.mc.wait(4)
        there = await crystal_at(run, bearing, elev)
    if there is not False:
        return None if there is None else False
    await run.mc.wait(4)  # one missed detection is not a destroyed crystal: look twice
    there = await crystal_at(run, bearing, elev)
    if there is not False:
        return None if there is None else False
    sw = await sweep_view(run, pitches=(-elev - 6.0, -elev, -elev + 6.0), step_deg=8.0, center_yaw=bearing, span_deg=32.0)
    if sw.readable == 0:
        return None
    centres = run.efacts.pillar_centres
    for o in sw.sightings:
        if sg.pillar is not None:
            m = match_pillar(eye, o, centres)
            if m is not None and m[0] == sg.pillar:
                return False
        elif angle_between(o.bearing, bearing) <= 4.0 and abs(o.elevation - elev) <= 4.0:
            return False
    return True


async def watch_flight(run: EndgameRun, ticks: int, *, guard: bool = True, keep_out: float | None = None) -> bool:
    """Wait out an arrow's flight while guarding the feet: a breath or fireball cloud reaching
    the player, or health dropping, is stepped out of at once (``keep_out``: escape headings
    that end within this of the fountain are tried last). True when a crystal explosion was
    heard (the subtitle) during the wait."""
    heard = False
    waited = 0
    last_hp = (await run.snap(HUD)).health
    escapes = EscapeCounter(run, "an arrow's flight")
    while waited < ticks:
        step = min(4, ticks - waited)
        await run.mc.wait(step)
        waited += step
        s = await run.snap(HUD, ObsChannel.SUBTITLES)
        if s.subtitle(EXPLODE_SUBTITLE) is not None:
            heard = True
        hp = s.health
        if not guard:
            continue  # on a narrow perch: the caller dodges along its bridge
        if hp is not None and last_hp is not None and hp < last_hp - 0.5:
            escapes.note(await escape_unseen_breath(run, None, keep_out=keep_out))
            hp = (await run.snap(HUD)).health
        else:
            moved = await step_out_of_breath(run, keep_out=keep_out)
            escapes.note(moved)
            if moved is not None:
                hp = (await run.snap(HUD)).health
        last_hp = hp
    return heard


async def let_fireball_land(run: EndgameRun, *, keep_out: float | None = None) -> None:
    """After a crystal falls the dragon answers with a fireball at the shooter: wait for its
    cloud to land, then step out of it (never step early). Health dropping with no cloud in
    view also means a cloud at the feet: back off."""
    waited = 0
    last_hp = (await run.snap(HUD)).health
    while waited < run.ecfg.fireball_watch_ticks:
        s, pos = await position(run)
        await run.m.aim.look_to(Facing(s.facing.yaw if s.facing else 0.0, 70.0), tol_deg=5.0, stepping=False)
        moved = await step_out_of_breath(run, keep_out=keep_out)
        if moved is not None:
            if moved is False:
                await escape_unseen_breath(run, None, keep_out=keep_out)
            return
        hp = (await run.snap(HUD)).health
        if hp is not None and last_hp is not None and hp < last_hp - 0.5:
            await escape_unseen_breath(run, None, keep_out=keep_out)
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


async def shoot_at(run: EndgameRun, item: str, sg: CrystalSighting, *, guard: bool = True, keep_out: float | None = None) -> tuple[bool, int]:
    """Shoot one crystal (retrying with small pitch corrections); (destroyed, shots).

    Destroyed is confirmed by :func:`confirm_gone` from wherever the player stands after the
    flight (the flight is waited out guarding the feet, :func:`watch_flight`: a destroyed
    crystal draws a fireball at the shooter, and a dodge moves the player). An explosion
    heard during the flight is noted but never taken as the proof."""
    s, pos = await position(run)
    eye = run.mc.eye(pos)
    shot = solve_shot(run, eye, sg, item)
    if shot is None:
        run.note(f"no ballistic solution to the crystal at bearing {sg.bearing:.0f}")
        return False, 0
    point = crystal_point(eye, sg, run.efacts.pillar_centres if run.efacts.has("end.pillar_centres") else [])
    shots = 0
    for dp in (0.0, -0.5, 0.5, -1.0, 1.0)[: run.ecfg.shot_retries + 1]:
        s, pos = await position(run)
        here = run.mc.eye(pos)
        if point is not None and here.distance(eye) > 0.5:
            # moved since the sighting (a dodge): aim from here at the same crystal
            b, e = direction_to(here, point)
            moved_sg = CrystalSighting(b, e, sg.distance_est, sg.caged, sg.det, sg.pillar, math.hypot(point.x - here.x, point.z - here.z))
            nshot = solve_shot(run, here, moved_sg, item)
            if nshot is None:
                return False, shots
            shot, eye, sg = nshot, here, moved_sg
        tryshot = Shot(shot.yaw, shot.pitch + dp, shot.horizontal, shot.height, shot.flight_ticks)
        if not await fire(run, item, tryshot, sg):
            run.note(f"no shot along bearing {sg.bearing:.0f} (the aim was refused or the bow not drawn)")
            return False, shots
        shots += 1
        heard = await watch_flight(run, tryshot.flight_ticks, guard=guard, keep_out=keep_out)
        gone = await confirm_gone(run, sg, point)
        if gone is True:
            return True, shots
        if gone is None:
            run.note(f"crystal at bearing {sg.bearing:.0f}: the look back was unreadable{' (an explosion was heard)' if heard else ''}; not counted as destroyed")
            return False, shots
    return False, shots


# --- endgame.shoot_crystals -------------------------------------------------------------------------------------------


class ShootParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stations: int = Field(6, ge=1, le=12)


def crystal_book(run: EndgameRun) -> CrystalBook:
    """The crystal book of this End visit: this run's memory, else the pillars recorded standing,
    caged or destroyed by earlier calls (``WAYPOINT`` entries with the ``end_crystal_pillar``
    attr, latest per pillar)."""
    book = CrystalBook(run.efacts.pillar_centres)
    mem = memory_for(run).crystals
    states: dict[int, tuple[str, bool]] = dict(mem)
    if not states:
        latest: dict[int, tuple[float, str, bool]] = {}
        for e in entries(run.view, CoordKind.WAYPOINT, Dimension.END):
            idx = e.attrs.get(CRYSTAL_ATTR)
            if not isinstance(idx, int) or not 0 <= idx < len(book.centres):
                continue
            key = (e.stamp.tick if e.stamp.tick is not None else -1) + e.stamp.wall * 1e-9
            if idx not in latest or key >= latest[idx][0]:
                latest[idx] = (key, str(e.attrs.get("state", "")), bool(e.attrs.get("caged", False)))
        states = {i: (st, cg) for i, (_, st, cg) in latest.items()}
    for idx, (state, caged) in states.items():
        if state == "destroyed":
            book.gone(idx)
        elif state == "standing":
            book.see(idx, caged)
    book.climb_only |= {i for i in memory_for(run).climb_only if i not in book.destroyed}
    return book


def record_pillar(run: EndgameRun, snap: Snapshot, book: CrystalBook, idx: int, state: str) -> None:
    """Keep the pillar's crystal state (``standing`` / ``destroyed``) in the run memory and
    propose it to the coordinate book."""
    memory_for(run).crystals[idx] = (state, idx in book.caged)
    cx, cz = book.centres[idx]
    propose(run, snap, CoordKind.WAYPOINT, Vec3(cx, 0.0, cz), {CRYSTAL_ATTR: idx, "state": state, "caged": idx in book.caged})


async def _recover(run: EndgameRun, *, keep_out: float | None = None) -> None:
    """After a hit from the dragon (a pass, a fireball cloud): leave the cloud (seen, or not seen:
    back off), and at or below the retreat health eat and wait, stepping out of any new cloud,
    until natural regeneration brings health back to ``resume_health_hp`` (a fight at low
    health is not resumed). Escapes that keep failing stop with ``endgame.breath_blocked``."""
    escapes = EscapeCounter(run, "the recovery")
    moved = await step_out_of_breath(run, keep_out=keep_out)
    if moved is None:
        moved = await escape_unseen_breath(run, None, keep_out=keep_out)
    escapes.note(moved)
    cfg = run.ecfg
    hp = (await run.snap(HUD)).health
    if hp is None or hp > cfg.retreat_health_hp:
        return
    waited = 0
    while waited < cfg.recover_max_ticks:
        await eat_if_needed(run, below_hunger=19, low_health=run.efacts.max_health)
        escapes.note(await step_out_of_breath(run, keep_out=keep_out))
        hp = (await run.snap(HUD)).health
        if hp is not None and hp >= cfg.resume_health_hp:
            return
        await run.mc.wait(20)
        waited += 20


async def walk_island(run: EndgameRun, tx: float, tz: float, *, tol: float = 2.0, hits: int = 4) -> bool:
    """``end_walk`` that survives the dragon's attention: a hit while walking (``motor.took_damage``)
    is answered by :func:`_recover` and the walk resumes, up to ``hits`` times."""
    for _ in range(hits + 1):
        try:
            return await end_walk(run, tx, tz, tol=tol)
        except SkillFailure as f:
            if f.reason != "motor.took_damage":
                raise
            run.note(f"hit while walking: {f.detail}")
            await _recover(run, keep_out=run.ecfg.fountain_exclusion_blocks)
    return False


async def go_station(run: EndgameRun, angle: float, radius: float) -> bool:
    """Walk to the station at polar ``angle`` on the circle of ``radius`` round the fountain,
    along the circle (never across the fountain); True when there."""
    cfg = run.ecfg
    c = run.efacts.exit_center_xz
    s, pos = await position(run)
    here = angle_of(pos.x - c[0], pos.z - c[1])
    if abs(math.hypot(pos.x - c[0], pos.z - c[1]) - radius) > 4.0:
        rx, rz = on_circle(here, radius, c)
        await walk_island(run, rx, rz, tol=2.5)
    ok = True
    for tx, tz in arc_waypoints(here, angle, radius, step_deg=30.0, center=c):
        ok = False
        for inset in (0.0, 6.0, 10.0):
            # a pillar or a mound in the way: the same bearing a few blocks farther in
            wx, wz = on_circle(angle_of(tx - c[0], tz - c[1]), radius - inset, c)
            if await walk_island(run, wx, wz, tol=2.5):
                ok = True
                break
        if not ok:
            run.note(f"station at {angle:.0f} deg not reached ({run.data.get('last_walk', '')})")
            break
    s, pos = await position(run)
    return ok and math.hypot(pos.x - c[0], pos.z - c[1]) > cfg.fountain_exclusion_blocks


def next_station(book: CrystalBook, here_angle: float, visited: list[float], center: tuple[float, float]) -> float | None:
    """Polar angle of the next station: across the island from the pending pillar (never seen, or
    standing and uncaged), turned half a pillar spacing so it stands between two pillars (the
    pillars stand in opposite pairs), the one nearest along the circle, skipping stations
    within 20 degrees of one already used."""
    pending = book.unseen | (book.standing - book.caged)
    half = 180.0 / max(1, len(book.centres))  # half the pillar spacing: between two pillars
    cands = []
    for i in pending:
        a = wrap_degrees(opposite_station_angle(book.centres[i], center) + half)
        if all(angle_between(a, v) > 20.0 for v in visited):
            cands.append((angle_between(a, here_angle), a))
    return min(cands)[1] if cands else None


def _note_sightings(run: EndgameRun, snap: Snapshot, eye: Vec3, sightings: list[CrystalSighting], book: CrystalBook) -> list[tuple[int, CrystalSighting]]:
    """Record every sighting on its pillar (standing; a sighting on a pillar recorded destroyed
    revives it: that record was wrong). Returns the (pillar, sighting) pairs."""
    out: list[tuple[int, CrystalSighting]] = []
    for sg in sightings:
        idx = sighting_pillar(run, eye, sg, book)
        if idx is None:
            continue
        if idx in book.destroyed:
            run.note(f"crystal seen again on pillar {idx}, recorded destroyed: standing")
            book.revive(idx, sg.caged)
        else:
            book.see(idx, sg.caged)
        record_pillar(run, snap, book, idx, "standing")
        out.append((idx, sg))
    return out


async def _shoot_station(run: EndgameRun, item: str, book: CrystalBook, budget: int, *, radius: float) -> tuple[int, CrystalSweep]:
    """Shoot every uncaged crystal in view from here, nearest first. The view is swept again
    before every shot: a fallen crystal's fireball moves the player, and a bearing measured
    from where the player stood before is no aim. Every shot is made from beyond the fountain
    exclusion radius: a dodge that ended inside it walks back out to the station circle first.
    A crystal missed (or whose aim was refused: an enderman in the line) is not tried again
    from this station. Returns the shots fired and the station's sweep readability."""
    cfg = run.ecfg
    c = run.efacts.exit_center_xz
    keep_out = cfg.fountain_exclusion_blocks
    shots = 0
    tried: set[int] = set()
    seen_all = CrystalSweep([])
    for _ in range(len(book.centres) * 2):
        if shots >= budget:
            break
        s, pos = await position(run)
        if math.hypot(pos.x - c[0], pos.z - c[1]) <= keep_out:
            here = angle_of(pos.x - c[0], pos.z - c[1])
            if not await go_station(run, here, radius):
                run.note("pushed inside the fountain exclusion and could not walk back out: station ended")
                break
        sw = await sweep_view(run)
        seen_all.add(sw)
        s, pos = await position(run)
        eye = run.mc.eye(pos)
        targets = [(idx, sg) for idx, sg in _note_sightings(run, s, eye, sw.sightings, book) if not sg.caged and idx not in tried]
        if not targets:
            break
        idx, sg = min(targets, key=lambda t: t[1].horizontal if t[1].horizontal is not None else (t[1].distance_est or 99.0))
        tried.add(idx)
        try:
            ok, n = await shoot_at(run, item, sg, keep_out=keep_out)
        except SkillFailure as f:
            if f.reason != "motor.took_damage":
                raise
            await _recover(run, keep_out=keep_out)
            continue
        shots += n
        if not ok:
            continue
        book.gone(idx)
        s2 = await run.snap(F3, ObsChannel.DETECTIONS)
        record_pillar(run, s2, book, idx, "destroyed")
        run.add_evidence([s2.detection_evidence(f"crystal on pillar {idx} (bearing {sg.bearing:.1f}) gone after {n} shots") or s2.f3_evidence("crystal gone")])
        run.emit(CrystalDestroyed, bearing=sg.bearing, caged=False, shots=n)
        await let_fireball_land(run, keep_out=keep_out)
        hp = (await run.snap(HUD)).health
        if hp is not None and hp <= cfg.retreat_health_hp:
            await _recover(run, keep_out=keep_out)
    return shots, seen_all


def climb_candidates(run: EndgameRun, book: CrystalBook, looked: set[int]) -> set[int]:
    """Pillars left to ``endgame.caged_crystal``: caged crystals standing, and (only with the
    ``climb_hidden_towers`` opt-in) pillars never seen from the ground although looked for."""
    out = book.caged & book.standing
    if run.ecfg.climb_hidden_towers:
        out |= (looked & book.unseen) | (book.climb_only & book.standing)
    return out


async def _shoot(run: EndgameRun, p: ShootParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    item, have = await _ammo(run)
    book = crystal_book(run)
    c = run.efacts.exit_center_xz
    radius = max(cfg.fountain_exclusion_blocks + 4.0, run.efacts.ring_radius - cfg.station_ring_margin_blocks)
    shots_total = 0
    visited: list[float] = []  # stations tried (never chosen again)
    looked_from: list[float] = []  # stations whose sweeps were mostly readable
    sweeps = CrystalSweep([])
    for k in range(p.stations):
        pending = book.unseen | (book.standing - book.caged)
        if k > 0 and (not pending or shots_total >= have - 2):
            break
        s, pos = await position(run)
        here = angle_of(pos.x - c[0], pos.z - c[1])
        if not (k == 0 and math.hypot(pos.x - c[0], pos.z - c[1]) > cfg.fountain_exclusion_blocks + 1.0):
            target = next_station(book, here, visited, c) if pending else here
            if target is None:
                break
            if pending:
                visited.append(target)
            if not await go_station(run, target, radius):
                continue
        s, pos = await position(run)
        if math.hypot(pos.x - c[0], pos.z - c[1]) <= cfg.fountain_exclusion_blocks:
            raise SkillFailure("endgame.too_close_to_fountain", "no station beyond the fountain exclusion radius", partial=bool(run.evidence))
        n, sw = await _shoot_station(run, item, book, max(0, have - 2 - shots_total), radius=radius)
        shots_total += n
        sweeps.add(sw)
        here = angle_of(pos.x - c[0], pos.z - c[1])
        visited.append(here)
        if sw.mostly_readable:
            looked_from.append(here)
        else:
            run.note(f"station at {here:.0f} deg: {sw.readable} of {sw.looks} looks readable; not counted as looked from")
    if sweeps.readable == 0:
        raise SkillFailure("core.unavailable", f"crystal detections unreadable ({sweeps.looks} looks)", partial=bool(run.evidence))
    if sweeps.snap is not None:
        run.add_evidence([sweeps.snap.detection_evidence(f"crystal sweeps: {sweeps.readable} of {sweeps.looks} looks readable")])
    open_left = sorted(book.standing - book.caged)
    unseen = sorted(book.unseen)
    # a pillar never seen from a station across the island from it (read from there) holds its
    # crystal over a top too wide to be seen from the ground, or none at all: unknown either way
    looked = {i for i in unseen if any(angle_between(opposite_station_angle(book.centres[i], c), v) <= 25.0 for v in looked_from)}
    climb = sorted(climb_candidates(run, book, looked))
    complete = not unseen
    run.emit(CrystalsCounted, alive=len(book.standing) + len(unseen), destroyed_total=len(book.destroyed), complete=complete)
    run.data.update({"destroyed": sorted(book.destroyed), "shots": shots_total, "open_left": open_left, "caged": sorted(book.caged & book.standing), "unseen": unseen, "looked": sorted(looked), "climb": climb, "projectile": item})
    if not book.alive:
        raise SkillFailure("endgame.no_crystal_visible", f"no crystal ever sighted ({sweeps.readable} readable looks): nothing is claimed")
    if complete and not book.standing:
        return run.succeeded(f"every crystal down ({len(book.destroyed)} pillars) after {shots_total} {item.split(':')[1]}s")
    not_climbable = sorted(set(unseen) - set(climb))
    raise SkillFailure(
        "endgame.crystals_remaining",
        f"standing uncaged {open_left}; for the climb {climb}; never seen from the ground {not_climbable} after {shots_total} shots",
        partial=bool(run.evidence),
    )


SHOOT_CRYSTALS = EndgameSkill(
    endgame_spec(
        NAME_SHOOT,
        "Shoot the uncaged End crystals with a bow (32+ arrows) or snowballs from beyond 20 blocks of the fountain",
        ShootParams,
        6000,
        24000,
        tags=("unsneaked_move_near_edge",),
        risk=RiskClass.MEDIUM,
        phases=("dragon",),
        milestones=("dragon.crystals_cleared",),
        dimension=Dimension.END,
    ),
    _shoot,
)


# --- endgame.caged_crystal ----------------------------------------------------------------------------------------------


class CagedParams(BaseModel):
    """``bearing``: a caged crystal in view on this bearing; ``pillar``: the tower by its index in
    ``end.pillar_centres``. Neither: the nearest tower whose crystal is caged or was never seen
    from the ground."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bearing: float | None = Field(None, ge=-180.0, le=180.0)
    pillar: int | None = Field(None, ge=0, le=31)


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


async def _take_water_back(run: EndgameRun, cell: BlockPos) -> bool:
    """Fill the empty bucket from the water source in ``cell`` (the targeted fluid must be that
    cell); True when the bucket was used on it."""
    s = await run.snap(HUD)
    if s.hotbar_index_of(WATER_BUCKET, any_variant=True) is not None and s.hotbar_index_of(BUCKET, any_variant=True) is None:
        return False  # the water was never placed
    if not run.keep(await run.m.items.select(BUCKET)).ok:
        return False
    for dy in (0.5, 0.2, 0.8):
        await run.m.aim.look_at_point(Vec3(cell.x + 0.5, cell.y + dy, cell.z + 0.5))
        sf = await run.snap(F3)
        tf = sf.targeted_fluid
        if tf is not None and tf[0] == cell and "water" in tf[1]:
            return run.keep(await run.m.items.use(1)).ok
    return False


async def _deepen_landing(run: EndgameRun, floor: BlockPos) -> int:
    """Turn the water on ``floor`` into a column: break ``floor`` and the block under it (from
    beside, never underfoot) so the source on top flows down into the hole. A deep column
    catches a long fall whatever the fall speed; one block of water may be fallen through.
    Returns the water depth now verified (1 to 3)."""
    tool = await first_owned(run, PICKAXES)
    depth = 1
    for k in (0, 1):
        cell = floor.offset(0, -k, 0)
        pr = await run.m.blocks.probe(cell)
        if pr.state is not CellState.SOLID or pr.block_id in (OBSIDIAN, BEDROCK_ID):
            break
        if not run.keep(await run.m.blocks.break_target(cell, tool=tool)).ok:
            break
        await run.mc.wait(12)  # the water flows down one level per update
        await run.m.aim.look_at_point(Vec3(cell.x + 0.5, cell.y + 0.5, cell.z + 0.5))
        sf = await run.snap(F3)
        tf = sf.targeted_fluid
        if tf is None or "water" not in tf[1] or (tf[0].x, tf[0].z) != (cell.x, cell.z):
            break
        depth += 1
    return depth


async def _prepare_landing(run: EndgameRun, here: BlockPos, toward: Heading, *, inside: "Callable[[BlockPos], bool] | None" = None) -> tuple[BlockPos, int] | None:
    """Water at the base of the climb, beside the climb column (to its right or left: the cell
    behind it is under the bridge from a caged top), the side farther from the fountain first
    (the sideways bridge from an open top then goes the inner way, inside the pillar ring): the
    landing cell must be open at feet and head height on solid ground. The water is verified on
    the F3 targeted fluid, then deepened into a column. Returns (water cell, depth) or ``None``
    when neither side took the water."""
    fx, fz = run.efacts.exit_center_xz
    sides = sorted((toward.right, toward.left), key=lambda h: -math.hypot(h.step(here).x + 0.5 - fx, h.step(here).z + 0.5 - fz))
    for side in sides:
        cell = side.step(here)
        if inside is not None and not inside(cell):
            continue
        feet, head, floor = [await run.m.blocks.probe(c) for c in (cell, cell.offset(0, 1, 0), cell.offset(0, -1, 0))]
        if feet.state is not CellState.EMPTY or head.state is not CellState.EMPTY or floor.state is not CellState.SOLID:
            continue
        if await _place_water(run, cell.offset(0, -1, 0)):
            depth = await _deepen_landing(run, cell.offset(0, -1, 0))
            return cell, depth
        await _take_water_back(run, cell)
    return None


async def _climb_out(run: EndgameRun, water: BlockPos, away: Heading) -> bool:
    """After landing in the water column: swim up and step out onto the ground ``away`` from the
    climb pillar (short pulses, F3 read after each), then take the water back into the bucket
    (the targeted fluid must be the source cell). True when standing on the ground beside the
    column."""
    await run.m.aim.look_to(Facing(away.yaw, 0.0), tol_deg=4.0, stepping=False)
    for _ in range(30):
        s, pos = await position(run)
        fb = feet_block(pos)
        if fb.y >= water.y and (fb.x, fb.z) != (water.x, water.z) and math.hypot(pos.x - (water.x + 0.5), pos.z - (water.z + 0.5)) >= 0.9:
            break
        await run.mc.move(KeyState(forward=True, jump=True), 3)
    await run.mc.release()
    s = await run.mc.settle(6)
    s, pos = await position(run)
    fb = feet_block(pos)
    out = fb.y >= water.y and (fb.x, fb.z) != (water.x, water.z)
    if not out:
        return False
    await _take_water_back(run, water)
    return True


@dataclass
class Perch:
    """The climb: the pillar column's top cell (feet), the bridge end (feet), the water cell at
    the base and the tower (centre column, index)."""

    column: BlockPos
    end: BlockPos
    water: BlockPos
    tower: tuple[float, float]
    pillar: int


def in_ring(run: EndgameRun, x: float, z: float, *, margin: float = 0.0) -> bool:
    """(x, z) lies at least ``margin`` inside the pillar ring radius (fact ``end.pillars``)."""
    c = run.efacts.exit_center_xz
    return math.hypot(x - c[0], z - c[1]) <= run.efacts.ring_radius - margin


def pick_tower(book: CrystalBook, here: Vec3, *, pillar: int | None = None, caged_seen: list[int] | None = None, include_unseen: bool = False) -> int | None:
    """The tower to climb: the requested one (when caged, or never seen with
    ``include_unseen``), else the nearest whose crystal is caged and still standing (or, with
    ``include_unseen``, never seen from the ground); ``None`` when no tower qualifies."""
    climbable = (book.caged & book.standing) | set(caged_seen or ()) | ((book.unseen | (book.climb_only & book.standing)) if include_unseen else set())
    if pillar is not None:
        ok = 0 <= pillar < len(book.centres) and pillar not in book.destroyed and pillar in climbable
        return pillar if ok else None
    pending = climbable - book.destroyed
    if not pending:
        return None
    return min(pending, key=lambda i: math.hypot(book.centres[i][0] - here.x, book.centres[i][1] - here.z))


async def _tower_side(run: EndgameRun, feet: BlockPos, toward: Heading) -> tuple[str, BlockPos | None]:
    """What lies toward the tower at feet level: ``tower`` (a solid cell within three cells),
    ``bars`` (iron bars: a caged top reached) or ``above`` (only air: the feet are above the
    top surface); ``unknown`` fails closed. Returns the state and the first non-empty cell."""
    for k in (1, 2, 3):
        c = toward.step(feet, k)
        pr = await run.m.blocks.probe(c)
        if pr.state is CellState.UNKNOWN:
            return "unknown", None
        if pr.state is CellState.EMPTY:
            continue
        if pr.block_id == BARS_ID:
            return "bars", c
        return "tower", c
    return "above", None


def climb_ceiling(run: EndgameRun) -> int:
    """Highest feet y the climb may reach: the highest caged top (fact ``end.pillars``) plus
    ``climb_top_margin_blocks``; with the ``climb_hidden_towers`` opt-in, the tallest top (fact
    ``end.pillar_top_y``) plus the margin."""
    top = run.efacts.pillar_top_max if run.ecfg.climb_hidden_towers else max(run.efacts.caged_tops)
    return top + 1 + run.ecfg.climb_top_margin_blocks


async def _climb(run: EndgameRun, blocks: str, budget: int, toward: Heading, *, ceiling: int) -> tuple[str, int]:
    """Pillar up beside the tower until the cells toward it at feet level are no longer the
    tower (the top surface or the cage is reached). Four blocks at a time while the tower cell
    four levels up is still obsidian, else one at a time, so a cage is met at its lowest bar
    rather than climbed past. Never past ``ceiling`` (feet y): a tower still rising there is
    not one this skill climbs (``endgame.caged_setup_failed``). Returns (state, placed)."""
    placed = 0
    while True:
        s, pos = await position(run)
        state, cell = await _tower_side(run, feet_block(pos), toward)
        if state != "tower" or cell is None:
            return state, placed
        ahead = await run.m.blocks.probe(cell.offset(0, 4, 0))
        step = 4 if ahead.state is CellState.SOLID and ahead.block_id != BARS_ID else 1
        n = min(step, budget - placed, ceiling - feet_block(pos).y)
        if ceiling - feet_block(pos).y <= 0:
            raise SkillFailure("endgame.caged_setup_failed", f"the tower still rises at feet y {feet_block(pos).y}: above the climb ceiling {ceiling}", partial=bool(run.evidence))
        if n <= 0:
            raise SkillFailure("endgame.caged_setup_failed", f"out of blocks after climbing {placed}", partial=bool(run.evidence))
        r = run.keep(await run.m.move.pillar_up(n, blocks, allow_in_end=True))
        placed += int(r.data.get("placed", 0) or 0)
        if not r.ok:
            if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            if not r.data.get("placed"):
                raise SkillFailure("endgame.caged_setup_failed", f"climb: {r.reason} {r.detail}", partial=bool(run.evidence))


async def _open_cage(run: EndgameRun, feet: BlockPos, toward: Heading) -> BlockPos | None:
    """Break a window in the cage toward the crystal: the bars of the first bar plane toward
    the tower, one cell either side of the climb column's line, at feet and head level (the
    shot from the bridge end crosses that plane within a block and a half of the line).
    Returns the middle head-level cell, ``None`` when no bar could be broken."""
    plane = None
    for k in (1, 2, 3):
        c = toward.step(feet, k)
        states = [await run.m.blocks.probe(c.offset(0, dy, 0)) for dy in (0, 1)]
        if any(pr.state is CellState.SOLID and pr.block_id == BARS_ID for pr in states):
            plane = k
            break
        if any(pr.state is not CellState.EMPTY for pr in states):
            return None
    if plane is None:
        return None
    middle = toward.step(feet, plane)
    side = toward.right
    tool = await first_owned(run, PICKAXES)
    opened = 0
    for lat in (0, 1, -1):
        for dy in (1, 0):
            cell = middle.offset(side.dx * lat, dy, side.dz * lat)
            pr = await run.m.blocks.probe(cell)
            if pr.state is CellState.SOLID and pr.block_id == BARS_ID and run.keep(await run.m.blocks.break_target(cell, tool=tool)).ok:
                opened += 1
    return middle.offset(0, 1, 0) if opened else None


async def _goto_cell(run: EndgameRun, cell: BlockPos, *, hurry: bool = False) -> bool:
    """Walk along the bridge to ``cell`` (feet), sneaking unless ``hurry`` (dodging a fireball:
    the bridge is straight and the walk still stops before any drop)."""
    s, pos = await position(run)
    r = run.keep(await run.m.move.walk_to(Vec3(cell.x + 0.5, pos.y, cell.z + 0.5), 0.3, sneak=not hurry))
    if r.reason == "core.death":
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    s, pos = await position(run)
    return feet_block(pos).x == cell.x and feet_block(pos).z == cell.z


async def _cloud_near(run: EndgameRun, cell: BlockPos) -> bool:
    """A breath or fireball cloud in view within its radius (plus margin) of ``cell``."""
    s = await run.snap(F3, ObsChannel.DETECTIONS)
    return any(math.hypot(c.x - (cell.x + 0.5), c.z - (cell.z + 0.5)) <= r + run.ecfg.breath_margin_blocks for c, r in _clouds(run, s))


def _clouds(run: EndgameRun, snap: Snapshot) -> list[tuple[Vec3, float]]:
    from .dragon import _breath_clouds

    return _breath_clouds(run, snap)


async def _shoot_from_perch(run: EndgameRun, item: str, perch: Perch, book: CrystalBook, budget: int) -> int:
    """From the bridge end and the column (dodging between them), shoot every other tower's
    crystal in view, then this tower's from the bridge end. After each crystal falls the
    player moves to the other spot at once: the answering fireball lands where the shot was
    made. Returns the shots fired."""
    shots = 0
    spots = (perch.end, perch.column)
    at = 0
    missed: set[int] = set()
    for _round in range(len(book.centres) + 2):
        here = spots[at]
        if await _cloud_near(run, here):
            at = 1 - at
            await _goto_cell(run, spots[at], hurry=True)
            continue
        sw = await sweep_view(run, pitches=(0.0, 12.0, -12.0), step_deg=20.0)
        s, pos = await position(run)
        eye = run.mc.eye(pos)
        remote: list[tuple[int, CrystalSighting]] = []
        own: CrystalSighting | None = None
        for idx, sg in _note_sightings(run, s, eye, sw.sightings, book):
            if idx == perch.pillar:
                own = sg
            elif not sg.caged and idx not in missed:
                remote.append((idx, sg))
        target: tuple[int, CrystalSighting] | None = None
        if remote:
            target = min(remote, key=lambda t: t[1].distance_est or 99.0)
        elif own is not None and at == 0:
            target = (perch.pillar, own)
        elif own is not None:
            at = 0
            await _goto_cell(run, perch.end)
            continue
        if target is None or shots >= budget:
            return shots
        idx, sg = target
        ok, n = await shoot_at(run, item, sg, guard=False)
        shots += n
        if not ok:
            if idx == perch.pillar:
                return shots
            missed.add(idx)
            book.alive[idx] = True
            book.climb_only.add(idx)  # not shootable from here either: leave it to another climb
            memory_for(run).climb_only.add(idx)
            continue
        book.gone(idx)
        s2 = await run.snap(F3, ObsChannel.DETECTIONS)
        record_pillar(run, s2, book, idx, "destroyed")
        run.add_evidence([s2.detection_evidence(f"crystal on pillar {idx} gone ({n} shots from the climb)") or s2.f3_evidence("crystal gone")])
        run.emit(CrystalDestroyed, bearing=sg.bearing, caged=idx == perch.pillar, shots=n)
        if idx == perch.pillar:
            return shots
        at = 1 - at
        await _goto_cell(run, spots[at], hurry=True)
    return shots


async def _descend(run: EndgameRun, perch: Perch) -> bool:
    """Back to the column and step off into the water column at the base; then swim out and
    take the water back. True when standing on the ground again (alive)."""
    await _goto_cell(run, perch.column, hurry=True)
    s, pos = await position(run)
    # the whole hitbox over the water column: a looser tolerance can stop with it still over the
    # column top (the player stays up) or land it half beside the water (fall damage)
    run.keep(await run.m.move.walk_to(Vec3(perch.water.x + 0.5, pos.y, perch.water.z + 0.5), column_fit_tol(run.mc.facts.player_width), sneak=False, allow_drop=True))
    s = await run.mc.settle(60)
    if s.dead:
        raise SkillFailure("core.death", "died coming down from the climb")
    s, pos = await position(run)
    down = pos.y <= perch.water.y + 1.5
    if down:
        # out of the column on the side away from the climb (the water is beside the column;
        # after an aborted bridge the column read may be a cell or two off: the bearing decides)
        away = Heading.from_yaw(bearing_to(perch.column.x + 0.5, perch.column.z + 0.5, perch.water.x + 0.5, perch.water.z + 0.5))
        if not await _climb_out(run, perch.water, away):
            run.note("still in the water column after the descent")
    run.emit(PillarClimbSetup, water_at_base=False, water_cell=None)
    return down


def bridge_plan(caged: bool, toward: Heading, distance: float, safe: float, min_blocks: int, *, water_side: Heading | None = None, standoff: float = 0.0, side: Heading | None = None) -> tuple[Heading, int]:
    """Direction and length of the bridge at the top of a climb: from a caged top straight back
    from the tower (``safe - distance`` more blocks, and at least ``standoff`` back from the
    window), else sideways (the hypotenuse reaches the safe distance), on the side away from
    the water at the base (the way down must stay open) unless ``side`` is given; never
    shorter than ``min_blocks`` (the two dodge spots)."""
    if caged:
        return toward.opposite, max(min_blocks, int(math.ceil(max(safe - distance, standoff))) + 1)
    across = math.sqrt(max(0.0, safe * safe - distance * distance))
    direction = side if side is not None else (toward.left if water_side is toward.right else toward.right)
    return direction, max(min_blocks, int(math.ceil(across)) + 1)


async def setup_climb(run: EndgameRun, tower: tuple[float, float]) -> tuple[BlockPos, Heading, BlockPos, int] | None:
    """Stand next to the tower and put verified water at the base of the climb.

    Spots lie along an axis (X or Z) from the tower centre, so the cells straight toward the
    tower meet its disc whatever its radius: the axis toward the fountain first, then the two
    across it, the nearest open spot on each. Only spots (and their water cells) inside the
    pillar ring count: the climb never leaves the ring (``gate.end.inside_pillar_ring``). A
    spot counts when the tower is beside it, the player can centre on it (the climb starts
    centred) and a cell beside it takes the water. Returns (feet cell, heading toward the
    tower, water cell, water depth) or ``None``."""
    c = run.efacts.exit_center_xz
    inward = Heading.from_yaw(bearing_to(tower[0], tower[1], c[0], c[1]))
    for axis in (inward, inward.left, inward.right):
        toward = axis.opposite
        for off in (3.0, 4.0, 5.0, 6.0, 7.0):
            sx, sz = tower[0] + 0.5 + axis.dx * off, tower[1] + 0.5 + axis.dz * off
            if not in_ring(run, sx, sz, margin=1.5):
                continue
            if not await walk_island(run, sx, sz, tol=0.5):
                continue
            s, pos = await position(run)
            here = feet_block(pos)
            state, _ = await _tower_side(run, here, toward)
            if state != "tower":
                continue
            if not run.keep(await run.m.move.center(here)).ok:
                run.note(f"cannot centre at {here}")
                continue
            landing = await _prepare_landing(run, here, toward, inside=lambda cell: in_ring(run, cell.x + 0.5, cell.z + 0.5, margin=0.5))
            if landing is not None:
                return here, toward, landing[0], landing[1]
            break  # this axis has no landing cell: try the next axis
    return None


async def _caged(run: EndgameRun, p: CagedParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.END)
    item, have = await _ammo(run)
    counts = await inventory_counts(run)
    if counts.get(WATER_BUCKET, 0) <= 0:
        raise SkillFailure("endgame.caged_setup_failed", "no water bucket for the base of the climb")
    blocks = next((b for b in run.cfg.building_blocks if counts.get(b, 0) >= cfg.climb_min_blocks), None)
    if blocks is None:
        raise SkillFailure("endgame.missing_items", f"fewer than {cfg.climb_min_blocks} blocks to climb beside the tower")
    budget = counts.get(blocks, 0)
    book = crystal_book(run)
    sw = await sweep_view(run)
    if sw.readable == 0:
        raise SkillFailure("core.unavailable", f"crystal detections unreadable ({sw.looks} looks)")
    s, pos = await position(run)
    eye = run.mc.eye(pos)
    caged_seen: list[int] = []
    for idx, sg in _note_sightings(run, s, eye, sw.sightings, book):
        if sg.caged and (p.bearing is None or angle_between(sg.bearing, p.bearing) <= 10.0):
            caged_seen.append(idx)
    if p.bearing is not None and not caged_seen and p.pillar is None:
        raise SkillFailure("endgame.no_crystal_visible", f"no caged crystal in view near bearing {p.bearing:.0f}")
    idx = pick_tower(book, pos, pillar=p.pillar, caged_seen=caged_seen if p.bearing is not None else None, include_unseen=cfg.climb_hidden_towers)
    if idx is None:
        if book.cleared:
            run.add_evidence([sw.snap.detection_evidence("no crystal in view; every pillar recorded destroyed") if sw.snap is not None else s.f3_evidence("every pillar recorded destroyed")])
            return run.succeeded("every crystal is down: no tower left to climb")
        raise SkillFailure("endgame.crystals_remaining", f"no tower this skill may climb; standing {sorted(book.standing)}, never seen {sorted(book.unseen)}{' (hidden towers are climbed only with climb_hidden_towers)' if book.unseen and not cfg.climb_hidden_towers else ''}")
    tower = book.centres[idx]
    ceiling = climb_ceiling(run)
    # 1.-2. stand next to the tower and put verified water at the base (setup_climb)
    site = await setup_climb(run, tower)
    if site is None:
        raise SkillFailure("endgame.caged_setup_failed", f"no spot inside the ring beside the tower at {tower[0]:.0f},{tower[1]:.0f} took the climb and the water", partial=bool(run.evidence))
    here, toward, water, depth = site
    run.emit(PillarClimbSetup, water_at_base=True, water_cell=(water.x, water.y, water.z))
    run.add_evidence([(await run.snap(F3)).f3_evidence(f"water at the base {water} ({depth} deep)")])
    run.data["water_depth"] = depth
    shots = 0
    perch: Perch | None = None
    try:
        # 3. climb beside the tower to its top surface (or the cage), never past the ceiling
        state, placed = await _climb(run, blocks, budget - cfg.climb_bridge_blocks, toward, ceiling=ceiling)
        if state == "unknown":
            raise SkillFailure("endgame.caged_setup_failed", "the tower's side could not be read during the climb", partial=bool(run.evidence))
        s, pos = await position(run)
        column = feet_block(pos)
        # 4. a caged top: open one window toward the crystal
        if state == "bars" and await _open_cage(run, column, toward) is None:
            raise SkillFailure("endgame.cage_not_opened", "no iron bar broken toward the crystal", partial=bool(run.evidence))
        # 5. a bridge to the crystal blast's safe distance: straight back from a cage (the shot
        # goes through the window), else sideways along the ring (out of the dragon's glide
        # toward the fountain, which an inward bridge would reach into); its far end stays
        # inside the pillar ring
        hp = (await run.snap(HUD)).health
        margin = cfg.crystal_explosion_margin_hp if hp is None else max(cfg.crystal_explosion_margin_hp, hp - cfg.crystal_max_damage_hp)
        safe = run.efacts.explosion_safe_distance(run.efacts.crystal_explosion_power, hp=hp, margin_hp=margin)
        cdist = math.hypot(pos.x - (tower[0] + 0.5), pos.z - (tower[1] + 0.5))
        water_side = Heading.of_delta(water.x - here.x, water.z - here.z)
        plan = None
        # sideways (away from the water) first; an inward bridge (toward the fountain, into the
        # dragon's glide) only when no sideways one stays inside the ring
        for caged_like, side in ((state == "bars", None), (False, toward.left), (False, toward.right), (True, None)):
            bridge_dir, back = bridge_plan(caged_like, toward, cdist, safe, cfg.climb_dodge_blocks, water_side=water_side, standoff=cfg.caged_standoff_blocks, side=side)
            if bridge_dir is water_side:
                continue
            end_cell = bridge_dir.step(column, back)
            if in_ring(run, end_cell.x + 0.5, end_cell.z + 0.5, margin=0.5):
                plan = (bridge_dir, back)
                break
        if plan is None:
            raise SkillFailure("endgame.caged_setup_failed", "no bridge from the top stays inside the pillar ring", partial=bool(run.evidence))
        bridge_dir, back = plan
        br = run.keep(await run.m.move.sneak_bridge(bridge_dir, back, blocks, stop_at_ground=False))
        if not br.ok:
            raise SkillFailure("endgame.caged_setup_failed", f"bridge back: {br.reason}", partial=bool(run.evidence))
        s, pos = await position(run)
        perch = Perch(column, feet_block(pos), water, tower, idx)
        run.data.update({"tower": tower, "pillar": idx, "climbed": placed, "bridge": back, "top_feet_y": column.y, "ceiling": ceiling})
        # 6. shoot from up here: the other towers' crystals first, this tower's last
        shots = await _shoot_from_perch(run, item, perch, book, max(0, have - 2))
    finally:
        # 7. down into the water (always: never stay on the pillar while the dragon flies)
        if perch is not None:
            down = await _descend(run, perch)
        else:
            s, pos = await position(run)
            down = pos.y <= water.y + 1.5
            if not down:
                fake = Perch(feet_block(pos), feet_block(pos), water, tower, idx)
                down = await _descend(run, fake)
            else:
                await _take_water_back(run, water)
                run.emit(PillarClimbSetup, water_at_base=False, water_cell=None)
    s = await run.snap(F3)
    run.emit(CrystalsCounted, alive=len(book.standing) + len(book.unseen), destroyed_total=len(book.destroyed), complete=not book.unseen)
    run.data.update({"shots": shots, "destroyed": sorted(book.destroyed), "left": sorted(book.standing | book.unseen), "down": down})
    if not down:
        raise SkillFailure("endgame.caged_setup_failed", "not back on the ground after the climb", partial=bool(run.evidence))
    if idx not in book.destroyed:
        raise SkillFailure("endgame.crystal_not_destroyed", f"the crystal on pillar {idx} still stands after {shots} shots", partial=bool(run.evidence))
    if book.cleared:
        return run.succeeded(f"climbed beside pillar {idx}; every crystal is down ({shots} shots)")
    raise SkillFailure("endgame.crystals_remaining", f"climbed beside pillar {idx}: crystals down {sorted(book.destroyed)} ({shots} shots); left {sorted(book.standing | book.unseen)}", partial=True)


CAGED_CRYSTAL = EndgameSkill(
    endgame_spec(
        NAME_CAGED,
        "Caged or hidden crystal: water at the base first, pillar beside the tower, open a bar, shoot from a few blocks back",
        CagedParams,
        6000,
        24000,
        tags=("climb_pillar", "stand_on_pillar", "unsneaked_move_near_edge"),
        risk=RiskClass.HIGH,
        phases=("dragon",),
        milestones=("dragon.crystals_cleared",),
        dimension=Dimension.END,
    ),
    _caged,
)

__all__ = [
    "CAGED_CRYSTAL",
    "CagedParams",
    "CrystalBook",
    "CrystalSighting",
    "CrystalSweep",
    "climb_ceiling",
    "confirm_gone",
    "crystal_point",
    "in_ring",
    "pick_tower",
    "sweep_view",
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
