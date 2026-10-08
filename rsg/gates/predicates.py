"""The ``gates.*`` predicates: one pure, synchronous function per catalog predicate.

Every predicate is ``fn(view, args) -> bool | None`` (``rsg.core.predicates.PredicateFn``).
``None`` means undeterminable from the evidence in the view.

* Gate predicates (``predicate:`` in gates.yaml) mean "the gate is ACTIVE" (options are
  removed). They are registered with ``on_unknown=TRUE``: missing evidence keeps the
  hazardous options removed.
* Exception predicates (``exception_predicate:``) mean "the exception's safety condition
  is verified". They are registered with ``on_unknown=FALSE``: missing evidence never
  lets an exception through.

Game numbers are never literals here: the :class:`GateRegistry` builds each predicate's
``args`` from the fact base (``FactBase.value``, which applies conservative values for
untested and conflicting facts), the risk policy in force and the :class:`GatePolicy`
(see :data:`ARG_BUILDERS`). A predicate called without the fact args it needs (for
example as a bare abort condition) raises ``KeyError`` inside, which the predicate
registry maps to unknown, so it still fails closed. Risk-policy args default to the
core RiskPolicy defaults.

Evidence levels (danger / confident / verified) are explained in :mod:`rsg.gates.policy`.
"""

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from rsg.core.directive import RiskPolicy
from rsg.core.errors import FactNotFound
from rsg.core.items import GOLD_ARMOUR_ITEMS
from rsg.core.knowledge import FactBase, FactLookup
from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.observation import Detection, HazardKind, HazardObservation, Reading
from rsg.core.predicates import OnUnknown, PredicateFn, PredicateRegistry
from rsg.core.units import Dimension
from rsg.core.worldview import WorldView
from rsg.motor.physics import LAVA_LIGHT_REFUTE_RANGE, pixel_lava_refuted

from . import signals as S
from .policy import GatePolicy, confident_value, danger_value, payload, verified_value
from .signals import coerce_payload

_DEFAULT_RISK = RiskPolicy()

# --- small helpers -------------------------------------------------------------------------------------------


def _floor(args: Mapping[str, Any]) -> float:
    return float(args.get("min_confidence", _DEFAULT_RISK.min_perception_confidence))


def _extra(view: WorldView, key: str) -> Reading[Any] | None:
    return view.extra(key)


def _extra_danger(view: WorldView, key: str) -> Any | None:
    return payload(danger_value(_extra(view, key)), S.PAYLOAD_MODELS[key])


def _extra_confident(view: WorldView, key: str, floor: float) -> Any | None:
    return payload(confident_value(_extra(view, key), floor), S.PAYLOAD_MODELS[key])


def _extra_verified(view: WorldView, key: str, floor: float) -> Any | None:
    """Verified level for an extras key: observational provenance in the run mode, or one of the
    derived provenances the signal contract accepts for this key (``S.DERIVED_EVIDENCE_BY_KEY``)."""
    accepted = S.DERIVED_EVIDENCE_BY_KEY.get(key, frozenset())
    return payload(verified_value(_extra(view, key), floor, view.mode, accepted), S.PAYLOAD_MODELS[key])


def _presence(reading: Reading[Any] | None, floor: float, is_danger: Callable[[Any], bool]) -> bool | None:
    """True if any carried item is a danger; False only if the reading is confident and none is."""
    items = danger_value(reading)
    if items is None:
        return None
    if not isinstance(items, (tuple, list)):
        return None  # malformed channel value: unknown
    if any(is_danger(i) for i in items):
        return True
    return False if confident_value(reading, floor) is not None else None


def _detection_items(reading: Reading[Any] | None, level: Callable[[Reading[Any] | None], Any] = danger_value) -> tuple[list[Detection], bool] | None:
    """Detections a reading carries at ``level`` as ``(items, malformed)``; ``None`` when it carries none.

    Elements may be :class:`Detection` instances or dicts that validate (producer contract).
    ``malformed`` is True when any element is neither: the caller must then treat the
    reading as unknown instead of skipping the element.
    """
    raw = level(reading)
    if raw is None:
        return None
    if not isinstance(raw, (tuple, list)):
        return [], True
    out: list[Detection] = []
    malformed = False
    for el in raw:
        d = coerce_payload(el, Detection)
        if d is None:
            malformed = True
        else:
            out.append(d)
    return out, malformed


def _detection_presence(reading: Reading[Any] | None, floor: float, is_danger: Callable[[Detection], bool]) -> bool | None:
    """Like :func:`_presence` over detections: a malformed element makes absence unprovable."""
    got = _detection_items(reading)
    if got is None:
        return None
    items, malformed = got
    if any(is_danger(d) for d in items):
        return True
    if malformed:
        return None
    return False if confident_value(reading, floor) is not None else None


