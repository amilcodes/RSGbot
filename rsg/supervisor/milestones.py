"""Milestone crediting: the supervisor is the single writer of the MilestoneLedger.

Two paths, both requiring evidence the run mode accepts (the ledger re-checks):

1. **Skill outcomes.** A call's outcome credits the milestones its ``SkillSpec.milestones``
   lists, only when ``outcome.credited_in(mode)`` holds, whatever the current phase (the
   skill proved them: a model may cast the portal before the kit phase's exit gate, which
   wants a shield, a boat and a bed), and, where a state check exists, only when the
   state check also holds now. UNVERIFIED counts as failure. A SUCCEEDED outcome whose
   evidence the mode does not accept (SimBody or StateBody evidence in a ruleset run)
   credits nothing and publishes ``supervisor.milestone_refused``.
2. **State checks.** :data:`STATE_CHECKS` derive a milestone of the current phase (or an
   earlier one; :data:`ANY_PHASE_STATE_CHECKS` in any phase) from verified state with the
   evidence that proves it: committed inventory entries (their read provenance and stamp),
   confident readings (F3 dimension line, eye track, credits screen) and accepted
   coordinate entries. Derived provenances (LEDGER, CALCULATED, DEAD_RECKONED, ASSUMED)
   are never evidence, so such a check waits for a skill outcome instead.

Count milestones carry their threshold in the id (``pearls.pearls_14``, ``fortress.rods_7``,
``ow.iron_8``, ``ow.cobblestone_64``): the id defines the milestone, it is not a game
number. ``end.arrived`` is recorded again on every new End entry (the gates rely on it).
"""

import re
from typing import Callable, Iterable

from rsg.core.errors import EvidenceRequired, LedgerWriteForbidden
from rsg.core.events import EventBus, MilestoneReached
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.items import ItemId, is_bed
from rsg.core.knowledge import PhaseId
from rsg.core.ledger import CoordKind, MilestoneLedger, WriterKey
from rsg.core.observation import EyeBehaviour, ScreenType
from rsg.core.outcome import Outcome
from rsg.core.ruleset import RunMode
from rsg.core.skill import SkillSpec
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import WorldView
from rsg.gates.policy import confident_value
from rsg.gates.signals import EXTRA_ARMOR_WORN, FIRE_RESISTANCE_ITEMS, ArmorWorn

from .context import SupervisorContext
from .events import MilestoneRefused
from .invariants import anchor_args
from .predicates import inside_pillar_ring, respawn_set_near, ring_radius, spare_kit_chest_near
from .readings import (
    BUCKET_ITEMS,
    accepted,
    chest_contents,
    entry_destroyed,
    entry_evidence,
    extra_payload,
    held_items,
    inventory_evidence,
    position_reading,
    reading_evidence,
)

__all__ = ["ANY_PHASE_STATE_CHECKS", "STATE_CHECKS", "MilestoneCrediter", "StateCheck", "phase_of_milestone"]

CheckResult = tuple[bool | None, list[Evidence]]
StateCheck = Callable[[WorldView, SupervisorContext], CheckResult]

_COUNT_RE = re.compile(r"_(\d+)$")


def _no() -> CheckResult:
    return False, []


def _items(pred: Callable[[ItemId, str | None], bool], need: int, label: str) -> StateCheck:
    def check(view: WorldView, ctx: SupervisorContext) -> CheckResult:
        if not view.inventory.known:
            return None, []
        held = held_items(view, pred)
        if sum(i.count for i in held) >= need:
            return True, inventory_evidence(held, label)
        return _no()

    return check


def _any_of(*items: ItemId) -> Callable[[ItemId, str | None], bool]:
    s = set(items)
    return lambda i, v: i in s


def _counted(item: ItemId | Callable[[ItemId, str | None], bool], milestone_id: str) -> StateCheck:
    m = _COUNT_RE.search(milestone_id)
    if m is None:
        raise ValueError(f"{milestone_id} has no count suffix")
    pred = item if callable(item) else _any_of(item)
    return _items(pred, int(m.group(1)), milestone_id)


