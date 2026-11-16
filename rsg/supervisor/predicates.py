"""Every ``supervisor.*`` predicate named in ``phases.yaml`` and ``invariants.yaml``.

Registered as closures over one :class:`SupervisorContext` with
:func:`register_supervisor_predicates`. Each predicate states its default ``on_unknown``:

* **Exit-gate conditions** (portal lit, respawn near, eye sank, inside the ring, credits)
  default to FALSE: a phase is never left on missing evidence (the clock also forces
  FALSE for every exit condition).
* **Progress deadlines** (no structure chosen, no iron in hand, kit incomplete, exposed on
  the surface, no surface lava found) default to TRUE: their fallbacks are the safe, slower branch (go
  structureless, staircase down, re-plan, sleep or seal in, cave lava), so an unreadable state takes
  the conservative branch.
* **Situation deadlines** that switch routes or run tactical skills on a perceived
  situation (stables, gold gone, quadrants exhausted, two blazes charging, bedrock
  without bricks, a deep branch, a platform gap or burial) default to FALSE: they need
  positive evidence, and the gates and alarms cover the unknown case.
* **Invariant checks** return ``holds`` (``None`` when undeterminable); the monitor, not
  the predicate default, decides what an unknown means.
"""

from typing import Any, Callable, Mapping

from rsg.core.errors import FactNotFound
from rsg.core.ledger import CoordKind
from rsg.core.observation import EyeBehaviour, ScreenType
from rsg.core.predicates import OnUnknown, PredicateRegistry
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import WorldView
from rsg.gates.policy import confident_value, danger_value
from rsg.gates.signals import EXTRA_BASTION_TYPE, EXTRA_ENCLOSURE, FIRE_RESISTANCE_EFFECT, STABLES

from .context import SupervisorContext
from .invariants import INVARIANT_CHECKS
from .readings import (
    IRON_ITEMS,
    accepted,
    bed_spawn,
    count_matching,
    count_of,
    dimension_of,
    entry_destroyed,
    extra_payload,
    latest,
    position_of,
)
from .signals import (
    EXTRA_BASTION_GOLD,
    EXTRA_DIG,
    EXTRA_END_ARRIVAL,
    EXTRA_NETHER_SEARCH,
    EXTRA_PORTAL_FRAMES,
    EXTRA_STRONGHOLD_SEARCH,
    BastionGold,
    DigState,
    EndArrival,
    NetherSearch,
    PortalFrames,
    StrongholdSearch,
    enclosure_geometry,
)

__all__ = [
    "OW_STRUCTURE_KINDS",
    "SUPERVISOR_PREDICATES",
    "SupervisorPredicate",
    "register_supervisor_predicates",
    "respawn_set_near",
    "ring_radius",
    "spare_kit_chest_near",
]

Args = Mapping[str, Any]
SupervisorPredicate = Callable[[WorldView, Args, SupervisorContext], bool | None]

OW_STRUCTURE_KINDS: frozenset[CoordKind] = frozenset(
    {CoordKind.VILLAGE, CoordKind.SHIPWRECK, CoordKind.BURIED_TREASURE, CoordKind.RUINED_PORTAL}
)
NETHER_STRUCTURE_KINDS: frozenset[CoordKind] = frozenset({CoordKind.BASTION, CoordKind.FORTRESS})
PEARL = "minecraft:ender_pearl"
GOLD_ITEMS = ("minecraft:gold_ingot", "minecraft:gold_block")
BLAZE = "entity.minecraft.blaze"
CHARGING = "charging"
BEDROCK = "minecraft:bedrock"
STONE_BRICK_CLASSES = ("block.minecraft.stone_bricks", "block.minecraft.mossy_stone_bricks", "block.minecraft.cracked_stone_bricks")


def _reached(view: WorldView, *ids: str) -> bool:
    return any(view.milestones.reached(i) for i in ids)


# --- overworld deadlines ------------------------------------------------------------------------------------