def _detections_show(view: WorldView, is_danger: Callable[[Detection], bool]) -> bool:
    """Any detection in view or any out-of-view track (any evidence level) that is a danger.

    Supplementary evidence only: it can make a hazard gate active but never proves absence.
    """
    for reading in (view.detections, _extra(view, S.EXTRA_MOB_TRACKS)):
        got = _detection_items(reading)
        if got is not None and any(is_danger(d) for d in got[0]):
            return True
    return False


def _combine_presence(results: Iterable[bool | None]) -> bool | None:
    """Danger anywhere wins; otherwise unknown anywhere wins; otherwise absent."""
    rs = list(results)
    if any(r is True for r in rs):
        return True
    if any(r is None for r in rs):
        return None
    return False


def _within(distance: float | None, limit: float) -> bool:
    """An unknown distance is treated as within any limit."""
    return distance is None or distance <= limit


def _is_cls(d: Detection, prefix: str | tuple[str, ...]) -> bool:
    return d.cls.startswith(prefix)


def _dimension_danger(view: WorldView) -> Dimension | None:
    return danger_value(view.dimension)


def _dimension_confident(view: WorldView, floor: float) -> Dimension | None:
    return confident_value(view.dimension, floor)


def _in_dimension_danger_side(view: WorldView, dim: Dimension, floor: float) -> bool | None:
    """True if any evidence puts the player in ``dim``; False only if confidently elsewhere."""
    d = _dimension_danger(view)
    if d is None:
        return None
    if d is dim:
        return True
    return False if _dimension_confident(view, floor) is not None else None


def _mob_presence(view: WorldView, floor: float, prefix: str, max_distance: float | None = None) -> bool | None:
    """Detections in view plus (when produced) recently seen out-of-view tracks."""

    def danger(d: Detection) -> bool:
        return _is_cls(d, prefix) and (max_distance is None or _within(d.distance_est, max_distance))

    results = [_detection_presence(view.detections, floor, danger)]
    tracks = _extra(view, S.EXTRA_MOB_TRACKS)
    if tracks is not None:
        results.append(_detection_presence(tracks, floor, danger))
    return _combine_presence(results)


# --- dragon helpers -------------------------------------------------------------------------------------------


def _dragon_dead(view: WorldView) -> bool:
    return view.milestones.reached(S.MS_DRAGON_KILLED)


def _dragon_detections(reading: Reading[Any] | None, level: Callable[[Reading[Any] | None], Any]) -> list[Detection] | None:
    got = _detection_items(reading, level)
    if got is None:
        return None
    return [d for d in got[0] if _is_cls(d, S.CLS_DRAGON)]


def _dragon_perched_verified(view: WorldView, floor: float) -> bool | None:
    """True only on verified evidence of a perched dragon; any evidence of another mode vetoes.

    The dragon tracker (``endgame.dragon``) owns the mode decision. A dragon detection
    tagged ``flying`` vetoes; an untagged detection (e.g. the classical F3+B hitbox
    extractor's ``hitbox.dragon.head`` with ``hitbox_visible``/``head_hypothesis``) means
    "mode unknown" and neither vetoes nor verifies.
    """
    if _dragon_dead(view):
        return False
    st_any = _extra_danger(view, S.EXTRA_DRAGON)
    if st_any is not None and st_any.mode is not S.DragonMode.PERCHED:
        return False
    seen = _dragon_detections(view.detections, danger_value)
    if seen and any(S.TAG_FLYING in d.tags for d in seen):
        return False
    st = _extra_verified(view, S.EXTRA_DRAGON, floor)
    if st is not None and st.mode is S.DragonMode.PERCHED:
        return True
    ver = _dragon_detections(view.detections, lambda r: verified_value(r, floor, view.mode))
    if ver and all(S.TAG_PERCHED in d.tags and d.confidence >= floor for d in ver):
        return True
    return None


def _crystals_zero_verified(view: WorldView, floor: float) -> bool | None:
    """True only on verified evidence that no crystal stands; any sign of a crystal vetoes."""
    c_any = _extra_danger(view, S.EXTRA_CRYSTALS_ALIVE)
    if c_any is not None and c_any > 0:
        return False
    seen = _detection_items(view.detections)
    if seen is not None and any(_is_cls(d, S.CLS_END_CRYSTAL) for d in seen[0]):
        return False
    c = _extra_verified(view, S.EXTRA_CRYSTALS_ALIVE, floor)
    if c == 0:
        return True
    if view.milestones.reached(S.MS_CRYSTALS_CLEARED):
        return True
    return None


