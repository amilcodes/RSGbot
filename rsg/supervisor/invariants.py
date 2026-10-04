"""Invariants INV-A..INV-G (``invariants.yaml``): code checks evaluated at 1 Hz, and their actions.

Each check returns a core :class:`~rsg.core.supervision.InvariantResult`: ``holds`` is True,
False (violated) or ``None`` (undeterminable now: logged nowhere, re-checked next tick).
The same checks back the ``supervisor.inv_*`` predicates (``holds`` is the predicate
value). Models cannot change invariants: the directive schema has no field for them,
and nothing here reads a directive.

Actions (from each invariant's ``on_violation`` text, see :data:`INVARIANT_ACTIONS`):

    INV-A  force survival.bank_or_retrieve (a chest whose contents were never read is
           unknown, not safe, unless it is sealed beside the active respawn point; it is a
           violation when irreplaceables left the inventory since it was placed)
    INV-B  preempt to endgame.fill_frames_but_one
    INV-C  force survival.bank_objectives; the risky leg's other options are withheld (exclusive)
    INV-D  active from the moment the base exists (portal frame cast or lit, a proposed or
           accepted portal entry; the portal room in the stronghold): block the phase exit;
           force survival.set_respawn, then survival.place_spare_kit, exclusively (the
           portal-entry option is withheld until both are done). Never forced while the
           player is confidently in another dimension than the base: the violation then
           only blocks the exit and re-plans (go back first)
    INV-E  force survival.eat (REFLEX priority, preempting, when health is dropping)
    INV-F  force survival.reinforce_shelter before resting
    INV-G  force a re-plan (the strategist request did not restate the goal)

Rule geometry not in the fact base (INV-F) comes from :class:`SupervisorPolicy`.
"""

from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable

from rsg.core.catalogs import load_invariants
from rsg.core.errors import FactNotFound
from rsg.core.events import EventBus, InvariantViolated
from rsg.core.items import ItemId
from rsg.core.knowledge import PhaseId
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.supervision import InvariantResult, InvariantSpec
from rsg.core.units import Dimension
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.policy import confident_value
from rsg.gates.signals import EXTRA_ENCLOSURE, FIRE_RESISTANCE_ITEMS
from rsg.knowledge.foods import should_eat

from .config import InvariantConfig
from .context import SupervisorContext
from .readings import (
    bed_spawn,
    chest_contents,
    count_of,
    dimension_of,
    entry_destroyed,
    extra_payload,
    irreplaceables_in,
)
from .signals import EXTRA_PORTAL_FRAMES, PortalFrames, enclosure_geometry

__all__ = [
    "INVARIANT_ACTIONS",
    "INVARIANT_CHECKS",
    "InvariantAction",
    "InvariantMonitor",
    "InvariantVerdict",
    "anchor_args",
    "check_banked_before_risky_leg",
    "check_eat_policy",
    "check_eyes_into_frames",
    "check_goal_restated",
    "check_irreplaceables_protected",
    "check_respawn_and_spare_kit",
    "check_shelter_geometry",
]

PEARL: ItemId = "minecraft:ender_pearl"
EYE: ItemId = "minecraft:ender_eye"
MS_FRAMES_FILLED = "stronghold.frames_filled_but_one"
MS_PORTAL_ACTIVE = "stronghold.portal_active"
MS_OBJECTIVES_BANKED = "fortress.objectives_banked"
_BASE_STARTED: dict[PhaseId, tuple[str, ...]] = {
    PhaseId.PORTAL: ("portal.frame_cast", "portal.lit"),
    PhaseId.STRONGHOLD: ("stronghold.portal_room",),
}
"""Milestones that show the base exists although its coordinate entry may not be accepted yet."""


@dataclass(frozen=True)
class InvariantAction:
    """What the supervisor does about a violation."""

    skills: tuple[str, ...] = ()
    preempt: bool = False
    exclusive: bool = False
    block_exit: bool = False
    replan: bool = False
    reflex_when_health_dropping: bool = False
    replan_without_action: bool = False  # a violation that forces no skill (wrong dimension) re-plans instead