def _dimension_is(dim: Dimension, label: str) -> StateCheck:
    def check(view: WorldView, ctx: SupervisorContext) -> CheckResult:
        f3r = view.f3
        f3 = confident_value(f3r, ctx.floor())
        if f3 is None or f3.dimension is None:
            return None, []
        if f3.dimension is not dim:
            return _no()
        return True, [reading_evidence(f3r, EvidenceKind.READING, f"{label}: F3 dimension {dim.value}")]

    return check


def _entry_exists(kind: CoordKind, dim: Dimension | None, label: str, *, min_count: int = 1) -> StateCheck:
    def check(view: WorldView, ctx: SupervisorContext) -> CheckResult:
        es = accepted(view, kind, dim)
        if len(es) < min_count:
            return _no()
        # every entry is offered; only those whose provenance the mode accepts become evidence
        return True, [entry_evidence(e, f"{label}: {e.kind.value} {e.entry_id}") for e in es]

    return check


def _base(predicate: Callable, name: str, phase: PhaseId, kind: CoordKind, label: str) -> StateCheck:
    def check(view: WorldView, ctx: SupervisorContext) -> CheckResult:
        args = anchor_args(ctx, phase, name)
        if args is None:
            return None, []
        ok = predicate(view, args, ctx)
        if ok is not True:
            return ok, []
        es = accepted(view, kind)
        if kind is CoordKind.BED_SPAWN:
            es = [e for e in es if e.attrs.get("confirmed_by_message") is True]
        return True, [entry_evidence(e, label) for e in es[-1:]]

    return check


