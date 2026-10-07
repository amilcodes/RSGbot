"""Reading the overlay and the detector for the Nether set pieces (pure, unit-tested).

Everything here takes typed channel payloads (``F3Readout``, ``PieChart``, ``Detection``) and
returns a decision; nothing is assumed when a reading is missing:

* :func:`classify_counter` - the bastion entity counter ``b - (M + C)`` against the calibrated
  threshold (V09), with the "partial or false" band below it;
* :func:`pie_spawner_share` - the ``mob_spawner`` entry of the Shift+F3 ``blockEntities`` slice;
* :func:`classify_bastion` - Stables / Bridge / Housing-or-Treasure from outside (rampart count
  and the bridge, per the ``bastion.rampart_count`` fact);
* :class:`SightTracker` - how long each blaze (or enderman) has been continuously in view, so
  the bunker can break line of sight before a blaze's charge completes;
* :func:`piglin_group` - adult piglins, babies and the group bearing for the booth.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Iterable, Mapping, Sequence

from rsg.core.observation import Detection, F3Readout, PieChart
from rsg.core.units import Vec3, wrap_degrees

PIGLIN = "entity.minecraft.piglin"
ZOMBIFIED = "entity.minecraft.zombified_piglin"
BLAZE = "entity.minecraft.blaze"
ENDERMAN = "entity.minecraft.enderman"
HOGLIN = "entity.minecraft.hoglin"
GHAST = "entity.minecraft.ghast"
WITHER_SKELETON = "entity.minecraft.wither_skeleton"
SMALL_FIREBALL = "entity.minecraft.small_fireball"
GHAST_FIREBALL = "entity.minecraft.fireball"
STRUCTURE_BASTION = "structure.bastion"
STRUCTURE_FORTRESS = "structure.fortress"
BIOME_WARPED = "biome.warped_forest"
TAG_BABY = "baby"
TAG_AGGRO = "aggro"
TAG_CHARGING = "charging"
TAG_ADMIRING = "admiring"
WARPED_BIOME_ID = "warped_forest"


def is_piglin(d: Detection) -> bool:
    """A piglin (not a zombified piglin). A 1.16.2+ brute class would also match: conservative."""
    return d.cls.startswith(PIGLIN) and not d.cls.startswith(ZOMBIFIED)


# --- the entity counter ------------------------------------------------------------------------------------------


class CounterClass(StrEnum):
    LOADED = "loaded"  # b - (M + C) at or above the threshold: a bastion is in render distance
    PARTIAL = "partial"  # in the partial band: re-test after moving
    NONE = "none"
    UNKNOWN = "unknown"  # the counter could not be read


@dataclass(frozen=True)
class CounterReading:
    signal: float | None
    klass: CounterClass
    samples: tuple[float, ...] = ()


def counter_signal(f3: F3Readout | None) -> float | None:
    """``b - (M + C)`` from one F3 readout (None when any of the three numbers is unread)."""
    if f3 is None:
        return None
    v = f3.bastion_signal()
    return None if v is None else float(v)


def classify_counter(samples: Iterable[float | None], threshold: float, partial_floor: float) -> CounterReading:
    """Median of the readable samples against the threshold. No readable sample -> UNKNOWN."""
    vals = tuple(float(s) for s in samples if s is not None)
    if not vals:
        return CounterReading(None, CounterClass.UNKNOWN, ())
    m = float(statistics.median(vals))
    if m >= threshold:
        k = CounterClass.LOADED
    elif m >= partial_floor:
        k = CounterClass.PARTIAL
    else:
        k = CounterClass.NONE
    return CounterReading(m, k, vals)


# --- the pie chart -----------------------------------------------------------------------------------------------


def pie_child_index(pie: PieChart | None, name: str) -> int | None:
    """The digit key that descends into the slice called ``name`` (exact match first)."""
    if pie is None:
        return None
    for e in pie.entries:
        if e.name == name and e.index is not None:
            return e.index
    for e in pie.entries:
        if name in e.name and e.index is not None:
            return e.index
    return None


def pie_spawner_share(pie: PieChart | None, entry: str = "mob_spawner") -> float | None:
    """Percentage of the spawner entry in the ``blockEntities`` slice; 0.0 when the slice was read
    without it; None when the chart is not on that slice (unknown, never a zero)."""
    if pie is None or not pie.path or pie.path[-1] != "blockEntities":
        return None
    e = pie.find(entry)
    if e is None:
        return 0.0
    v = e.pct_of_parent if e.pct_of_parent is not None else e.pct_of_total
    return float(v) if v is not None else None


# --- bastion types ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BastionCall:
    """What can be told from outside."""

    bastion_type: str  # a bastion.types value, or "unknown"
    confident: bool
    rampart_count: int | None
    has_bridge: bool | None
    candidates: tuple[str, ...]


def _tag_value(tags: Sequence[str], prefix: str) -> str | None:
    for t in tags:
        if t.startswith(prefix):
            return t[len(prefix):]
    return None


def classify_bastion(dets: Iterable[Detection], types: Sequence[str], rampart_counts: Mapping[str, int], *, min_confidence: float) -> BastionCall:
    """Stables when three ramparts are seen; Bridge when its bridge is seen; otherwise the
    candidates with two ramparts (Housing or Treasure) without a confident single type.

    Detector tags read: ``rampart_count:<n>`` (ramparts seen), ``bridge`` (the bridge piece),
    ``type:<t>`` (a detector that classifies the type directly). The most confident bastion
    detection decides; below ``min_confidence`` nothing is decided.
    """
    best: Detection | None = None
    for d in dets:
        if d.cls.startswith(STRUCTURE_BASTION) and (best is None or d.confidence > best.confidence):
            best = d
    if best is None or best.confidence < min_confidence:
        return BastionCall("unknown", False, None, None, tuple(types))
    tags = best.tags
    direct = _tag_value(tags, "type:")
    rc_raw = _tag_value(tags, "rampart_count:")
    rc = int(rc_raw) if rc_raw is not None and rc_raw.isdigit() else None
    bridge = "bridge" in tags
    if direct in types:
        return BastionCall(direct, True, rc, bridge, (direct,))
    stables_n = rampart_counts.get("stables")
    if rc is not None and stables_n is not None and rc >= stables_n and "stables" in types:
        return BastionCall("stables", True, rc, bridge, ("stables",))
    if bridge and "bridge" in types:
        return BastionCall("bridge", True, rc, True, ("bridge",))
    if rc is not None:
        same = tuple(t for t in types if rampart_counts.get(t) == rc and t != "bridge")
        if same and "stables" not in same:
            # e.g. two adjacent ramparts and no bridge in view: Housing or Treasure, not Stables
            return BastionCall("unknown", False, rc, False, same)
    # too little in view (one rampart, or no count): nothing is excluded, not even Stables
    return BastionCall("unknown", False, rc, None, tuple(types))


TYPE_TAG_PREFIXES = ("rampart_count:", "type:")


def _type_key(d: Detection) -> tuple[str, ...]:
    """The tags of a bastion detection that say something about its type."""
    return tuple(sorted(t for t in d.tags if t == "bridge" or t.startswith(TYPE_TAG_PREFIXES)))


def _type_label(d: Detection, types: Sequence[str] | None, rampart_counts: Mapping[str, int] | None) -> object | None:
    """What one look implies about the type: a type name, a frozenset of remaining candidates,
    or None when the look excludes nothing (no type tags, or too little in view)."""
    key = _type_key(d)
    if not key:
        return None
    if types is None or rampart_counts is None:
        return key
    call = classify_bastion([d.model_copy(update={"confidence": 1.0})], types, rampart_counts, min_confidence=0.0)
    if call.bastion_type != "unknown":
        return call.bastion_type
    cands = frozenset(call.candidates)
    return cands if cands and cands != frozenset(types) else None


def _independent_maxima(group: Sequence[tuple[Detection, Vec3 | None]], min_separation: float) -> list[float]:
    """The best confidence per independent viewpoint: looks taken within ``min_separation`` blocks
    of each other (or at an unknown position) are one viewpoint, never independent evidence."""
    clusters: list[tuple[Vec3 | None, float]] = []
    for d, pos in sorted(group, key=lambda t: -t[0].confidence):
        c = max(0.0, min(1.0, d.confidence))
        for i, (cp, cc) in enumerate(clusters):
            same = pos is None or cp is None or min_separation <= 0.0 or pos.horizontal_distance(cp) < min_separation
            if same:
                clusters[i] = (cp, max(cc, c))
                break
        else:
            clusters.append((pos, c))
    return [c for _, c in clusters]


def pooled_bastion_detection(
    sightings: Iterable[Detection],
    *,
    cap: float = 0.95,
    positions: Sequence[Vec3 | None] | None = None,
    min_separation: float = 0.0,
    types: Sequence[str] | None = None,
    rampart_counts: Mapping[str, int] | None = None,
) -> Detection | None:
    """One bastion detection standing for several sightings of the same structure (fail closed).

    * Looks from one viewpoint are NOT independent (successive frames of the same far structure
      repeat the same error): only the best confidence per viewpoint counts, a viewpoint being
      every look taken within ``min_separation`` blocks of the first (``positions`` gives where
      each look was taken; without them, or with ``min_separation`` 0, all looks are one
      viewpoint and nothing is pooled).
    * Viewpoints that agree on the type are pooled with a noisy-OR (``1 - prod(1 - c)``, capped
      at ``cap``; never below the best single look).
    * Any look that reads as Stables wins outright (the safe call: leave), unpooled.
    * Looks that disagree on the type (judged with ``classify_bastion`` when ``types`` and
      ``rampart_counts`` are given, else on the raw type tags) are never pooled and never decide
      by majority: the result keeps the best single confidence with the type tags removed, so
      the classification stays undecided.

    None without any bastion sighting.
    """
    pos_list = list(positions) if positions is not None else None
    pairs: list[tuple[Detection, Vec3 | None]] = []
    for i, d in enumerate(sightings):
        if not d.cls.startswith(STRUCTURE_BASTION):
            continue
        pairs.append((d, pos_list[i] if pos_list is not None and i < len(pos_list) else None))
    if not pairs:
        return None
    labelled = [(d, p, _type_label(d, types, rampart_counts)) for d, p in pairs]
    best_all = max((d for d, _, _ in labelled), key=lambda d: d.confidence)
    stables = [d for d, _, lab in labelled if lab == "stables"]
    if stables:
        return max(stables, key=lambda d: d.confidence)
    labels = {lab for _, _, lab in labelled if lab is not None}
    if not labels:
        return best_all
    if len(labels) > 1:
        undecided = tuple(t for t in best_all.tags if not (t == "bridge" or t.startswith(TYPE_TAG_PREFIXES)))
        return best_all.model_copy(update={"tags": undecided, "confidence": best_all.confidence})
    label = next(iter(labels))
    group = [(d, p) for d, p, lab in labelled if lab == label]
    top = max((d for d, _ in group), key=lambda d: d.confidence)
    miss = 1.0
    for c in _independent_maxima(group, min_separation):
        miss *= 1.0 - c
    return top.model_copy(update={"confidence": max(top.confidence, min(cap, 1.0 - miss))})


# --- line-of-sight timing ---------------------------------------------------------------------------------------


@dataclass
class _Track:
    first_tick: int
    last_tick: int
    yaw: float | None
    distance: float | None
    track_id: int | None


@dataclass
class SightTracker:
    """Continuous in-view time per mob, keyed by track id or (without ids) by bearing.

    ``update(tick, detections, facing_yaw)`` must be called on every read; a mob not seen at a
    read loses its streak (its charge would reset too: a blaze needs unbroken sight for its
    charge). Untracked detections are matched between reads by world bearing (``world_yaw``,
    else the snapshot facing plus the detection's yaw offset) within ``bearing_tol_deg`` and
    ``distance_tol``. A mob that can be matched by neither (no track id, no bearing) makes the
    tracker ``blind``: its exposure cannot be timed, and the caller must treat it as at the limit
    (fail closed).
    """

    cls_prefix: str = BLAZE
    bearing_tol_deg: float = 12.0
    distance_tol: float = 3.0
    tracks: list[_Track] = field(default_factory=list)
    blind: bool = False

    def reset(self) -> None:
        self.tracks = []
        self.blind = False

    def update(self, tick: int, dets: Iterable[Detection] | None, facing_yaw: float | None = None) -> None:
        seen = [d for d in (dets or ()) if d.cls.startswith(self.cls_prefix)]
        new: list[_Track] = []
        free = list(self.tracks)
        blind = False
        for d in seen:
            yaw = d.world_yaw
            if yaw is None and facing_yaw is not None and d.yaw_offset_deg is not None:
                yaw = wrap_degrees(facing_yaw + d.yaw_offset_deg)
            if d.track_id is None and yaw is None:
                blind = True
            match: _Track | None = None
            if d.track_id is not None:
                match = next((t for t in free if t.track_id == d.track_id), None)
            if match is None and yaw is not None:
                cands = [t for t in free if t.track_id is None and t.yaw is not None and abs(wrap_degrees(t.yaw - yaw)) <= self.bearing_tol_deg and (t.distance is None or d.distance_est is None or abs(t.distance - d.distance_est) <= self.distance_tol)]
                if cands:
                    match = min(cands, key=lambda t: abs(wrap_degrees((t.yaw or 0.0) - yaw)))
            if match is not None:
                free.remove(match)
                new.append(_Track(match.first_tick, tick, yaw, d.distance_est, d.track_id))
            else:
                new.append(_Track(tick, tick, yaw, d.distance_est, d.track_id))
        self.tracks = new
        self.blind = blind

    def longest(self, tick: int) -> int:
        """Longest continuous in-view time (ticks) among the mobs seen at the last update."""
        return max((tick - t.first_tick for t in self.tracks), default=0)

    @property
    def count(self) -> int:
        return len(self.tracks)


# --- piglins -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PiglinGroup:
    adults: tuple[Detection, ...]
    babies: tuple[Detection, ...]
    hostile: tuple[Detection, ...]
    bearing_yaw: float | None
    distance: float | None


def piglin_group(dets: Iterable[Detection], *, max_distance: float) -> PiglinGroup:
    """Adult and baby piglins within ``max_distance`` (unknown distance counts as within) and the
    circular-mean bearing of the adults."""
    adults: list[Detection] = []
    babies: list[Detection] = []
    hostile: list[Detection] = []
    for d in dets:
        if not is_piglin(d):
            continue
        if d.distance_est is not None and d.distance_est > max_distance:
            continue
        if TAG_AGGRO in d.tags:
            hostile.append(d)
        (babies if TAG_BABY in d.tags else adults).append(d)
    yaws = [d.world_yaw for d in adults if d.world_yaw is not None]
    bearing = None
    if yaws:
        sx = sum(math.sin(math.radians(y)) for y in yaws)
        cx = sum(math.cos(math.radians(y)) for y in yaws)
        bearing = math.degrees(math.atan2(sx, cx))
    dists = [d.distance_est for d in adults if d.distance_est is not None]
    return PiglinGroup(tuple(adults), tuple(babies), tuple(hostile), bearing, float(statistics.median(dists)) if dists else None)


def piglins_within(dets: Iterable[Detection] | None, radius: float) -> list[Detection] | None:
    """Piglins (adult or baby) within ``radius``; None when the detection channel is unknown.
    A piglin with an unknown distance counts as within (fail closed)."""
    if dets is None:
        return None
    return [d for d in dets if is_piglin(d) and (d.distance_est is None or d.distance_est <= radius)]


def in_reach(d: Detection, reach: float, margin: float) -> bool:
    """The detection's estimated distance is within the player's attack reach (minus a margin)."""
    return d.distance_est is not None and d.distance_est <= reach - margin


__all__ = [
    "BastionCall",
    "CounterClass",
    "CounterReading",
    "PiglinGroup",
    "SightTracker",
    "classify_bastion",
    "classify_counter",
    "counter_signal",
    "in_reach",
    "is_piglin",
    "pie_child_index",
    "pie_spawner_share",
    "piglin_group",
    "piglins_within",
    "pooled_bastion_detection",
]