INVARIANT_ACTIONS: dict[str, InvariantAction] = {
    "INV-A": InvariantAction(skills=("survival.bank_or_retrieve",)),
    "INV-B": InvariantAction(skills=("endgame.fill_frames_but_one",), preempt=True),
    "INV-C": InvariantAction(skills=("survival.bank_objectives",), exclusive=True),
    "INV-D": InvariantAction(
        skills=("survival.set_respawn", "survival.place_spare_kit"), block_exit=True, exclusive=True, replan_without_action=True
    ),
    "INV-E": InvariantAction(skills=("survival.eat",), reflex_when_health_dropping=True),
    "INV-F": InvariantAction(skills=("survival.reinforce_shelter",)),
    "INV-G": InvariantAction(replan=True),
}


def _ok(inv: str, detail: str = "") -> InvariantResult:
    return InvariantResult(invariant_id=inv, holds=True, detail=detail)


def _unknown(inv: str, detail: str) -> InvariantResult:
    return InvariantResult(invariant_id=inv, holds=None, detail=detail)


def _violated(inv: str, detail: str, action: str | None) -> InvariantResult:
    return InvariantResult(invariant_id=inv, holds=False, detail=detail, required_action=action)


def _label(counts: dict[tuple[ItemId, str | None], int]) -> str:
    return ", ".join(f"{n}x {i.split(':')[-1]}{'[' + v + ']' if v else ''}" for (i, v), n in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")))


# --- INV-A ---------------------------------------------------------------------------------------------------


def check_irreplaceables_protected(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    """Irreplaceables are carried or in a sealed chest linked to the active respawn point."""
    inv = "INV-A"
    bed = bed_spawn(view)
    problems: list[str] = []
    protected: dict[tuple[ItemId, str | None], int] = {}
    destroyed: list[dict[tuple[ItemId, str | None], int]] = []
    unread: list[CoordEntry] = []
    for e in view.coords.entries:
        if e.kind not in (CoordKind.BANK_CHEST, CoordKind.SPARE_KIT_CHEST):
            continue
        if e.status is EntryStatus.PROPOSED or e.attrs.get("recovered") is True:
            continue
        gone = entry_destroyed(e)
        if e.status is EntryStatus.RETIRED and not gone:
            continue  # superseded entry, not a container any more
        contents = chest_contents(e)
        if contents is None:
            linked = bed is not None and e.attrs.get("sealed") is True and e.attrs.get("respawn_entry_id") == bed.entry_id
            if not linked or gone:
                unread.append(e)  # never read and not verifiably protected: judged below, never "safe"
            continue
        irr = irreplaceables_in(contents)
        if not irr:
            continue
        if gone:
            destroyed.append(irr)
            continue
        if e.attrs.get("sealed") is not True:
            problems.append(f"{e.entry_id} holds {_label(irr)} but is not sealed")
        elif bed is None:
            problems.append(f"{e.entry_id} holds {_label(irr)} with no active respawn point")
        elif e.attrs.get("respawn_entry_id") != bed.entry_id:
            problems.append(f"{e.entry_id} holds {_label(irr)} but is not beside the active respawn point")
        else:
            for k, n in irr.items():
                protected[k] = protected.get(k, 0) + n
    if destroyed:
        # A destroyed container's irreplaceables are on the ground (or gone) until they are carried
        # again or re-banked: compare against the inventory plus intact protected banks.
        if not view.inventory.known:
            return _unknown(inv, "a bank chest was destroyed and the inventory is not verified")
        for irr in destroyed:
            short = {
                k: n
                for k, n in irr.items()
                if (view.inventory.count(k[0], k[1]) or 0) + protected.get(k, 0) < n
            }
            if short:
                problems.append(f"destroyed chest held {_label(short)} that is neither carried nor re-banked")
    unknowns: list[str] = []
    for e in unread:
        gone_items = _irreplaceables_gone_since(view, ctx, e.stamp.tick, protected)
        if gone_items:
            problems.append(f"{e.entry_id} contents never read, and {_label(gone_items)} left the inventory since it was placed")
        else:
            unknowns.append(f"{e.entry_id} contents never read and not sealed beside the active respawn point")
    if problems:
        return _violated(inv, "; ".join(problems), INVARIANT_ACTIONS[inv].skills[0])
    if unknowns:
        return _unknown(inv, "; ".join(unknowns))
    return _ok(inv)


def _irreplaceables_gone_since(
    view: WorldView, ctx: SupervisorContext, tick: int | None, protected: dict[tuple[ItemId, str | None], int]
) -> dict[tuple[ItemId, str | None], int]:
    """Irreplaceables carried just before ``tick`` that are neither carried now nor in a protected chest."""
    if tick is None or not view.inventory.known:
        return {}
    before: dict[tuple[ItemId, str | None], int] | None = None
    for t, counts in ctx.irreplaceable_history:
        if t <= tick:
            before = counts
        else:
            break
    if not before:
        return {}
    now = irreplaceables_in(view.inventory.counts())
    return {k: n - now.get(k, 0) - protected.get(k, 0) for k, n in before.items() if now.get(k, 0) + protected.get(k, 0) < n}


# --- INV-B ---------------------------------------------------------------------------------------------------


def check_eyes_into_frames(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    """In the portal room, with eyes held and frames visible, all frames but one get filled at once."""
    inv = "INV-B"
    if ctx.phase is not PhaseId.STRONGHOLD:
        return _ok(inv, "not in the stronghold phase")
    if view.milestones.reached(MS_FRAMES_FILLED) or view.milestones.reached(MS_PORTAL_ACTIVE):
        return _ok(inv, "frames already filled")
    frames = extra_payload(view, EXTRA_PORTAL_FRAMES, PortalFrames, floor=ctx.floor())
    if frames is None:
        return _ok(inv, "no frames in view") if view.extra(EXTRA_PORTAL_FRAMES) is None else _unknown(inv, "frame reading not confident")
    if not frames.visible:
        return _ok(inv, "frames not visible")
    eyes = count_of(view, EYE)
    if eyes is None:
        return _unknown(inv, "inventory not verified")
    if eyes <= 0:
        return _ok(inv, "no eyes held")
    if frames.filled is not None and frames.total is not None and frames.filled >= frames.total - 1:
        return _ok(inv, "all frames but one filled")
    return _violated(inv, f"{eyes} eyes held and frames visible ({frames.filled}/{frames.total} filled)", INVARIANT_ACTIONS[inv].skills[0])


# --- INV-C ---------------------------------------------------------------------------------------------------


def _fire_res_potions(view: WorldView) -> int | None:
    if not view.inventory.known:
        return None
    return sum(view.inventory.count(i, v) or 0 for i, v in FIRE_RESISTANCE_ITEMS)


def check_banked_before_risky_leg(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    """Before the fortress leg, pearls and spare potions are banked (one fire resistance kept)."""
    inv = "INV-C"
    if ctx.phase is not PhaseId.FORTRESS:
        return _ok(inv, "not before a risky leg")
    if view.milestones.reached(MS_OBJECTIVES_BANKED):
        return _ok(inv, "objectives banked")
    pearls = count_of(view, PEARL)
    potions = _fire_res_potions(view)
    if pearls is None or potions is None:
        return _unknown(inv, "inventory not verified")
    problems = []
    if pearls > 0:
        problems.append(f"carrying {pearls} pearls into the fortress leg")
    if potions > 1:
        problems.append(f"carrying {potions} fire-resistance potions (keep one)")
    if problems:
        return _violated(inv, "; ".join(problems), INVARIANT_ACTIONS[inv].skills[0])
    return _ok(inv)


# --- INV-D ---------------------------------------------------------------------------------------------------


_BASE_PHASES: dict[PhaseId, CoordKind] = {PhaseId.PORTAL: CoordKind.OW_PORTAL, PhaseId.STRONGHOLD: CoordKind.PORTAL_ROOM}


def anchor_args(ctx: SupervisorContext, phase: PhaseId, predicate: str) -> dict[str, object] | None:
    """The args of ``predicate`` in ``phase``'s exit gate (the base anchor and its radius, from phases.yaml)."""
    for c in ctx.phase_table.phase(phase).exit_gate.conditions:
        if c.name == predicate:
            return dict(c.args)
    return None


def check_respawn_and_spare_kit(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    """At each base (portal, stronghold), a confirmed respawn point and a spare-kit chest near the anchor."""
    inv = "INV-D"
    kind = _BASE_PHASES.get(ctx.phase)
    if kind is None:
        return _ok(inv, "not at a base phase")
    anchors = [e for e in view.coords.query(kind, include_proposed=True) if not entry_destroyed(e)]
    started = bool(anchors) or any(view.milestones.reached(m) for m in _BASE_STARTED.get(ctx.phase, ()))
    if not started:
        return _ok(inv, f"no {kind.value} yet")
    r_args = anchor_args(ctx, ctx.phase, "supervisor.respawn_set_near")
    c_args = anchor_args(ctx, ctx.phase, "supervisor.spare_kit_chest_near")
    if r_args is None or c_args is None:
        return _ok(inv, "phase exit gate names no base conditions")
    bed = bed_spawn(view)
    respawn = _base_item_near(anchors, [] if bed is None else [bed], float(r_args["max_blocks"]))
    chests = [e for e in view.coords.query(CoordKind.SPARE_KIT_CHEST) if not entry_destroyed(e)]
    chest = _base_item_near(anchors, chests, float(c_args["max_blocks"]))
    if respawn is True and chest is True:
        return _ok(inv)
    skills = INVARIANT_ACTIONS[inv].skills
    if respawn is False:
        detail, skill = f"no confirmed respawn point near the {kind.value}", skills[0]
    elif chest is False:
        detail, skill = f"no spare-kit chest near the {kind.value}", skills[1]
    else:
        return _unknown(inv, f"{kind.value} position not recorded: cannot measure the respawn point and chest against it")
    base_dim = anchors[0].dimension if anchors else Dimension.OVERWORLD
    here = dimension_of(view, ctx.floor())
    if here is not None and here is not base_dim:
        return _violated(inv, f"{detail}; the player is in {here.value}: return to the base before going on", None)
    return _violated(inv, detail, skill)


def _base_item_near(anchors: list[CoordEntry], items: list[CoordEntry], max_blocks: float) -> bool | None:
    """``True`` when an item lies within ``max_blocks`` of an anchor, ``False`` when there is no
    item at all (or none near a known anchor), ``None`` when items exist but no anchor position does."""
    if not items:
        return False
    if not anchors:
        return None
    for anc in anchors:
        for e in items:
            if e.dimension is anc.dimension and e.pos.distance(anc.pos) <= max_blocks:
                return True
    return False


# --- INV-E ---------------------------------------------------------------------------------------------------


def check_eat_policy(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    """Eat at hunger below the regeneration threshold while health is not full."""
    inv = "INV-E"
    hud = confident_value(view.hud, ctx.floor())
    if hud is None or hud.hunger is None or hud.health is None:
        return _unknown(inv, "hunger or health not read")
    try:
        need = should_eat(hud.hunger, hud.health, ctx.facts)
    except (FactNotFound, TypeError) as exc:
        return _unknown(inv, f"eat-policy facts unavailable: {exc}")
    if not need:
        return _ok(inv)
    foods = ctx.exit_gates.foods
    counts = view.inventory.counts() if view.inventory.known else None
    if foods is not None and counts is not None:
        held = {item: n for (item, _v), n in counts.items()}
        if foods.choose_to_eat(held, hud.hunger) is None:
            return _violated(inv, f"hunger {hud.hunger}, health {hud.health}: no safe food held", None)
    return _violated(inv, f"hunger {hud.hunger}, health {hud.health}", INVARIANT_ACTIONS[inv].skills[0])


# --- INV-F ---------------------------------------------------------------------------------------------------


def check_shelter_geometry(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    """A seal-in shelter is two blocks thick or has a 3x3 interior (MC-2310)."""
    inv = "INV-F"
    r = view.extra(EXTRA_ENCLOSURE)
    if r is None:
        return _ok(inv, "not in a shelter")
    raw = confident_value(r, ctx.floor())
    if raw is None:
        return _unknown(inv, "enclosure reading not confident")
    enc, width = enclosure_geometry(raw)
    if enc is None:
        return _unknown(inv, "malformed enclosure payload")
    if not (enc.walled_in and enc.roofed):
        return _ok(inv, "not sealed in")
    pol = ctx.policy
    thick = enc.wall_thickness_blocks
    if thick is not None and thick >= pol.shelter_min_wall_thickness_blocks:
        return _ok(inv, f"walls {thick} thick")
    if width is not None and width >= pol.shelter_min_interior_width_blocks:
        return _ok(inv, f"interior {width:g} wide")
    if thick is None and width is None:
        return _unknown(inv, "shelter geometry not measured")
    return _violated(inv, f"shelter walls {thick} thick, interior {width} wide", INVARIANT_ACTIONS[inv].skills[0])


# --- INV-G ---------------------------------------------------------------------------------------------------


def check_goal_restated(view: WorldView, ctx: SupervisorContext) -> InvariantResult:
    inv = "INV-G"
    if ctx.goal_restated is None:
        return _ok(inv, "no strategist request checked yet")
    if ctx.goal_restated:
        return _ok(inv)
    return _violated(inv, ctx.goal_detail or "the last strategist request did not restate the goal", None)


InvariantCheck = Callable[[WorldView, SupervisorContext], InvariantResult]

INVARIANT_CHECKS: dict[str, InvariantCheck] = {
    "supervisor.inv_irreplaceables_protected": check_irreplaceables_protected,
    "supervisor.inv_eyes_into_frames": check_eyes_into_frames,
    "supervisor.inv_banked_before_risky_leg": check_banked_before_risky_leg,
    "supervisor.inv_respawn_and_spare_kit": check_respawn_and_spare_kit,
    "supervisor.inv_eat_policy": check_eat_policy,
    "supervisor.inv_shelter_geometry": check_shelter_geometry,
    "supervisor.inv_goal_restated": check_goal_restated,
}
"""``invariants.yaml`` check name -> implementation (also registered as predicates)."""


@dataclass(frozen=True)
class InvariantVerdict:
    spec: InvariantSpec
    result: InvariantResult
    action: InvariantAction
    newly_violated: bool
    health_dropping: bool = False

    @property
    def violated(self) -> bool:
        return self.result.holds is False


class InvariantMonitor:
    """Evaluates every invariant (1 Hz) and publishes ``InvariantViolated`` on edges and every repeat interval."""

    def __init__(
        self,
        ctx: SupervisorContext,
        bus: EventBus,
        *,
        specs: Iterable[InvariantSpec] | None = None,
        config: InvariantConfig | None = None,
    ) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config or InvariantConfig()
        self.specs: tuple[InvariantSpec, ...] = tuple(specs if specs is not None else load_invariants())
        missing = [s.check for s in self.specs if s.check not in INVARIANT_CHECKS]
        if missing:
            raise ValueError(f"no implementation for invariant checks {missing}")
        self._violated_since: dict[str, int] = {}
        self._last_published: dict[str, int] = {}
        self._health: deque[float] = deque(maxlen=self.config.health_drop_samples)

    def _health_dropping(self, view: WorldView) -> bool:
        hud = confident_value(view.hud, self.ctx.floor())
        h = None if hud is None else hud.health
        if h is None:
            return False
        self._health.append(h)
        risk = self.ctx.risk_policy()
        if h < risk.retreat_health_hp:
            return True
        samples = list(self._health)
        return len(samples) == self._health.maxlen and all(b < a for a, b in zip(samples, samples[1:]))

    def _sample_irreplaceables(self, view: WorldView, now_tick: int) -> None:
        if not view.inventory.known:
            return
        hist = self.ctx.irreplaceable_history
        if hist and hist[-1][0] > now_tick:
            hist.clear()  # the clock went backwards (a new attempt): the history no longer applies
        if hist and hist[-1][0] == now_tick:
            hist.pop()
        hist.append((now_tick, irreplaceables_in(view.inventory.counts())))

    def evaluate(self, view: WorldView, now_tick: int) -> list[InvariantVerdict]:
        self._sample_irreplaceables(view, now_tick)
        dropping = self._health_dropping(view)
        out: list[InvariantVerdict] = []
        repeat_ticks = int(self.config.repeat_violation_s * TICKS_PER_SECOND)
        for spec in self.specs:
            try:
                res = INVARIANT_CHECKS[spec.check](view, self.ctx)
            except Exception as exc:  # noqa: BLE001 - a broken check is undeterminable, never "holds"
                res = _unknown(spec.id, f"check raised {exc!r}")
            action = INVARIANT_ACTIONS.get(spec.id, InvariantAction())
            new = False
            if res.holds is False:
                new = spec.id not in self._violated_since
                if new:
                    self._violated_since[spec.id] = now_tick
                last = self._last_published.get(spec.id)
                if new or last is None or now_tick - last >= repeat_ticks:
                    self._last_published[spec.id] = now_tick
                    self.bus.publish(
                        InvariantViolated(
                            invariant_id=spec.id,
                            detail=res.detail,
                            severity="error" if res.required_action or action.replan else "warning",
                        )
                    )
            elif res.holds is True:
                self._violated_since.pop(spec.id, None)
                self._last_published.pop(spec.id, None)
            out.append(InvariantVerdict(spec=spec, result=res, action=action, newly_violated=new, health_dropping=dropping and spec.id == "INV-E"))
        return out

    def violated_ids(self) -> set[str]:
        return set(self._violated_since)