def _dragon_flying(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    floor = _floor(args)
    if _dragon_dead(view):
        return False
    st_any = _extra_danger(view, S.EXTRA_DRAGON)
    if st_any is not None and st_any.mode is S.DragonMode.FLYING:
        return True
    seen = _dragon_detections(view.detections, danger_value)
    if seen and any(S.TAG_FLYING in d.tags for d in seen):
        return True
    st = _extra_confident(view, S.EXTRA_DRAGON, floor)
    if st is not None:
        return st.mode is S.DragonMode.FLYING  # untagged detections are "mode unknown": the tracker decides
    conf = _dragon_detections(view.detections, lambda r: confident_value(r, floor))
    if conf and all(S.TAG_PERCHED in d.tags for d in conf):
        return False
    return None


# --- gate predicates (TRUE -> gate active) -----------------------------------------------------------------------


def not_in_overworld(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The player is in the Nether or the End (beds explode there)."""
    floor = _floor(args)
    d = _dimension_danger(view)
    if d is None:
        return None
    if d is not Dimension.OVERWORLD:
        return True
    return False if _dimension_confident(view, floor) is not None else None


def dragon_not_perched_or_crystals_alive(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Unless a perched dragon AND zero standing crystals are both verified."""
    floor = _floor(args)
    perched = _dragon_perched_verified(view, floor)
    zero = _crystals_zero_verified(view, floor)
    if perched is True and zero is True:
        return False
    if perched is False or zero is False:
        return True
    return None


def first_perch_pending(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The first perch (whose vision check is reused for every later perch) has not ended yet."""
    floor = _floor(args)
    if _dragon_dead(view):
        return False
    st = _extra_confident(view, S.EXTRA_DRAGON, floor)
    if st is not None and st.perches_completed is not None:
        return st.perches_completed == 0
    if view.milestones.reached(S.MS_FIRST_PERCH):
        if st is not None and st.mode is not S.DragonMode.PERCHED:
            return False  # the first perch happened and the dragon is no longer sitting
        return None  # it may still be the first perch
    return True


def dragon_within_20(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The dragon is (or may be) within the jump-guard radius."""
    floor = _floor(args)
    radius = float(args["radius_blocks"])
    if _dragon_dead(view):
        return False
    st_any = _extra_danger(view, S.EXTRA_DRAGON)
    if st_any is not None and st_any.distance_blocks is not None and st_any.distance_blocks <= radius:
        return True
    seen = _dragon_detections(view.detections, danger_value)
    if seen and any(_within(d.distance_est, radius) for d in seen):
        return True
    st = _extra_confident(view, S.EXTRA_DRAGON, floor)
    if st is not None and st.distance_blocks is not None:
        return False
    conf = _dragon_detections(view.detections, lambda r: confident_value(r, floor))
    if conf:  # all confident dragon detections have a known distance beyond the radius (checked above)
        return False
    return None


def dragon_flying(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The dragon is flying (any evidence of flight counts)."""
    return _dragon_flying(view, args)


def _last_index(ids: list[str], milestone_id: str) -> int | None:
    idx = [i for i, m in enumerate(ids) if m == milestone_id]
    return idx[-1] if idx else None


def end_arrival_complete(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The current End arrival procedure is over, so no option may leave the pillar ring.

    In order:

    1. A confident End position within fact ``end.pillars.ring_radius`` of the fountain
       axis: the player is inside the ring -> TRUE, whatever the milestones say.
    2. An open arrival episode -> FALSE: the latest ``end.arrived`` record is later than
       the latest ``end.inside_ring`` record (milestone records are chronological; the
       supervisor records ``end.arrived`` on every End entry, so a re-entry after a death
       opens a new episode and the platform-to-island bridge is allowed again).
    3. ``end.inside_ring`` reached, or the dragon phase is running -> TRUE.
    4. Otherwise (no arrival yet) -> FALSE.
    """
    floor = _floor(args)
    radius = float(args["ring_radius_blocks"])
    if _dimension_confident(view, floor) is Dimension.END:
        pos = confident_value(view.position, floor)
        if pos is not None and math.hypot(pos.x, pos.z) <= radius:
            return True
    ids = view.milestones.ids()
    arrived = _last_index(ids, S.MS_END_ARRIVED)
    inside = _last_index(ids, S.MS_END_INSIDE_RING)
    if arrived is not None and (inside is None or arrived > inside):
        return False
    return inside is not None or view.phase == S.DRAGON_PHASE


def in_end_not_aiming(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """In the End and not verifiably aiming at a crystal or the perched head."""
    floor = _floor(args)
    in_end = _in_dimension_danger_side(view, Dimension.END, floor)
    if in_end is not True:
        return in_end
    aim = _extra_verified(view, S.EXTRA_AIM_TARGET, floor)
    if aim is S.AimTarget.END_CRYSTAL:
        return False
    if aim is S.AimTarget.DRAGON_HEAD and _dragon_perched_verified(view, floor) is True:
        return False  # the catalog exception is the PERCHED head only
    return True


def enderman_in_view(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """An enderman is detected within the provoke range (unknown distance counts as within)."""
    return _mob_presence(view, _floor(args), S.CLS_ENDERMAN, float(args["provoke_range_blocks"]))


def zombified_piglin_in_view(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A zombified piglin is in view (a deflected fireball counts as the player's hit)."""
    return _mob_presence(view, _floor(args), S.CLS_ZOMBIFIED_PIGLIN)


def gold_armour_not_verified(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """No gold armour piece is verified worn.

    Vetoes first (any evidence level): HUD armour 0, or a complete armour-slot reading
    without a gold piece. Then either verifies:

    * ``worldmodel.armor_worn`` with a gold piece (PIXEL_GUI while the inventory screen
      is open, or the LEDGER entry committed from it once the screen closes), or
    * the supervisor milestone ``nether.gold_boots_on`` plus a verified HUD armour of at
      least 1 (the armour bar is always visible, so this holds with the screen closed).
    """
    floor = _floor(args)
    hud = danger_value(view.hud)
    if hud is not None and hud.armor == 0:
        return True
    claimed = _extra_danger(view, S.EXTRA_ARMOR_WORN)
    if claimed is not None and claimed.complete and not any(i in GOLD_ARMOUR_ITEMS for i in claimed.items):
        return True
    worn = _extra_verified(view, S.EXTRA_ARMOR_WORN, floor)
    if worn is not None and any(i in GOLD_ARMOUR_ITEMS for i in worn.items):
        return False
    if view.milestones.reached(S.MS_GOLD_BOOTS_ON):
        hud_v = verified_value(view.hud, floor, view.mode)
        if hud_v is not None and hud_v.armor is not None and hud_v.armor >= 1:
            return False
    return None


def piglin_within_16(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A piglin is (or may be) within the anger radius; walls do not matter for breaking gold or chests."""
    return _mob_presence(view, _floor(args), S.CLS_PIGLIN, float(args["radius_blocks"]))


def piglin_within_16_not_walled(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A piglin within the anger radius and the player is not verified walled in."""
    near = piglin_within_16(view, args)
    if near is False:
        return False
    enc = _extra_verified(view, S.EXTRA_ENCLOSURE, _floor(args))
    if enc is not None and enc.walled_in:
        return False
    return near


def bastion_is_stables(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The bastion at hand is a Stables, or its type is not known yet."""
    floor = _floor(args)
    types = {str(t) for t in args["bastion_types"]}
    if S.STABLES not in types:
        raise ValueError("fact bastion.types does not name the stables type")
    candidates: list[tuple[str | None, bool]] = []  # (type, confident)
    raw = _extra(view, S.EXTRA_BASTION_TYPE)
    t_any = payload(danger_value(raw), str)
    if t_any is not None:
        candidates.append((t_any, payload(confident_value(raw, floor), str) is not None))
    entry = _current_bastion(view, floor)
    if entry is not None:
        bt = entry.attrs.get("bastion_type")
        candidates.append((bt if isinstance(bt, str) else None, entry.confidence >= floor))
    if any(t == S.STABLES for t, _ in candidates):
        return True
    if any(t in types and t != S.STABLES and conf for t, conf in candidates):
        return False
    return None


def _current_bastion(view: WorldView, floor: float) -> CoordEntry | None:
    entries = view.coords.query(CoordKind.BASTION, Dimension.NETHER)
    if not entries:
        return None
    pos = confident_value(view.position, floor)
    if pos is not None:
        return min(entries, key=lambda e: e.pos.horizontal_distance(pos))
    return max(entries, key=lambda e: e.stamp.wall)


def wither_skeleton_in_reach(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A wither skeleton is in view (any distance: there is never a reason to trade hits)."""
    return _mob_presence(view, _floor(args), S.CLS_WITHER_SKELETON)


def not_in_blaze_bunker(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Not verified inside a bunker whose doorway excludes wither skeletons and is one block wide."""
    bunker = _extra_verified(view, S.EXTRA_BLAZE_BUNKER, _floor(args))
    if bunker is None:
        return None
    ok = (
        bunker.in_bunker
        and bunker.doorway_height_blocks is not None
        and bunker.doorway_height_blocks < float(args["wither_skeleton_height"])
        and bunker.doorway_width_blocks is not None
        and bunker.doorway_width_blocks <= int(args["max_doorway_width_blocks"])
        and bunker.spawner_distance_blocks is not None
        and float(args["spawner_min_distance_blocks"]) <= bunker.spawner_distance_blocks <= float(args["spawner_max_distance_blocks"])
    )
    return not ok


def not_on_safe_golem_pillar(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Not verified on top of a pillar of the safe height built before the first hit."""
    stand = _extra_verified(view, S.EXTRA_PILLAR, _floor(args))
    if stand is None:
        return None
    ok = stand.standing_on_top and stand.built_before_engagement and stand.height_blocks >= float(args["safe_height_blocks"])
    return not ok


def _hazards(view: WorldView) -> Reading[Any]:
    return view.hazards


def near_edge(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A deep drop, the void, lava or an unclassified hazard within the edge margin."""
    margin = float(args.get("edge_margin_blocks", _DEFAULT_RISK.edge_sneak_margin_blocks))
    max_drop = float(args.get("max_drop_blocks", _DEFAULT_RISK.max_voluntary_drop_blocks))

    def danger(h: Any) -> bool:
        if not isinstance(h, HazardObservation) or not _within(h.distance_est, margin):
            return False
        if h.kind is HazardKind.DROP:
            return h.depth_blocks is None or h.depth_blocks > max_drop
        return h.kind in (HazardKind.VOID, HazardKind.LAVA, HazardKind.UNKNOWN)

    if _detections_show(view, lambda d: _is_cls(d, S.CLS_HAZARD_LAVA) and _within(d.distance_est, margin)):
        return True
    return _presence(_hazards(view), _floor(args), danger)


def _lava_refuted(view: WorldView) -> Callable[[Any], bool]:
    """Whether a hazard item is a pixel LAVA sighting the F3 block light rules out (:mod:`rsg.motor.physics`, the
    rule the alarm, the sentinel and the walker apply): within ``LAVA_LIGHT_REFUTE_RANGE`` and a known distance only;
    UNKNOWN hazards, lava detections and non-pixel readings are never refuted (DECISIONS 2026-10-08 [cleanup] B-4)."""
    refuted = pixel_lava_refuted(view, danger_value(view.f3), LAVA_LIGHT_REFUTE_RANGE)
    return lambda h: refuted and h.kind is HazardKind.LAVA and h.distance_est is not None and h.distance_est <= LAVA_LIGHT_REFUTE_RANGE


def lava_behind(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Lava within the lava margin that is not verifiably in front of the crosshair."""
    margin = float(args.get("lava_margin_blocks", _DEFAULT_RISK.lava_avoid_margin_blocks))
    front = float(args.get("front_half_angle_deg", GatePolicy().lava_front_half_angle_deg))
    refuted = _lava_refuted(view)

    def danger(h: Any) -> bool:
        if not isinstance(h, HazardObservation) or h.kind not in (HazardKind.LAVA, HazardKind.UNKNOWN):
            return False
        if not _within(h.distance_est, margin) or refuted(h):
            return False
        in_front = h.yaw_offset_deg is not None and abs(h.yaw_offset_deg) < front
        return not in_front

    def lava_det(d: Detection) -> bool:
        if not _is_cls(d, S.CLS_HAZARD_LAVA) or not _within(d.distance_est, margin):
            return False
        return not (d.yaw_offset_deg is not None and abs(d.yaw_offset_deg) < front)

    if _detections_show(view, lava_det):
        return True
    return _presence(_hazards(view), _floor(args), danger)


def fire_res_held_not_active(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A fire resistance potion is held but its effect is not verifiably active."""
    floor = _floor(args)
    counts = [view.item_count(item, variant) for item, variant in S.FIRE_RESISTANCE_ITEMS]
    if any(c is not None and c > 0 for c in counts):
        held: bool | None = True
    elif all(c is not None for c in counts):
        held = False
    else:
        held = None
    if held is False:
        return False
    hud = confident_value(view.hud, floor)
    active: bool | None = None
    if hud is not None and hud.effects is not None:
        active = any(e.effect == S.FIRE_RESISTANCE_EFFECT and (e.remaining_s is None or e.remaining_s > 0) for e in hud.effects)
    if active is True:
        return False
    if held is True and active is False:
        return True
    return None


def lava_within_reach(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Lava (or an unclassified hazard) within block-placement reach."""
    reach = float(args["reach_blocks"])
    refuted = _lava_refuted(view)

    def danger(h: Any) -> bool:
        return isinstance(h, HazardObservation) and h.kind in (HazardKind.LAVA, HazardKind.UNKNOWN) and _within(h.distance_est, reach) and not refuted(h)

    if _detections_show(view, lambda d: _is_cls(d, S.CLS_HAZARD_LAVA) and _within(d.distance_est, reach)):
        return True
    return _presence(_hazards(view), _floor(args), danger)


def frame_cell_water_not_ready(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Water is not verified in or beside the target frame cell (or sits only underneath it)."""
    cell = _extra_verified(view, S.EXTRA_FRAME_CELL, _floor(args))
    if cell is None:
        return None
    return not (cell.water_in_or_beside and not cell.water_only_below)


def _numbers(v: Any) -> list[float] | None:
    if not isinstance(v, (list, tuple)):
        return None
    if not all(isinstance(h, (int, float)) and not isinstance(h, bool) and math.isfinite(h) for h in v):
        return None
    return [float(h) for h in v]


def boat_drop_height_untested(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """A planned boat drop is trusted only at a whole height V14 tested and did not see fail.

    Fact ``boat.fall_immunity_exceptions`` is untested by default (conservative value):
    no height is trusted. Once validated, its measured value is the list of failing
    heights, or ``{failing: [...], tested: [lo, hi]}``. The trusted range is the V14
    procedure range (``GatePolicy.boat_drop_tested_*``, 5..60) narrowed by the overlay's
    ``tested`` range when given. The planned height must be within the policy tolerance of
    a whole block height (V14 tests whole heights only), inside that range and not failing.
    """
    unsafe = args["unsafe_heights"]
    if args.get("used_conservative", True):
        return True
    tested: list[float] | None = None
    if isinstance(unsafe, dict):
        failing = _numbers(unsafe.get("failing"))
        if "tested" in unsafe:
            tested = _numbers(unsafe.get("tested"))
            if tested is None or len(tested) != 2:
                return True
    else:
        failing = _numbers(unsafe)
    if failing is None:
        return True
    lo, hi = float(args["tested_min_blocks"]), float(args["tested_max_blocks"])
    if tested is not None:
        lo, hi = max(lo, min(tested)), min(hi, max(tested))
    planned = _extra_verified(view, S.EXTRA_BOAT_DROP_PLAN, _floor(args))
    if planned is None:
        return None
    whole = round(planned)
    if abs(planned - whole) > float(args["height_tolerance_blocks"]):
        return True  # between tested heights
    if whole < lo or whole > hi:
        return True  # outside the tested range
    bad = {math.floor(h) for h in failing} | {math.ceil(h) for h in failing}
    return whole in bad


def container_not_sealed_near_respawn(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """The bank chest at hand is not a sealed chest beside the ACTIVE respawn point.

    The nearest bank chest in the current dimension must be ``sealed``, ``near_respawn``
    and carry ``respawn_entry_id`` equal to the latest message-confirmed BED_SPAWN entry.
    A chest without the link (e.g. banked beside an older respawn point) never passes.
    """
    floor = _floor(args)
    spawns = [e for e in view.coords.query(CoordKind.BED_SPAWN) if e.attrs.get("confirmed_by_message") is True]
    if not spawns:
        return True  # no confirmed respawn point at all
    active = max(spawns, key=lambda e: e.stamp.wall)
    dim = _dimension_confident(view, floor)
    pos = confident_value(view.position, floor)
    if dim is None or pos is None:
        return None
    chests = view.coords.query(CoordKind.BANK_CHEST, dim)
    if not chests:
        return True
    chest = min(chests, key=lambda e: e.pos.distance(pos))
    ok = (
        chest.attrs.get("sealed") is True
        and chest.attrs.get("near_respawn") is True
        and chest.dimension is active.dimension
        and chest.attrs.get("respawn_entry_id") == active.entry_id  # explicit link required; missing = not ok
    )
    return not ok


# --- exception predicates (TRUE -> exception's safety condition verified) ---------------------------------------


def bed_blast_cover_verified(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """In the End, dragon perched, zero crystals, and the fact's cover block (obsidian) verified between
    player and pillow. A shield never counts (fact shield.blocks_bed_explosion: not before 1.19.3)."""
    floor = _floor(args)
    if verified_value(view.dimension, floor, view.mode) is not Dimension.END:
        return False
    if _dragon_perched_verified(view, floor) is not True:
        return False
    if _crystals_zero_verified(view, floor) is not True:
        return False
    cover = _extra_verified(view, S.EXTRA_BED_COVER, floor)
    if cover is None:
        return None
    return cover.block_id == str(args["cover_block_id"]) and cover.between_player_and_pillow


def water_at_pillar_base_verified(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Water has been verified placed at the base of the pillar being climbed."""
    climb = _extra_verified(view, S.EXTRA_PILLAR_CLIMB, _floor(args))
    return None if climb is None else climb.water_at_base


def in_two_high_roofed_cell(view: WorldView, args: Mapping[str, Any]) -> bool | None:
    """Verified inside a roofed cell lower than an enderman (fact enderman.height)."""
    enc = _extra_verified(view, S.EXTRA_ENCLOSURE, _floor(args))
    if enc is None:
        return None
    return enc.roofed and enc.interior_height_blocks is not None and enc.interior_height_blocks < float(args["enderman_height"])


# --- registry -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GatePredicate:
    name: str
    fn: PredicateFn
    description: str
    on_unknown: OnUnknown
    exception: bool = False


GATE_PREDICATES: tuple[GatePredicate, ...] = (
    GatePredicate("gates.not_in_overworld", not_in_overworld, "player is in the Nether or the End", OnUnknown.TRUE),
    GatePredicate(
        "gates.dragon_not_perched_or_crystals_alive",
        dragon_not_perched_or_crystals_alive,
        "dragon not verified perched, or crystals not verified all down",
        OnUnknown.TRUE,
    ),
    GatePredicate("gates.first_perch_pending", first_perch_pending, "the first dragon perch has not ended", OnUnknown.TRUE),
    GatePredicate("gates.dragon_within_20", dragon_within_20, "dragon within args.radius_blocks (unknown = within)", OnUnknown.TRUE),
    GatePredicate("gates.dragon_flying", dragon_flying, "the dragon is flying", OnUnknown.TRUE),
    GatePredicate(
        "gates.end_arrival_complete", end_arrival_complete, "End arrival episode done (or confidently inside the ring)", OnUnknown.TRUE
    ),
    GatePredicate("gates.in_end_not_aiming", in_end_not_aiming, "in the End and not aiming at a crystal/head", OnUnknown.TRUE),
    GatePredicate("gates.enderman_in_view", enderman_in_view, "enderman detected within provoke range", OnUnknown.TRUE),
    GatePredicate("gates.zombified_piglin_in_view", zombified_piglin_in_view, "zombified piglin in view", OnUnknown.TRUE),
    GatePredicate("gates.gold_armour_not_verified", gold_armour_not_verified, "no gold armour verified worn", OnUnknown.TRUE),
    GatePredicate("gates.piglin_within_16", piglin_within_16, "piglin within args.radius_blocks", OnUnknown.TRUE),
    GatePredicate(
        "gates.piglin_within_16_not_walled",
        piglin_within_16_not_walled,
        "piglin within args.radius_blocks and not verified walled in",
        OnUnknown.TRUE,
    ),
    GatePredicate("gates.bastion_is_stables", bastion_is_stables, "bastion is Stables (or unclassified)", OnUnknown.TRUE),
    GatePredicate("gates.wither_skeleton_in_reach", wither_skeleton_in_reach, "wither skeleton in view", OnUnknown.TRUE),
    GatePredicate("gates.not_in_blaze_bunker", not_in_blaze_bunker, "not verified in the 1x2 blaze bunker", OnUnknown.TRUE),
    GatePredicate("gates.not_on_safe_golem_pillar", not_on_safe_golem_pillar, "not verified on a safe golem pillar", OnUnknown.TRUE),
    GatePredicate("gates.near_edge", near_edge, "deep drop / void / lava within the edge margin", OnUnknown.TRUE),
    GatePredicate("gates.lava_behind", lava_behind, "lava within the lava margin, not in front", OnUnknown.TRUE),
    GatePredicate(
        "gates.fire_res_held_not_active", fire_res_held_not_active, "fire resistance potion held, effect not active", OnUnknown.TRUE
    ),
    GatePredicate("gates.lava_within_reach", lava_within_reach, "lava within block-placement reach", OnUnknown.TRUE),
    GatePredicate(
        "gates.frame_cell_water_not_ready", frame_cell_water_not_ready, "water not verified in/beside the frame cell", OnUnknown.TRUE
    ),
    GatePredicate("gates.boat_drop_height_untested", boat_drop_height_untested, "boat drop height not validated safe", OnUnknown.TRUE),
    GatePredicate(
        "gates.container_not_sealed_near_respawn",
        container_not_sealed_near_respawn,
        "bank chest is not sealed beside the active respawn point",
        OnUnknown.TRUE,
    ),
    GatePredicate(
        "gates.bed_blast_cover_verified",
        bed_blast_cover_verified,
        "End, dragon perched, 0 crystals, obsidian verified between player and pillow",
        OnUnknown.FALSE,
        exception=True,
    ),
    GatePredicate(
        "gates.water_at_pillar_base_verified",
        water_at_pillar_base_verified,
        "water verified at the climbed pillar's base",
        OnUnknown.FALSE,
        exception=True,
    ),
    GatePredicate(
        "gates.in_two_high_roofed_cell",
        in_two_high_roofed_cell,
        "verified in a roofed cell lower than an enderman",
        OnUnknown.FALSE,
        exception=True,
    ),
)

GATE_PREDICATE_NAMES: frozenset[str] = frozenset(p.name for p in GATE_PREDICATES)
_BY_NAME: dict[str, GatePredicate] = {p.name: p for p in GATE_PREDICATES}


def register_gate_predicates(registry: PredicateRegistry) -> PredicateRegistry:
    """Register every ``gates.*`` predicate (idempotent for our own registrations).

    Raises ``ValueError`` if a ``gates.*`` name is already bound to a foreign
    implementation: the namespace belongs to this module, and a silent override could
    weaken a hard-safety gate.
    """
    existing = set(registry.names())
    for p in GATE_PREDICATES:
        if p.name in existing:
            if registry._defs[p.name].fn is not p.fn:  # noqa: SLF001 - core exposes no accessor for the fn
                raise ValueError(f"predicate {p.name!r} is registered with a foreign implementation")
            continue
        registry.register(p.name, p.fn, p.description, p.on_unknown)
    return registry


def gate_predicate(name: str) -> GatePredicate:
    return _BY_NAME[name]


# --- argument builders -------------------------------------------------------------------------------------------


@dataclass
class ArgContext:
    """Builds predicate args from facts, risk policy and gate policy, recording every fact used."""

    facts: FactBase
    risk: RiskPolicy
    policy: GatePolicy
    lookups: dict[str, FactLookup] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)

    def lookup(self, fact_id: str) -> FactLookup:
        try:
            lk = self.facts.value(fact_id)
        except FactNotFound:
            if fact_id not in self.missing:
                self.missing.append(fact_id)
            raise
        self.lookups[fact_id] = lk
        return lk

    def fact(self, fact_id: str) -> Any:
        return self.lookup(fact_id).value

    def num(self, fact_id: str, key: str | None = None) -> float:
        v = self.fact(fact_id)
        if key is not None:
            if not isinstance(v, dict) or key not in v:
                raise TypeError(f"fact {fact_id} has no numeric field {key!r}")
            v = v[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id}{'.' + key if key else ''} is not numeric")
        return float(v)

    def optional_num(self, fact_id: str, fallback: float) -> float:
        """A fact that may be absent from the base: use the (conservative) fallback, recorded as missing."""
        if fact_id not in self.facts:
            if fact_id not in self.missing:
                self.missing.append(fact_id)
            return fallback
        return self.num(fact_id)


ArgBuilder = Callable[[ArgContext], dict[str, Any]]


def _none(ctx: ArgContext) -> dict[str, Any]:
    return {}


ARG_BUILDERS: dict[str, ArgBuilder] = {
    "gates.not_in_overworld": _none,
    "gates.dragon_not_perched_or_crystals_alive": _none,
    "gates.first_perch_pending": _none,
    "gates.dragon_within_20": lambda c: {"radius_blocks": c.policy.dragon_jump_guard_blocks},
    "gates.dragon_flying": _none,
    "gates.end_arrival_complete": lambda c: {"ring_radius_blocks": c.num("end.pillars", "ring_radius")},
    "gates.in_end_not_aiming": _none,
    "gates.enderman_in_view": lambda c: {"provoke_range_blocks": c.num("enderman.provoke_look", "range_blocks")},
    "gates.zombified_piglin_in_view": _none,
    "gates.gold_armour_not_verified": _none,
    "gates.piglin_within_16": lambda c: {"radius_blocks": c.num("piglin.gold_anger_radius")},
    "gates.piglin_within_16_not_walled": lambda c: {"radius_blocks": c.num("piglin.gold_anger_radius")},
    "gates.bastion_is_stables": lambda c: {"bastion_types": list(c.fact("bastion.types"))},
    "gates.wither_skeleton_in_reach": _none,
    "gates.not_in_blaze_bunker": lambda c: {
        "wither_skeleton_height": c.num("wither_skeleton.height"),
        "max_doorway_width_blocks": c.policy.bunker_doorway_max_width_blocks,
        "spawner_min_distance_blocks": c.policy.bunker_spawner_min_distance_blocks,
        "spawner_max_distance_blocks": c.policy.bunker_spawner_max_distance_blocks,
    },
    "gates.not_on_safe_golem_pillar": lambda c: {"safe_height_blocks": c.num("golem.safe_pillar_height")},
    "gates.near_edge": lambda c: {
        "edge_margin_blocks": c.risk.edge_sneak_margin_blocks,
        "max_drop_blocks": c.risk.max_voluntary_drop_blocks,
    },
    "gates.lava_behind": lambda c: {
        "lava_margin_blocks": c.risk.lava_avoid_margin_blocks,
        "front_half_angle_deg": c.policy.lava_front_half_angle_deg,
    },
    "gates.fire_res_held_not_active": _none,
    "gates.lava_within_reach": lambda c: {
        "reach_blocks": c.optional_num(c.policy.block_reach_fact_id, c.policy.block_reach_fallback_blocks)
    },
    "gates.frame_cell_water_not_ready": _none,
    "gates.boat_drop_height_untested": lambda c: _boat_args(c),
    "gates.container_not_sealed_near_respawn": _none,
    "gates.bed_blast_cover_verified": lambda c: _bed_cover_args(c),
    "gates.water_at_pillar_base_verified": _none,
    "gates.in_two_high_roofed_cell": lambda c: {"enderman_height": c.num("enderman.height")},
}


def _boat_args(c: ArgContext) -> dict[str, Any]:
    lk = c.lookup("boat.fall_immunity_exceptions")
    return {
        "unsafe_heights": lk.value,
        "used_conservative": lk.used_conservative,
        "tested_min_blocks": c.policy.boat_drop_tested_min_blocks,
        "tested_max_blocks": c.policy.boat_drop_tested_max_blocks,
        "height_tolerance_blocks": c.policy.boat_drop_height_tolerance_blocks,
    }


def _bed_cover_args(c: ArgContext) -> dict[str, Any]:
    block = c.fact("bed.blast_shield_block")
    if not isinstance(block, str):
        raise TypeError("fact bed.blast_shield_block must name a block id")
    c.lookup("shield.blocks_bed_explosion")  # recorded: the shield is never counted as cover (V02)
    return {"cover_block_id": block}


def build_args(name: str, ctx: ArgContext) -> dict[str, Any]:
    """Args for ``name`` (always including the confidence floor). Raises when a needed fact is missing."""
    builder = ARG_BUILDERS.get(name, _none)
    args = dict(builder(ctx))
    args["min_confidence"] = ctx.risk.min_perception_confidence
    return args