def _gold_boots(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    r = view.extra(EXTRA_ARMOR_WORN)
    worn = extra_payload(view, EXTRA_ARMOR_WORN, ArmorWorn, floor=ctx.floor())
    if worn is None or r is None:
        return None, []
    if "minecraft:golden_boots" not in worn.items:
        return _no()
    return True, [reading_evidence(r, EvidenceKind.SCREEN, "armour slots: golden boots worn")]


def _kit_complete(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    spec = ctx.phase_table.phase(PhaseId.OVERWORLD_KIT)
    chk = ctx.exit_gates.check(spec, view.inventory, following_eyes=ctx.following_eyes)
    if chk is None or chk.items_satisfied is None:
        return None, []
    if not chk.items_satisfied:
        return _no()
    return True, inventory_evidence(view.inventory.items, "overworld kit complete")


def _food_hour(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    fmin = ctx.phase_table.phase(PhaseId.OVERWORLD_KIT).exit_gate.food_points_min
    fp = ctx.exit_gates.food_points(view.inventory)
    foods = ctx.exit_gates.foods
    if fmin is None or fp is None or foods is None:
        return None, []
    if fp < fmin:
        return _no()
    return True, inventory_evidence([i for i in view.inventory.items if i.item in foods], "food budget")


def _eye_sank(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    r = view.eye
    eye = confident_value(r, ctx.floor())
    if eye is not None and eye.behaviour is EyeBehaviour.SINKING:
        return True, [reading_evidence(r, EvidenceKind.DETECTION, f"eye throw {eye.throw_id} sinking")]
    for e in view.coords.query(CoordKind.EYE_THROW):
        if str(e.attrs.get("behaviour", "")).lower() == EyeBehaviour.SINKING.value:
            return True, [entry_evidence(e, "eye throw sinking")]
    return _no()


def _credits(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    r = view.screen
    scr = confident_value(r, ctx.floor())
    if scr is None:
        return None, []
    if scr.screen is not ScreenType.CREDITS:
        return _no()
    return True, [reading_evidence(r, EvidenceKind.SCREEN, "credits screen")]


def _inside_ring(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    """Inside the pillar ring, with the position reading that measured it as evidence.

    The predicate may use a fused (possibly dead-reckoned) position; the milestone needs a
    measured one, so the evidence comes from the first confident non-derived position
    reading and the ring test is repeated on exactly that value. Without one, the check
    waits (``None``) for a skill outcome instead of citing a reading that did not measure it.
    """
    try:
        ok = inside_pillar_ring(view, {}, ctx)
    except (KeyError, ValueError, TypeError):
        return None, []
    if ok is not True:
        return ok, []
    measured = position_reading(view, ctx.floor(), evidence_only=True)
    if measured is None:
        return None, []
    pos, reading = measured
    try:
        inside = pos.horizontal_distance(Vec3(0.0, pos.y, 0.0)) <= ring_radius(ctx)
    except (KeyError, ValueError, TypeError):
        return None, []
    if not inside:
        return _no()
    where = f"({pos.x:.1f}, {pos.y:.1f}, {pos.z:.1f})"
    return True, [reading_evidence(reading, EvidenceKind.READING, f"position {where} inside the pillar ring ({reading.source})")]


def _bastion_type_known(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    for e in accepted(view, CoordKind.BASTION, Dimension.NETHER):
        t = e.attrs.get("bastion_type")
        if isinstance(t, str) and t != "unknown":
            return True, [entry_evidence(e, f"bastion type {t}")]
    return _no()


def _objectives_banked(view: WorldView, ctx: SupervisorContext) -> CheckResult:
    for e in accepted(view, CoordKind.BANK_CHEST, Dimension.NETHER):
        contents = chest_contents(e)
        if contents and e.attrs.get("sealed") is True and not entry_destroyed(e) and contents.get(("minecraft:ender_pearl", None), 0) > 0:
            return True, [entry_evidence(e, "pearls in a sealed bank chest at the Nether portal")]
    return _no()


def _throws(n: int) -> StateCheck:
    return _entry_exists(CoordKind.EYE_THROW, None, f"{n} eye throw(s) recorded", min_count=n)


STATE_CHECKS: dict[str, StateCheck] = {
    "ow.logs": _items(lambda i, v: i.endswith("_log"), 1, "logs"),
    "ow.stone_pickaxe": _items(_any_of("minecraft:stone_pickaxe", "minecraft:iron_pickaxe"), 1, "pickaxe"),
    "ow.iron_8": _counted(_any_of("minecraft:iron_ingot", "minecraft:iron_ore"), "ow.iron_8"),
    "ow.bucket": _items(_any_of(*BUCKET_ITEMS), 1, "bucket"),
    "ow.flint_and_steel": _items(_any_of("minecraft:flint_and_steel"), 1, "flint and steel"),
    "ow.iron_pickaxe": _items(_any_of("minecraft:iron_pickaxe"), 1, "iron pickaxe"),
    "ow.shield": _items(_any_of("minecraft:shield"), 1, "shield"),
    "ow.boat": _items(lambda i, v: i.endswith("_boat"), 1, "boat"),
    "ow.bed": _items(lambda i, v: is_bed(i), 1, "bed"),
    "ow.cobblestone_64": _counted("minecraft:cobblestone", "ow.cobblestone_64"),
    "ow.food_hour": _food_hour,
    "ow.kit_complete": _kit_complete,
    "portal.respawn_set": _base(respawn_set_near, "supervisor.respawn_set_near", PhaseId.PORTAL, CoordKind.BED_SPAWN, "respawn point set beside the portal"),
    "portal.spare_kit_chest": _base(spare_kit_chest_near, "supervisor.spare_kit_chest_near", PhaseId.PORTAL, CoordKind.SPARE_KIT_CHEST, "spare-kit chest beside the portal"),
    "portal.entered_nether": _dimension_is(Dimension.NETHER, "entered the Nether"),
    "nether.gold_boots_on": _gold_boots,
    "nether.bastion_bearing": _entry_exists(CoordKind.BASTION, Dimension.NETHER, "bastion recorded"),
    "nether.fortress_bearing": _entry_exists(CoordKind.FORTRESS, Dimension.NETHER, "fortress recorded"),
    "nether.warped_forest_recorded": _entry_exists(CoordKind.WARPED_FOREST, Dimension.NETHER, "warped forest recorded"),
    "pearls.bastion_type_known": _bastion_type_known,
    "pearls.pearls_12": _counted("minecraft:ender_pearl", "pearls.pearls_12"),
    "pearls.pearls_14": _counted("minecraft:ender_pearl", "pearls.pearls_14"),
    "pearls.pearls_16": _counted("minecraft:ender_pearl", "pearls.pearls_16"),
    "pearls.fire_resistance": _items(lambda i, v: (i, v) in set(FIRE_RESISTANCE_ITEMS), 1, "fire resistance potion"),
    "fortress.objectives_banked": _objectives_banked,
    "fortress.rods_7": _counted("minecraft:blaze_rod", "fortress.rods_7"),
    "fortress.rods_8": _counted("minecraft:blaze_rod", "fortress.rods_8"),
    "exit.overworld_return": _dimension_is(Dimension.OVERWORLD, "back in the Overworld"),
    "exit.throw_1": _throws(1),
    "exit.throw_2": _throws(2),
    "exit.eye_sank": _eye_sank,
    "stronghold.entered": _entry_exists(CoordKind.STRONGHOLD_ENTRANCE, Dimension.OVERWORLD, "stronghold entered"),
    "stronghold.portal_room": _entry_exists(CoordKind.PORTAL_ROOM, None, "portal room reached"),
    "stronghold.respawn_set": _base(respawn_set_near, "supervisor.respawn_set_near", PhaseId.STRONGHOLD, CoordKind.BED_SPAWN, "respawn point set in the portal room"),
    "stronghold.chest_placed": _base(spare_kit_chest_near, "supervisor.spare_kit_chest_near", PhaseId.STRONGHOLD, CoordKind.SPARE_KIT_CHEST, "spare-kit chest in the portal room"),
    "end.arrived": _dimension_is(Dimension.END, "entered the End"),
    "end.inside_ring": _inside_ring,
    "dragon.exit_portal_entered": _credits,
}
"""Milestone id -> state check. Milestones absent here are credited only by skill outcomes."""

ANY_PHASE_STATE_CHECKS: frozenset[str] = frozenset({"portal.entered_nether"})
"""State checks that credit in any phase: the F3 dimension line proves the entry whatever the phase clock says (a
model-led run reaches the Nether while the kit phase still waits for a shield, a boat and a bed; the entering call
itself ends cancelled by the dimension change, so no outcome credits it)."""


def phase_of_milestone(ctx: SupervisorContext, milestone_id: str) -> PhaseId | None:
    for p in ctx.phase_table.phases:
        if milestone_id in p.milestones:
            return p.id
    return None


class MilestoneCrediter:
    """Records milestones into the supervisor's MilestoneLedger (the only writer)."""

    def __init__(
        self,
        ctx: SupervisorContext,
        ledger: MilestoneLedger,
        key: WriterKey,
        bus: EventBus,
        mode: RunMode,
        *,
        checks: dict[str, StateCheck] | None = None,
    ) -> None:
        self.ctx = ctx
        self.ledger = ledger
        self._key = key
        self.bus = bus
        self.mode = mode
        self.checks = dict(STATE_CHECKS if checks is None else checks)
        self._refused: set[tuple[str, str]] = set()
        self._last_dim: Dimension | None = None

    # -- helpers ----------------------------------------------------------------------------------------------
    def _phase_index(self, phase: PhaseId) -> int:
        return [p.id for p in self.ctx.phase_table.phases].index(phase)

    def eligible(self, milestone_id: str) -> bool:
        """A milestone of the current phase or an earlier one."""
        ph = phase_of_milestone(self.ctx, milestone_id)
        return ph is not None and self._phase_index(ph) <= self._phase_index(self.ctx.phase)

    def _refuse(self, milestone_id: str, reason: str, skill: str | None = None) -> None:
        key = (milestone_id, reason)
        if key in self._refused:
            return
        self._refused.add(key)
        ph = phase_of_milestone(self.ctx, milestone_id)
        self.bus.publish(MilestoneRefused(milestone_id=milestone_id, phase=ph.value if ph else "", reason=reason, skill=skill))

    def _record(self, milestone_id: str, evidence: Iterable[Evidence], stamp_view: WorldView, *, skill: str | None = None) -> bool:
        ev = [e for e in evidence if e.accepted_in(self.mode)]
        if not ev:
            self._refuse(milestone_id, f"no evidence accepted in mode {self.mode.value}", skill)
            return False
        ph = phase_of_milestone(self.ctx, milestone_id)
        try:
            self.ledger.record(milestone_id, (ph or self.ctx.phase).value, ev, key=self._key, stamp=stamp_view.stamp)
        except (EvidenceRequired, LedgerWriteForbidden) as exc:
            self._refuse(milestone_id, str(exc), skill)
            return False
        self.bus.publish(MilestoneReached(stamp=stamp_view.stamp, milestone_id=milestone_id, phase=(ph or self.ctx.phase).value, evidence_count=len(ev)))
        return True

    # -- state path ----------------------------------------------------------------------------------------------
    def check_state(self, view: WorldView) -> list[str]:
        """Credit every eligible, not-yet-reached milestone whose state check holds now."""
        credited: list[str] = []
        for mid, check in self.checks.items():
            if self.ledger.reached(mid) or not (self.eligible(mid) or mid in ANY_PHASE_STATE_CHECKS):
                continue
            try:
                ok, ev = check(view, self.ctx)
            except Exception:  # noqa: BLE001 - a broken check never credits
                continue
            if ok is True and self._record(mid, ev, view):
                credited.append(mid)
        credited += self._end_reentry(view)
        return credited

    def _end_reentry(self, view: WorldView) -> list[str]:
        """Record ``end.arrived`` again on every new End entry after the first."""
        f3 = confident_value(view.f3, self.ctx.floor())
        dim = None if f3 is None else f3.dimension
        prev = self._last_dim
        if dim is not None:
            self._last_dim = dim
        if dim is not Dimension.END or prev is None or prev is Dimension.END or not self.ledger.reached("end.arrived"):
            return []
        ok, ev = STATE_CHECKS["end.arrived"](view, self.ctx)
        if ok is True and self._record("end.arrived", ev, view):
            return ["end.arrived"]
        return []

    # -- outcome path --------------------------------------------------------------------------------------------
    def credit_outcome(self, spec: SkillSpec | None, outcome: Outcome, view: WorldView) -> list[str]:
        """Credit the skill's milestones when the outcome is credited in this mode, in any phase: the phase order
        gates only the state checks (live FULL_to_nether 2026-10-09: the kit phase never ends without a shield, a
        boat and a bed, so a cast and lit portal credited nothing and every portal step verified FAILED)."""
        if spec is None or not spec.milestones:
            return []
        if not outcome.status.is_success:
            return []
        candidates = [m for m in spec.milestones if not self.ledger.reached(m) and phase_of_milestone(self.ctx, m) is not None]
        if not candidates:
            return []
        if not outcome.credited_in(self.mode):
            for m in candidates:
                self._refuse(m, f"outcome evidence not accepted in mode {self.mode.value}", spec.name)
            return []
        credited: list[str] = []
        for m in candidates:
            check = self.checks.get(m)
            if check is not None:
                try:
                    ok, _ev = check(view, self.ctx)
                except Exception:  # noqa: BLE001
                    ok = None
                if ok is False:
                    self._refuse(m, "state check contradicts the outcome", spec.name)
                    continue
            if self._record(m, outcome.evidence, view, skill=spec.name):
                credited.append(m)
        return credited
