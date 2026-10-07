"""Check six: find a mob that was heard (not seen) by turning in short steps, pausing between them.

The problem. A subtitle tells the agent a zombie groaned, and its arrow says *left*, *right* or
nothing. No arrow means "roughly ahead" in vanilla and "ahead or behind" in the simulator (the
1.16.1 overlay geometry is validation request V22), and the learned detector may not be trained
yet, so what is in view can be UNKNOWN. In the pause tier the agent decides with the world
frozen, but it cannot turn while paused.

The procedure (pause tier; the realtime tier runs the same steps without pausing):

1. **Hypothesis.** 36 bins of 10 degrees of world bearing, uniform over the bearings consistent
   with every cue's arrow at the yaw the player faced when the cue was read. The arrow model is
   the union of both geometries until V22 is validated (fact ``subtitles.arrow_geometry``):
   no arrow: within 65 degrees of the look direction (60 in vanilla, slack for a source a little
   above or below a near-level look) or within 30 of straight behind; left: 30 to 180 degrees to
   the left; right: the mirror image. The vanilla overlay computes the arrow from the 3-D look
   vector: a source well above or below (a creeper on a ledge, a spider on the wall) can show a side
   arrow only a few degrees off the look direction, so for the classes that come from above (and an
   unknown source) a side arrow only says "that side" (rel > 0). A cue read while pitched more than
   ``LEVEL_PITCH_DEG`` (the close pass at the feet, the look up) is not used at all.
2. **Look now.** On the current frame, a detection of the heard class (any threat for an unknown
   source) localises the mob at once. A known detection channel that shows none removes the
   bearings inside the horizontal FOV (less a 10-degree margin). An UNKNOWN channel removes
   nothing: unknown is never clear.
3. **Turn steps** (at most ``check_six_max_steps``, each at most 90 degrees): the turn that brings
   the most not-yet-looked-at hypothesis mass into view, ties toward the arrow side; in a 1-wide
   tunnel only the axis headings (a reversal is two 90-degree steps). Each step is one
   :class:`~rsg.motor.stepping.Stepper` step: resume, one relative mouse move, capture while the
   world runs (one or two game ticks), pause again. Steps are scripted with no arbiter call in
   between: a subtitle entry lives only about 3 s of wall-clock time.
4. **After each step**: a class detection localises it; a still-live subtitle line of the class
   is re-read against the new yaw (its arrow is recomputed every frame) and narrows the
   hypothesis; a HUD health drop since the cue means contact, which ends the search on the most
   likely bearing.
5. **Pitch**: one extra look up (creeper, spider: they come from ledges and walls) or down
   (silverfish, small slimes and magma cubes) on the best bearing when nothing was seen.
6. **End**: face the best bearing (steps of at most 90 degrees), pitched at the detection.
   Raising the shield is the caller's job (:mod:`.combat`): pausing releases every key.

The result, :class:`Localisation`, is LOCALISED (a detection), BEARING_ONLY (the hypothesis
narrowed to ``check_six_bearing_arc_deg`` but nothing seen, or the channel unknown) or
UNLOCALISED. The enderman crosshair guard of the motor layer applies after every step.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Iterable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import LookMode
from rsg.core.evidence import Evidence
from rsg.core.observation import Detection, ObsChannel, SubtitleDirection
from rsg.core.units import wrap_degrees
from rsg.motor.context import F3, HUD
from rsg.motor.primitives.aim import enderman_in_crosshair, horizontal_fov, look_off_enderman, screen_size, vertical_fov
from rsg.motor.reflexes.skills import bearing_of, nearest
from rsg.motor.sense import Snapshot
from rsg.motor.stepping import Stepper

from .base import SurvivalRun
from .common import is_threat
from .hearing import MOB_SOUNDS, detections_of, heard_any

DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
BINS = 36
BIN_DEG = 360.0 / BINS
NO_ARROW = frozenset({SubtitleDirection.NONE, SubtitleDirection.BOTH})
LOOK_UP_CLASSES = frozenset({"creeper", "spider"})
LOOK_DOWN_CLASSES = frozenset({"silverfish", "slime", "magma_cube"})
LEVEL_PITCH_DEG = 20.0
"""An arrow read with the look pitched more than this is not used (the overlay's cone is 3-D)."""
SIDE_MARGIN_DEG = 30.0
NO_ARROW_FRONT_DEG = 65.0


class ThreatCue(BaseModel):
    """One heard (or felt) threat, as the alarm watchdog saw it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm_id: str | None = None
    mob_class: str | None = None  # None: unknown source (a health drop)
    threat_kind: str | None = None
    severity: str | None = None  # "attack" | "presence" | "damage"
    key: str | None = None
    arrow: SubtitleDirection = SubtitleDirection.NONE
    yaw: float | None = None  # F3 yaw when the line was read (the arrow is relative to it)
    pitch: float | None = None  # F3 pitch then (the vanilla overlay uses the 3-D look vector: a cue read pitched is not used)
    age_s: float | None = Field(None, ge=0.0)
    health: float | None = Field(None, ge=0.0)  # HUD health at the cue
    tick: int | None = None


class LocStatus(StrEnum):
    LOCALISED = "localised"
    BEARING_ONLY = "bearing_only"
    UNLOCALISED = "unlocalised"


@dataclass
class Localisation:
    status: LocStatus
    bearing_deg: float | None = None
    arc_deg: float = 360.0
    distance: float | None = None
    cls: str | None = None  # mob class (hearing.MOB_SOUNDS key) of what was found or heard
    detection: Detection | None = None
    seen_count: int = 0  # most detections of the classes seen in one frame
    contact: bool = False  # health dropped during the search
    cleared_all: bool = False  # every direction the cues allow was looked at with a known channel and found clear
    enderman_seen: bool = False
    detections_known: bool = False  # the detection channel was known on at least one frame
    steps: int = 0
    pauses: int = 0
    evidence: list[Evidence] = field(default_factory=list)
    classes_seen: set[str] = field(default_factory=set)

    @property
    def localised(self) -> bool:
        return self.status is LocStatus.LOCALISED

    def summary(self) -> str:
        b = "?" if self.bearing_deg is None else f"{self.bearing_deg:.0f}"
        d = "?" if self.distance is None else f"{self.distance:.1f}"
        return f"{self.status.value} {self.cls or 'threat'} bearing {b} (arc {self.arc_deg:.0f}) at {d} blocks, {self.seen_count} seen, {self.steps} steps"


# --- the arrow model ------------------------------------------------------------------------------------------------


def relative(facing_yaw: float, bearing: float) -> float:
    """Bearing relative to the look direction: positive to the player's left (Minecraft yaw grows clockwise)."""
    return wrap_degrees(facing_yaw - bearing)


def consistent(arrow: SubtitleDirection, rel: float, side_margin: float = SIDE_MARGIN_DEG) -> bool:
    """Is a sound at relative bearing ``rel`` consistent with ``arrow`` under the union model?
    ``side_margin``: how far off the look direction a side arrow puts the source (0 for a source that
    may be well above or below the look: the vanilla cone is 3-D)."""
    if arrow in NO_ARROW:
        return abs(rel) <= NO_ARROW_FRONT_DEG or abs(rel) >= 150.0
    if arrow is SubtitleDirection.LEFT:
        return rel > side_margin
    return rel < -side_margin


def side_margin_for(cls: str | None) -> float:
    """The side-arrow margin for a class: none for the climbers and fallers (and an unknown source)."""
    return 0.0 if cls is None or cls in LOOK_UP_CLASSES else SIDE_MARGIN_DEG


def usable_pitch(pitch: float | None) -> bool:
    """An arrow read at this pitch says something about the bearing (None: assumed level)."""
    return pitch is None or abs(pitch) <= LEVEL_PITCH_DEG


def bin_centre(i: int) -> float:
    return wrap_degrees(-180.0 + BIN_DEG * (i + 0.5))


class Hypothesis:
    """Where the source may be: a set of 10-degree world-bearing bins."""

    def __init__(self) -> None:
        self.allowed = [True] * BINS
        self.looked = [False] * BINS

    def mass(self, bins: Iterable[int] | None = None) -> int:
        idx = range(BINS) if bins is None else bins
        return sum(1 for i in idx if self.allowed[i])

    def intersect_arrow(self, arrow: SubtitleDirection, facing_yaw: float, side_margin: float = SIDE_MARGIN_DEG) -> None:
        keep = [self.allowed[i] and consistent(arrow, relative(facing_yaw, bin_centre(i)), side_margin) for i in range(BINS)]
        if any(keep):  # a contradiction (the mob moved, or the model is off) keeps the old set
            self.allowed = keep

    def in_view(self, yaw: float, half: float) -> list[int]:
        return [i for i in range(BINS) if abs(wrap_degrees(bin_centre(i) - yaw)) <= half]

    def look(self, yaw: float, half: float, *, clear: bool) -> None:
        """Mark the bins in view as looked at; ``clear``: nothing of the class there (remove them)."""
        for i in self.in_view(yaw, half):
            self.looked[i] = True
            if clear:
                self.allowed[i] = False

    def unlooked_gain(self, yaw: float, half: float) -> int:
        return sum(1 for i in self.in_view(yaw, half) if self.allowed[i] and not self.looked[i])

    def centre(self) -> tuple[float | None, float]:
        """(circular mean bearing of the allowed bins, angular width of the smallest arc holding them)."""
        idx = [i for i in range(BINS) if self.allowed[i]]
        if not idx:
            return None, 360.0
        # the largest gap of disallowed bins; the arc is the complement
        best_gap, best_start = -1, 0
        for start in range(BINS):
            if self.allowed[start]:
                continue
            n = 0
            while n < BINS and not self.allowed[(start + n) % BINS]:
                n += 1
            if n > best_gap:
                best_gap, best_start = n, start
        if best_gap <= 0:
            return None, 360.0
        first = (best_start + best_gap) % BINS
        width = BINS - best_gap
        mid = first + (width - 1) / 2.0
        return wrap_degrees(-180.0 + BIN_DEG * (mid + 0.5)), width * BIN_DEG


# --- looking ----------------------------------------------------------------------------------------------------------


def _interest(cues: Sequence[ThreatCue]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(c.mob_class for c in cues if c.mob_class))


def found(s: Snapshot, classes: Sequence[str]) -> list[Detection]:
    """Detections of the heard classes (every threat for an unknown source); [] also when unknown."""
    if s.detections is None:
        return []
    if classes:
        return detections_of(s.detections, classes)
    return [d for d in s.detections if is_threat(d)]


def hfov_half(run: SurvivalRun, s: Snapshot | None) -> float:
    """Half the horizontal FOV less the configured margin (bearings this close to the edge are not trusted)."""
    h = horizontal_fov(vertical_fov(run.mc, s), screen_size(run.mc))
    return max(5.0, 0.5 * h - run.cfg.check_six_fov_margin_deg)


def _class_of(d: Detection, classes: Sequence[str]) -> str | None:
    from .hearing import class_of_detection

    c = class_of_detection(d.cls)
    return c if c is not None else (classes[0] if len(classes) == 1 else None)


async def check_six(
    run: SurvivalRun,
    cues: Sequence[ThreatCue],
    *,
    mode: str = "pause",
    axis_yaw: float | None = None,
    max_steps: int | None = None,
    health0: float | None = None,
) -> Localisation:
    """Localise a heard threat (see the module docstring). ``axis_yaw``: the player stands in a
    1-wide tunnel along this heading (only the axis headings are looked along)."""
    cfg = run.cfg
    classes = _interest(cues)
    steps_max = cfg.check_six_max_steps if max_steps is None else max_steps
    lang = run.ctx.extras.get("lang")
    s = await run.snap(F3, HUD, DETECTIONS, SUBTITLES)
    if s.facing is None:
        return Localisation(LocStatus.UNLOCALISED)
    h0 = health0
    if h0 is None:
        h0 = newest_health(cues, s.health)
    hyp = Hypothesis()
    for c in cues:
        if c.yaw is not None and usable_pitch(c.pitch):
            hyp.intersect_arrow(c.arrow, c.yaw, side_margin_for(c.mob_class))
    if axis_yaw is not None:
        # a 1-wide tunnel: the mob is along the axis (or behind rock, where it cannot be reached)
        keep = [any(abs(wrap_degrees(bin_centre(i) - a)) <= 45.0 for a in (axis_yaw, axis_yaw + 180.0)) for i in range(BINS)]
        if any(a and k for a, k in zip(hyp.allowed, keep)):
            hyp.allowed = [a and k for a, k in zip(hyp.allowed, keep)]
    loc = Localisation(LocStatus.UNLOCALISED)
    arrow_side = next((c.arrow for c in cues if c.arrow not in NO_ARROW), None)
    half = hfov_half(run, s)

    tracks: set[int] = set()

    def observe(snap: Snapshot) -> Detection | None:
        dets = found(snap, classes)
        if snap.detections is not None:
            loc.detections_known = True
        for d in dets:
            c = _class_of(d, classes)
            if c is not None:
                loc.classes_seen.add(c)
            if d.track_id is not None:
                tracks.add(d.track_id)
        loc.seen_count = max(loc.seen_count, len(dets), len(tracks))
        if snap.facing is not None:
            hyp.look(snap.facing.yaw, half, clear=snap.detections is not None and not dets)
        return nearest(dets) if dets else None

    def localise(snap: Snapshot, d: Detection) -> None:
        b = bearing_of(snap, d)
        loc.status = LocStatus.LOCALISED
        loc.bearing_deg = b
        loc.arc_deg = 0.0
        loc.distance = d.distance_est
        loc.detection = d
        loc.cls = _class_of(d, classes) or (classes[0] if classes else None)
        ev = snap.detection_evidence(f"{d.cls} at bearing {b if b is None else round(b)} ({d.distance_est} blocks)")
        if ev is not None:
            loc.evidence.append(ev)

    def contact(snap: Snapshot) -> bool:
        return h0 is not None and snap.health is not None and snap.health < h0 - 0.01

    det = observe(s)
    if det is not None:
        localise(s, det)
    base_allowed = list(hyp.allowed)
    close = False

    def go_close() -> None:
        """Contact: the mob is within a block or two, maybe below the view at eye level: look
        again everywhere the arrows allow, pitched down."""
        nonlocal close
        close = True
        hyp.allowed = list(base_allowed)
        hyp.looked = [False] * BINS

    loc.contact = contact(s)
    if loc.contact or any(c.severity == "damage" for c in cues):
        go_close()  # a hit (now or at the alarm): whatever hit is within a block or two
    stepping = mode == "pause"
    budget = steps_max
    # close passes: at the feet first; a climber (or an unknown attacker) may be on the wall above
    close_pitches = [cfg.check_six_close_pitch_deg]
    if not classes or set(classes) & LOOK_UP_CLASSES:
        close_pitches.append(-cfg.check_six_look_up_deg)
    async with Stepper(run.mc, enabled=stepping, need=(F3,)) as st:
        cur = s
        while loc.status is not LocStatus.LOCALISED and loc.steps < budget:
            f = cur.facing
            if f is None:
                break
            target = _next_yaw(hyp, f.yaw, half, axis_yaw, arrow_side)
            if target is None and close and len(close_pitches) > 1:
                close_pitches.pop(0)  # every bearing looked at the feet: look again higher up
                hyp.looked = [False] * BINS
                budget = max(budget, loc.steps + cfg.check_six_contact_steps)
                target = _next_yaw(hyp, f.yaw, half, axis_yaw, arrow_side)
            if target is None:
                break
            dy = wrap_degrees(target - f.yaw)
            dy = max(-cfg.check_six_step_deg, min(cfg.check_six_step_deg, dy))
            pitch = close_pitches[0] if close else cfg.check_six_scan_pitch_deg
            dp = pitch - f.pitch

            async def turn(dy: float = dy, dp: float = dp) -> None:
                await run.mc.body.look(dy, dp, LookMode.REL)

            cur = await st.step(turn)
            loc.steps += 1
            em = enderman_in_crosshair(run.mc, cur)
            if em is not None:
                loc.enderman_seen = True
                await look_off_enderman(run.mc, cur, em)
                break
            if cur.facing is None:
                break
            det = observe(cur)
            if det is not None:
                localise(cur, det)
                break
            for sub in heard_any(cur.subtitles, classes or tuple(MOB_SOUNDS), max_age_s=run.facts.subtitle_display_s, lang=lang):
                if sub.direction is not None and usable_pitch(cur.facing.pitch):
                    margin = side_margin_for(classes[0] if len(classes) == 1 else None)
                    hyp.intersect_arrow(sub.direction, cur.facing.yaw, margin)
                    fits = [consistent(sub.direction, relative(cur.facing.yaw, bin_centre(i)), margin) for i in range(BINS)]
                    if any(a and f for a, f in zip(base_allowed, fits)):
                        base_allowed = [a and f for a, f in zip(base_allowed, fits)]
                break
            if not close and contact(cur):
                loc.contact = True
                go_close()
                budget = loc.steps + cfg.check_six_contact_steps
        # one pitch look on the best bearing for mobs that come from above or below
        if loc.status is not LocStatus.LOCALISED and not close and not loc.enderman_seen and cur.facing is not None:
            pitch = _pitch_for(classes, run)
            if pitch is not None:
                b, _arc = hyp.centre()
                yaw = b if b is not None and abs(wrap_degrees(b - cur.facing.yaw)) <= cfg.check_six_step_deg else cur.facing.yaw

                async def tilt(dy: float = wrap_degrees(yaw - cur.facing.yaw), dp: float = pitch - cur.facing.pitch) -> None:
                    await run.mc.body.look(dy, dp, LookMode.REL)

                cur = await st.step(tilt)
                loc.steps += 1
                det = observe(cur)
                if det is not None:
                    localise(cur, det)
        # seen at once and still far: one look behind for others (a second zombie decides pillar or fight)
        if (
            loc.status is LocStatus.LOCALISED
            and loc.steps == 0
            and not loc.contact
            and loc.distance is not None
            and loc.distance >= cfg.check_six_rear_check_blocks
            and cur.facing is not None
        ):
            for _ in range(2):
                f = cur.facing
                if f is None:
                    break

                async def back(dy: float = cfg.check_six_step_deg, dp: float = cfg.check_six_scan_pitch_deg - f.pitch) -> None:
                    await run.mc.body.look(dy, dp, LookMode.REL)

                cur = await st.step(back)
                loc.steps += 1
                if enderman_in_crosshair(run.mc, cur) is not None:
                    loc.enderman_seen = True
                    await look_off_enderman(run.mc, cur, enderman_in_crosshair(run.mc, cur))  # type: ignore[arg-type]
                    break
                observe(cur)
        loc.pauses = st.pauses
        if loc.status is not LocStatus.LOCALISED:
            # T15 ("heard through the walls") needs this: a search that ran out of steps saw only part of it
            loc.cleared_all = loc.detections_known and hyp.mass() == 0
            b, arc = hyp.centre()
            loc.bearing_deg, loc.arc_deg = b, arc
            if b is not None and arc <= cfg.check_six_bearing_arc_deg:
                loc.status = LocStatus.BEARING_ONLY
            if loc.cls is None and len(classes) == 1:
                loc.cls = classes[0]
        # end: face the threat (or the middle of the arc) in steps of at most 90 degrees
        if loc.bearing_deg is not None and not loc.enderman_seen:
            cur = await _face(run, st, cur, loc)
    if loc.contact:
        loc.evidence.extend(e for e in [cur.hud_evidence(f"health {cur.health} after {h0} at the cue (contact)", before=h0, after=cur.health)] if e is not None)
    f3 = cur.f3_evidence(f"check six: {loc.summary()}")
    if f3 is not None:
        loc.evidence.append(f3)
    return loc


def newest_health(cues: Sequence[ThreatCue], default: float | None) -> float | None:
    """The HUD health at the newest cue (merged cues may carry older alarms' readings); ``default``
    when no cue says (the health now: an old, higher reading would read every later loss as contact)."""
    dated = [c for c in cues if c.health is not None and c.tick is not None]
    if dated:
        return max(dated, key=lambda c: c.tick).health  # type: ignore[arg-type, return-value]
    return default


def _pitch_for(classes: Sequence[str], run: SurvivalRun) -> float | None:
    cfg = run.cfg
    if not classes or set(classes) & LOOK_UP_CLASSES:
        return -cfg.check_six_look_up_deg
    if set(classes) & LOOK_DOWN_CLASSES:
        return cfg.check_six_look_down_deg
    return None


def _next_yaw(hyp: Hypothesis, yaw: float, half: float, axis_yaw: float | None, arrow: SubtitleDirection | None) -> float | None:
    """The heading of the next look, or None when nothing unlooked remains."""
    if axis_yaw is not None:
        heads = [wrap_degrees(axis_yaw), wrap_degrees(axis_yaw + 180.0)]
        best = max(heads, key=lambda h: (hyp.unlooked_gain(h, half), -abs(wrap_degrees(h - yaw))))
        if hyp.unlooked_gain(best, half) == 0:
            return None
        return best
    best: tuple[float, float] | None = None
    side = 0.0 if arrow is None else (-1.0 if arrow is SubtitleDirection.LEFT else 1.0)
    for d in (90.0, -90.0, 45.0, -45.0):
        gain = hyp.unlooked_gain(wrap_degrees(yaw + d), half)
        if gain == 0:
            continue
        score = gain + 0.01 * side * math.copysign(1.0, d) + 0.001 * abs(d)
        if best is None or score > best[0]:
            best = (score, wrap_degrees(yaw + d))
    if best is not None:
        return best[1]
    # nothing new within one step: head for the nearest unlooked mass (two steps for a reversal)
    rest = [bin_centre(i) for i in range(BINS) if hyp.allowed[i] and not hyp.looked[i]]
    if not rest:
        return None
    return min(rest, key=lambda b: abs(wrap_degrees(b - yaw)))


async def _face(run: SurvivalRun, st: Stepper, s: Snapshot, loc: Localisation) -> Snapshot:
    """Turn (steps of at most ``check_six_step_deg``) until the threat is centred, or the arc's middle ahead."""
    cfg = run.cfg
    for _ in range(4):
        f = s.facing
        if f is None:
            return s
        target_yaw, pitch = loc.bearing_deg, 0.0
        if loc.detection is not None:
            again = nearest(found(s, (loc.cls,) if loc.cls else ()))
            if again is not None and (b := bearing_of(s, again)) is not None:
                loc.detection, loc.distance, loc.bearing_deg = again, again.distance_est, b
                target_yaw = b
                if again.pitch_offset_deg is not None:
                    pitch = max(-85.0, min(85.0, f.pitch + again.pitch_offset_deg))
        if target_yaw is None:
            return s
        dy = wrap_degrees(target_yaw - f.yaw)
        if abs(dy) <= cfg.check_six_face_tol_deg and abs(pitch - f.pitch) <= cfg.check_six_face_tol_deg:
            return s
        step = max(-cfg.check_six_step_deg, min(cfg.check_six_step_deg, dy))

        async def turn(dy: float = step, dp: float = pitch - f.pitch) -> None:
            await run.mc.body.look(dy, dp, LookMode.REL)

        s = await st.step(turn)
        loc.steps += 1
        em = enderman_in_crosshair(run.mc, s)
        if em is not None:
            loc.enderman_seen = True
            await look_off_enderman(run.mc, s, em)
            return s
    return s


__all__ = ["Hypothesis", "LocStatus", "Localisation", "ThreatCue", "check_six", "consistent", "found", "newest_health", "relative", "side_margin_for", "usable_pitch"]