def no_structure_chosen(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE until the run commits to an Overworld structure (directive target or a ``chosen`` entry)."""
    if ctx.structure_choice is not None:
        return False
    for e in view.coords.query(None, Dimension.OVERWORLD):
        if e.kind in OW_STRUCTURE_KINDS and e.attrs.get("chosen") is True:
            return False
    return True


def no_iron_in_hand(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE when the verified inventory holds no iron (ore, ingots, nuggets or iron kit)."""
    n = count_matching(view, IRON_ITEMS)
    return None if n is None else n == 0


def kit_incomplete(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE when the Overworld exit gate's items or food budget are short (M01 goal graph)."""
    spec = ctx.phase_table.phase(a.get("phase", "overworld_kit"))
    check = ctx.exit_gates.check(spec, view.inventory, following_eyes=ctx.following_eyes)
    if check is None or check.items_satisfied is None:
        return None
    return not check.items_satisfied


def exposed_on_surface(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE unless the player is verifiably elsewhere than the Overworld or sealed in.

    The dusk rule: sleep, or work underground with the entrance sealed. Only a confident
    enclosure reading (walled in and roofed) or a confident non-Overworld dimension
    proves the player is not exposed; F3 sky light 0 alone does not (a cave is not sealed).
    """
    dim = dimension_of(view, ctx.floor())
    if dim is not None and dim is not Dimension.OVERWORLD:
        return False
    last = view.dimension
    if dim is None and last is not None and last.known and last.value != Dimension.OVERWORLD:
        # a stale reading still names the dimension: it changes only through a portal (live 2026-11-16: each pie_scan
        # hid F3 for ~10 s, the Nether reading went stale under the floor and the Overworld dusk gate fired in the Nether)
        return False
    r = view.extra(EXTRA_ENCLOSURE)
    if r is not None:
        enc, _w = enclosure_geometry(confident_value(r, ctx.floor()))
        if enc is not None and enc.walled_in and enc.roofed:
            return False
    if dim is None:
        return None
    return True


# --- portal --------------------------------------------------------------------------------------------------


def portal_lit(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if _reached(view, "portal.lit", "portal.entered_nether"):
        return True
    if accepted(view, CoordKind.OW_PORTAL, Dimension.OVERWORLD):
        return True
    return dimension_of(view, ctx.floor()) is Dimension.NETHER


def no_surface_lava_found(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE until a surface lava pool is recorded (or the portal is already under way)."""
    if _reached(view, "portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether"):
        return False
    return not accepted(view, CoordKind.LAVA_POOL, Dimension.OVERWORLD)


def _anchor_kind(name: Any) -> CoordKind | None:
    try:
        return CoordKind(str(name))
    except ValueError:
        return None


def _near(view: WorldView, a: Args, target: CoordKind, ok: Callable[[Any], bool]) -> bool | None:
    kind = _anchor_kind(a.get("anchor"))
    if kind is None:
        raise ValueError(f"unknown anchor {a.get('anchor')!r}")
    max_blocks = float(a["max_blocks"])
    anchors = view.coords.query(kind)
    if not anchors:
        return None
    cands = [e for e in view.coords.query(target) if ok(e)]
    for anc in anchors:
        for e in cands:
            if e.dimension is anc.dimension and e.pos.distance(anc.pos) <= max_blocks:
                return True
    return False


def respawn_set_near(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """A message-confirmed, active respawn point within ``max_blocks`` of the ``anchor`` entry."""
    kind = _anchor_kind(a.get("anchor"))
    if kind is None:
        raise ValueError(f"unknown anchor {a.get('anchor')!r}")
    if not view.coords.query(kind):
        return None
    bed = bed_spawn(view)
    if bed is None:
        return False
    return _near(view, a, CoordKind.BED_SPAWN, lambda e: e.entry_id == bed.entry_id)


def spare_kit_chest_near(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """An intact spare-kit chest within ``max_blocks`` of the ``anchor`` entry."""
    return _near(view, a, CoordKind.SPARE_KIT_CHEST, lambda e: not entry_destroyed(e))


# --- nether search and pearls ----------------------------------------------------------------------------------


def structure_bearing_known(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if _reached(view, "nether.bastion_bearing", "nether.fortress_bearing"):
        return True
    return any(e.kind in NETHER_STRUCTURE_KINDS for e in view.coords.query(None, Dimension.NETHER))


def inner_quadrants_exhausted(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if structure_bearing_known(view, a, ctx):
        return False
    s = extra_payload(view, EXTRA_NETHER_SEARCH, NetherSearch, floor=ctx.floor())
    return None if s is None else s.exhausted


def _bastion_type(view: WorldView, ctx: SupervisorContext) -> str | None:
    t = confident_value(view.extra(EXTRA_BASTION_TYPE), ctx.floor()) if view.extra(EXTRA_BASTION_TYPE) else None
    if isinstance(t, str):
        return t
    e = latest(accepted(view, CoordKind.BASTION, Dimension.NETHER))
    if e is not None and isinstance(e.attrs.get("bastion_type"), str) and e.attrs["bastion_type"] != "unknown":
        return str(e.attrs["bastion_type"])
    return None


def bastion_is_stables(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    t = _bastion_type(view, ctx)
    return None if t is None else t == STABLES


def _pearl_target(ctx: SupervisorContext) -> int | None:
    for gi in ctx.phase_table.phase("pearls").exit_gate.items:
        if gi.item == PEARL:
            return gi.min_if_following_eyes if (ctx.following_eyes and gi.min_if_following_eyes) else gi.min
    return None


def gold_gone_short_of_target(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE when no gold is held, the bastion's gold is reported exhausted and pearls are short."""
    target = _pearl_target(ctx)
    pearls = count_of(view, PEARL)
    gold = count_matching(view, GOLD_ITEMS)
    if target is None or pearls is None or gold is None:
        return None
    if pearls >= target or gold > 0:
        return False
    g = extra_payload(view, EXTRA_BASTION_GOLD, BastionGold, floor=ctx.floor())
    return None if g is None else g.exhausted


# --- fortress ----------------------------------------------------------------------------------------------------


def blazes_charging_without_fire_res(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE when at least ``min_blazes`` blazes (or the stricter risk policy limit + 1) are charging and no fire resistance is active."""
    dets = danger_value(view.detections)
    if dets is None:
        return None
    limit = int(a.get("min_blazes", 2))
    limit = min(limit, ctx.risk_policy().max_charging_blazes_without_fire_res + 1)
    charging = sum(1 for d in dets if d.cls.startswith(BLAZE) and CHARGING in d.tags)
    if charging < max(1, limit):
        return False
    hud = confident_value(view.hud, ctx.floor())
    effects = None if hud is None else hud.effects
    if effects is not None and any(e.effect == FIRE_RESISTANCE_EFFECT for e in effects):
        return False
    return True


# --- exit, stronghold ---------------------------------------------------------------------------------------------


def eye_sank(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if _reached(view, "exit.eye_sank"):
        return True
    for e in view.coords.query(CoordKind.EYE_THROW):
        if str(e.attrs.get("behaviour", "")).lower() == EyeBehaviour.SINKING.value:
            return True
    eye = confident_value(view.eye, ctx.floor())
    return eye is not None and eye.behaviour is EyeBehaviour.SINKING


def bedrock_without_stone_bricks(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if _reached(view, "stronghold.entered") or accepted(view, CoordKind.STRONGHOLD_ENTRANCE):
        return False
    dig = extra_payload(view, EXTRA_DIG, DigState, floor=ctx.floor())
    if dig is not None:
        return dig.bedrock_reached and not dig.stone_bricks_seen
    f3 = confident_value(view.f3, ctx.floor())
    if f3 is None or f3.targeted_block_id is None:
        return None
    if f3.targeted_block_id != BEDROCK:
        return False
    dets = danger_value(view.detections) or ()
    return not any(d.cls in STONE_BRICK_CLASSES for d in dets)


def frames_filled_but_one(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if _reached(view, "stronghold.frames_filled_but_one", "stronghold.portal_active"):
        return True
    f = extra_payload(view, EXTRA_PORTAL_FRAMES, PortalFrames, floor=ctx.floor())
    if f is None or f.filled is None or f.total is None:
        return None
    return f.filled >= f.total - 1


def dfs_depth_exceeds(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    s = extra_payload(view, EXTRA_STRONGHOLD_SEARCH, StrongholdSearch, floor=ctx.floor())
    return None if s is None else s.depth_rooms > int(a["max_rooms"])


# --- end --------------------------------------------------------------------------------------------------------------


def ring_radius(ctx: SupervisorContext) -> float:
    """The End pillar ring radius (fact ``end.pillars``); a missing fact is a ValueError (unknown)."""
    try:
        pillars = ctx.facts.value("end.pillars").value
    except FactNotFound as exc:
        raise ValueError(f"fact end.pillars unavailable: {exc}") from exc
    if not isinstance(pillars, dict) or "ring_radius" not in pillars:
        raise ValueError("fact end.pillars has no ring_radius")
    return float(pillars["ring_radius"])


def inside_pillar_ring(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """In the End with a confident position within the pillar ring radius of the fountain axis."""
    dim = dimension_of(view, ctx.floor())
    if dim is None:
        return None
    if dim is not Dimension.END:
        return False
    pos = position_of(view, ctx.floor())
    if pos is None:
        return None
    return pos.horizontal_distance(Vec3(0.0, pos.y, 0.0)) <= ring_radius(ctx)


def platform_gap(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    arr = extra_payload(view, EXTRA_END_ARRIVAL, EndArrival, floor=ctx.floor())
    return None if arr is None else arr.kind == "gap"


def platform_buried(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    arr = extra_payload(view, EXTRA_END_ARRIVAL, EndArrival, floor=ctx.floor())
    return None if arr is None else arr.kind == "buried"


def credits_seen(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    if _reached(view, "dragon.exit_portal_entered"):
        return True
    scr = confident_value(view.screen, ctx.floor())
    if scr is None:
        return None
    return scr.screen is ScreenType.CREDITS


def died_in_end(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
    """TRUE while a death in the End has not been answered by a re-entry (set by the death handler)."""
    return ctx.end_death_pending


SUPERVISOR_PREDICATES: dict[str, tuple[SupervisorPredicate, str, OnUnknown]] = {
    "supervisor.no_structure_chosen": (no_structure_chosen, "no Overworld structure committed to", OnUnknown.TRUE),
    "supervisor.no_iron_in_hand": (no_iron_in_hand, "verified inventory holds no iron", OnUnknown.TRUE),
    "supervisor.kit_incomplete": (kit_incomplete, "Overworld exit gate items or food short", OnUnknown.TRUE),
    "supervisor.exposed_on_surface": (exposed_on_surface, "in the Overworld and not sealed in", OnUnknown.TRUE),
    "supervisor.no_surface_lava_found": (no_surface_lava_found, "no surface lava pool recorded", OnUnknown.TRUE),
    "supervisor.portal_lit": (portal_lit, "a lit Overworld portal is recorded", OnUnknown.FALSE),
    "supervisor.respawn_set_near": (respawn_set_near, "confirmed respawn point near args.anchor", OnUnknown.FALSE),
    "supervisor.spare_kit_chest_near": (spare_kit_chest_near, "spare-kit chest near args.anchor", OnUnknown.FALSE),
    "supervisor.structure_bearing_known": (structure_bearing_known, "bastion or fortress bearing recorded", OnUnknown.FALSE),
    "supervisor.inner_quadrants_exhausted": (inner_quadrants_exhausted, "inner Nether quadrants searched without a bearing", OnUnknown.FALSE),
    "supervisor.bastion_is_stables": (bastion_is_stables, "target bastion is a Stables", OnUnknown.FALSE),
    "supervisor.gold_gone_short_of_target": (gold_gone_short_of_target, "bastion gold exhausted with pearls short", OnUnknown.FALSE),
    "supervisor.blazes_charging_without_fire_res": (blazes_charging_without_fire_res, "args.min_blazes charging, no fire resistance", OnUnknown.FALSE),
    "supervisor.eye_sank": (eye_sank, "a thrown eye sank", OnUnknown.FALSE),
    "supervisor.bedrock_without_stone_bricks": (bedrock_without_stone_bricks, "bedrock reached without stone bricks", OnUnknown.FALSE),
    "supervisor.frames_filled_but_one": (frames_filled_but_one, "all End portal frames but one filled", OnUnknown.FALSE),
    "supervisor.dfs_depth_exceeds": (dfs_depth_exceeds, "stronghold branch deeper than args.max_rooms", OnUnknown.FALSE),
    "supervisor.inside_pillar_ring": (inside_pillar_ring, "in the End inside the pillar ring", OnUnknown.FALSE),
    "supervisor.platform_gap": (platform_gap, "End platform separated by a gap", OnUnknown.FALSE),
    "supervisor.platform_buried": (platform_buried, "End platform buried", OnUnknown.FALSE),
    "supervisor.credits_seen": (credits_seen, "credits screen seen (exit portal entered)", OnUnknown.FALSE),
    "supervisor.died_in_end": (died_in_end, "an End death awaits re-entry", OnUnknown.FALSE),
}


def _invariant_predicate(name: str) -> SupervisorPredicate:
    check = INVARIANT_CHECKS[name]

    def fn(view: WorldView, a: Args, ctx: SupervisorContext) -> bool | None:
        return check(view, ctx).holds

    return fn


def register_supervisor_predicates(registry: PredicateRegistry, ctx: SupervisorContext, *, replace: bool = False) -> PredicateRegistry:
    """Register every ``supervisor.*`` predicate bound to ``ctx`` (one context per run).

    A second registration into the same registry raises unless ``replace=True`` (tests
    rebuild supervisors over one registry).
    """

    def bind(fn: SupervisorPredicate) -> Callable[[WorldView, Args], bool | None]:
        return lambda view, args: fn(view, args, ctx)

    for name, (fn, desc, unk) in SUPERVISOR_PREDICATES.items():
        registry.register(name, bind(fn), desc, unk, replace=replace)
    for name in INVARIANT_CHECKS:
        registry.register(name, bind(_invariant_predicate(name)), f"invariant check {name}", OnUnknown.FALSE, replace=replace)
    return registry

