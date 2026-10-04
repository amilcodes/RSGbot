"""Gate registry: one bound :class:`~rsg.core.gates.Gate` per catalog entry.

``GateRegistry(facts, predicates)`` loads ``load_gate_catalog()`` (rsg/core/data/gates.yaml),
binds an implementation to every entry, evaluates them over a candidate set and
publishes ``GateBlocked`` for every active gate that removed something.

Evaluation of one gate (fail closed at every step):

1. Look up the catalog's ``fact_ids`` through ``FactBase.value`` (validated overlay >
   conservative value for untested/conflicting facts > value). Every status is reported
   in ``GateDecision.fact_statuses`` and ``used_conservative_fact`` is set when any
   lookup used a conservative value. A fact missing from the base is reported as
   ``missing``.
2. ``applies_in``: the gate is skipped only when the dimension is CONFIDENTLY outside its
   list; an unknown dimension means the gate applies.
3. The predicate (``PredicateSpec`` with ``on_unknown=TRUE``) gets args built from facts,
   the risk policy in force and the :class:`GatePolicy`. A missing fact, an unregistered
   predicate or a predicate error makes the gate ACTIVE.
4. Exceptions apply only when the exception predicate is TRUE on verified evidence
   (``on_unknown=FALSE``); without an exception predicate, listed exceptions never apply.
5. A gate implementation that raises removes every option it targets.

Directives can never loosen a gate: ``evaluate`` accepts the directive (``Gate``
protocol) but no gate reads it. The risk policy in force (which the supervisor updates
from validated directives) can only move thresholds inside core bounds.
"""

import fnmatch
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from rsg.core.catalogs import load_gate_catalog
from rsg.core.directive import Directive, RiskPolicy
from rsg.core.errors import FactNotFound
from rsg.core.events import EventBus, GateBlocked
from rsg.core.gates import Gate, GateDecision, GateSpec
from rsg.core.knowledge import FactBase
from rsg.core.predicates import OnUnknown, PredicateRegistry, PredicateSpec, default_registry
from rsg.core.skill import SkillSpec
from rsg.core.units import Dimension
from rsg.core.worldview import WorldView

from .policy import GatePolicy, confident_value
from .predicates import ArgContext, build_args, register_gate_predicates

RiskPolicySource = RiskPolicy | Callable[[], RiskPolicy] | None

ANY_DIMENSION = "any"


@dataclass(frozen=True)
class _Runtime:
    facts: FactBase
    predicates: PredicateRegistry
    risk_source: RiskPolicySource
    policy: GatePolicy

    def risk(self) -> RiskPolicy:
        src = self.risk_source
        if src is None:
            return RiskPolicy()
        if isinstance(src, RiskPolicy):
            return src
        return src()


@dataclass(frozen=True)
class PredicateOutcome:
    """Result of evaluating one catalog predicate with its built args."""

    name: str
    effective: bool
    raw: bool | None
    note: str


class CatalogGate:
    """Generic implementation of one gates.yaml entry (implements ``rsg.core.gates.Gate``)."""

    def __init__(self, spec: GateSpec, runtime: _Runtime) -> None:
        self.spec = spec
        self._rt = runtime

    # -- protocol ------------------------------------------------------------------------------------------
    def evaluate(self, view: WorldView, directive: Directive | None, candidates: Sequence[SkillSpec]) -> GateDecision:
        risk = self._rt.risk()
        ctx = ArgContext(self._rt.facts, risk, self._rt.policy)
        for fid in self.spec.fact_ids:
            try:
                ctx.lookup(fid)
            except FactNotFound:
                pass
        applies, why = self._applies(view, risk.min_perception_confidence)
        if not applies:
            return self._decision(ctx, active=False, removed=(), reason=why)
        active, removed, reason = self._evaluate_active(view, ctx, candidates)
        return self._decision(ctx, active=active, removed=removed, reason=reason)

    # -- steps ----------------------------------------------------------------------------------------------
    def _applies(self, view: WorldView, floor: float) -> tuple[bool, str]:
        dims = self.spec.applies_in
        if ANY_DIMENSION in dims:
            return True, ""
        d: Dimension | None = confident_value(view.dimension, floor)
        if d is None:
            return True, "dimension unknown: applies"
        if d.value in dims:
            return True, ""
        return False, f"not applicable in {d.value}"

    def _evaluate_active(
        self, view: WorldView, ctx: ArgContext, candidates: Sequence[SkillSpec]
    ) -> tuple[bool, tuple[str, ...], str]:
        out = self.predicate(self.spec.predicate, view, ctx, OnUnknown.TRUE)
        if not out.effective:
            return False, (), out.note
        targeted = [c for c in candidates if self.spec.targets(c)]
        kept, exc_note = self._exceptions(view, ctx, targeted)
        removed = tuple(c.name for c in targeted if c.name not in kept)
        return True, removed, "; ".join(n for n in (out.note, exc_note) if n)

    def _exceptions(self, view: WorldView, ctx: ArgContext, targeted: Sequence[SkillSpec]) -> tuple[set[str], str]:
        listed = set(self.spec.exceptions)
        hit = {c.name for c in targeted if c.name in listed}
        if not hit:
            return set(), ""
        if not self.spec.exception_predicate:
            return set(), "exceptions listed without an exception predicate: not applied"
        out = self.predicate(self.spec.exception_predicate, view, ctx, OnUnknown.FALSE)
        if out.effective:
            return hit, f"exception {out.name} verified: kept {sorted(hit)}"
        return set(), f"exception {out.name} not verified ({out.note})"

    def predicate(self, name: str, view: WorldView, ctx: ArgContext, on_unknown: OnUnknown) -> PredicateOutcome:
        """Evaluate ``name`` with args from ``ctx``; any failure resolves to ``on_unknown``."""
        fallback = on_unknown is OnUnknown.TRUE
        try:
            args = build_args(name, ctx)
        except (FactNotFound, KeyError, TypeError, ValueError) as exc:
            return PredicateOutcome(name, fallback, None, f"{name}: args unavailable ({exc}); fail closed")
        try:
            res = self._rt.predicates.evaluate(PredicateSpec(name=name, args=args, on_unknown=on_unknown), view)
        except KeyError:
            return PredicateOutcome(name, fallback, None, f"{name}: predicate not registered; fail closed")
        if res.value is None:
            return PredicateOutcome(name, res.effective, None, f"{name}: unknown -> {res.effective}")
        return PredicateOutcome(name, res.effective, res.value, f"{name}={res.value}")

    def _decision(self, ctx: ArgContext, *, active: bool, removed: tuple[str, ...], reason: str) -> GateDecision:
        statuses = {fid: lk.status.value for fid, lk in ctx.lookups.items()}
        statuses.update({fid: "missing" for fid in ctx.missing})
        return GateDecision(
            gate_id=self.spec.id,
            active=active,
            removed=removed,
            reason=reason,
            used_conservative_fact=any(lk.used_conservative for lk in ctx.lookups.values()),
            fact_statuses=statuses,
        )


class PiglinDisturbanceGate(CatalogGate):
    """gate.piglin.no_container_or_gold_near, refined per tag (stricter than one predicate).

    The catalog rule says chest OPENING angers only piglins that see it, while BREAKING a
    chest, a gold block or nether gold ore angers every piglin within the radius with or
    without line of sight. So being walled in restores ``open_chest`` only; the break tags
    stay removed while any piglin is (or may be) within the radius.
    """

    OPEN_TAGS = frozenset({"open_chest"})
    BREAK_PREDICATE = "gates.piglin_within_16"

    def _evaluate_active(
        self, view: WorldView, ctx: ArgContext, candidates: Sequence[SkillSpec]
    ) -> tuple[bool, tuple[str, ...], str]:
        open_out = self.predicate(self.spec.predicate, view, ctx, OnUnknown.TRUE)
        break_out = self.predicate(self.BREAK_PREDICATE, view, ctx, OnUnknown.TRUE)
        break_tags = frozenset(self.spec.removes_tags) - self.OPEN_TAGS
        any_active = open_out.effective or break_out.effective
        removed: list[str] = []
        for c in candidates:
            tags = set(c.gate_tags)
            by_glob = any(fnmatch.fnmatchcase(c.name, p) for p in self.spec.removes_skills)
            if (open_out.effective and tags & self.OPEN_TAGS) or (break_out.effective and tags & break_tags) or (by_glob and any_active):
                removed.append(c.name)
        return any_active, tuple(removed), f"open: {open_out.note}; break: {break_out.note}"


GATE_IMPLEMENTATIONS: dict[str, type[CatalogGate]] = {
    "gate.bed.outside_overworld": CatalogGate,
    "gate.crystal.no_melee": CatalogGate,
    "gate.dragon.perched_only": CatalogGate,
    "gate.dragon.first_perch_in_open": CatalogGate,
    "gate.dragon.never_jump_near": CatalogGate,
    "gate.dragon.never_on_pillar_while_flying": CatalogGate,
    "gate.end.never_pearl_over_void": CatalogGate,
    "gate.end.inside_pillar_ring": CatalogGate,
    "gate.end.camera_down_while_moving": CatalogGate,
    "gate.enderman.never_look_at_head": CatalogGate,
    "gate.pumpkin.never_wear": CatalogGate,
    "gate.weapon.no_sword": CatalogGate,
    "gate.zpiglin.no_fireball_deflect": CatalogGate,
    "gate.piglin.gold_before_view": CatalogGate,
    "gate.piglin.no_container_or_gold_near": PiglinDisturbanceGate,
    "gate.piglin.never_hit": CatalogGate,
    "gate.bastion.stables_skip": CatalogGate,
    "gate.bastion.no_treasure_room": CatalogGate,
    "gate.wither_skeleton.no_trades": CatalogGate,
    "gate.blaze.doorway_only": CatalogGate,
    "gate.golem.pillar_first": CatalogGate,
    "gate.dig.never_straight_down": CatalogGate,
    "gate.dig.never_underfoot_or_overhead": CatalogGate,
    "gate.edge.sneak_near_edge": CatalogGate,
    "gate.lava.no_fight_with_lava_behind": CatalogGate,
    "gate.lava.fire_res_first": CatalogGate,
    "gate.nether.walled_crossings": CatalogGate,
    "gate.boat.untested_drop": CatalogGate,
    "gate.portal.scaffold_not_wood": CatalogGate,
    "gate.portal.water_before_lava": CatalogGate,
    "gate.shelter.geometry": CatalogGate,
    "gate.bank.sealed_near_respawn_only": CatalogGate,
}
"""Implementation bound to each catalog id. Unlisted (newer) ids get the generic CatalogGate."""


@dataclass(frozen=True)
class GateEvaluation:
    """Everything one pass of the gates over a candidate set produced."""

    decisions: tuple[GateDecision, ...]
    removed: tuple[tuple[str, str], ...]  # (skill, gate_id), one pair per removing gate
    allowed: tuple[SkillSpec, ...]

    def removed_names(self) -> set[str]:
        return {s for s, _ in self.removed}

    def blocked_by(self, skill: str) -> list[str]:
        return [g for s, g in self.removed if s == skill]

    def decision(self, gate_id: str) -> GateDecision:
        return next(d for d in self.decisions if d.gate_id == gate_id)


class GateRegistry:
    """Binds and evaluates the hard-safety gates.

    ``predicates`` is the run's shared :class:`PredicateRegistry`; the ``gates.*``
    predicates are registered into it (a fresh ``default_registry()`` is used when it is
    omitted). ``risk_policy`` is the policy in force, or a zero-argument callable that
    returns it (the supervisor's DirectiveGate owns it); the core defaults apply when it
    is omitted.
    """

    def __init__(
        self,
        facts: FactBase,
        predicates: PredicateRegistry | None = None,
        *,
        catalog: Sequence[GateSpec] | None = None,
        bus: EventBus | None = None,
        risk_policy: RiskPolicySource = None,
        policy: GatePolicy | None = None,
    ) -> None:
        self.facts = facts
        self.predicates = register_gate_predicates(predicates if predicates is not None else default_registry())
        self.bus = bus
        self.policy = policy or GatePolicy()
        self._rt = _Runtime(facts, self.predicates, risk_policy, self.policy)
        specs = list(catalog) if catalog is not None else load_gate_catalog()
        self._gates: list[Gate] = [GATE_IMPLEMENTATIONS.get(s.id, CatalogGate)(s, self._rt) for s in specs]
        ids = [g.spec.id for g in self._gates]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate gate ids")

    # -- introspection ---------------------------------------------------------------------------------
    @property
    def gates(self) -> tuple[Gate, ...]:
        return tuple(self._gates)

    def ids(self) -> list[str]:
        return [g.spec.id for g in self._gates]

    def gate(self, gate_id: str) -> Gate:
        return next(g for g in self._gates if g.spec.id == gate_id)

    def specs(self) -> list[GateSpec]:
        return [g.spec for g in self._gates]

    def risk_policy(self) -> RiskPolicy:
        return self._rt.risk()

    def unmapped_ids(self) -> list[str]:
        """Catalog ids running on the generic implementation without an explicit binding."""
        return [g.spec.id for g in self._gates if g.spec.id not in GATE_IMPLEMENTATIONS]

    def missing_predicates(self) -> list[str]:
        """Predicate names the catalog references that are not registered (those gates fail closed)."""
        names = set(self.predicates.names())
        refs = {g.spec.predicate for g in self._gates} | {g.spec.exception_predicate for g in self._gates if g.spec.exception_predicate}
        return sorted(r for r in refs if r not in names)

    def add(self, gate: Gate) -> None:
        """Add a gate (e.g. one promoted offline from a lesson). Gates can only be added, never removed."""
        if gate.spec.id in self.ids():
            raise ValueError(f"gate {gate.spec.id!r} already registered")
        self._gates.append(gate)

    def bind(self, spec: GateSpec) -> Gate:
        """Bind and add the generic implementation for a new catalog-style spec."""
        g = GATE_IMPLEMENTATIONS.get(spec.id, CatalogGate)(spec, self._rt)
        self.add(g)
        return g

    # -- evaluation ------------------------------------------------------------------------------------
    def evaluate(
        self,
        view: WorldView,
        directive: Directive | None,
        candidates: Sequence[SkillSpec],
        *,
        publish: bool = True,
        bus: EventBus | None = None,
    ) -> GateEvaluation:
        decisions = tuple(self._safe_evaluate(g, view, directive, candidates) for g in self._gates)
        removed = tuple((skill, d.gate_id) for d in decisions for skill in d.removed)
        gone = {s for s, _ in removed}
        allowed = tuple(c for c in candidates if c.name not in gone)
        target_bus = bus or self.bus
        if publish and target_bus is not None:
            for d in decisions:
                if d.active and d.removed:
                    target_bus.publish(
                        GateBlocked(
                            stamp=view.stamp,
                            gate_id=d.gate_id,
                            removed=list(d.removed),
                            used_conservative_fact=d.used_conservative_fact,
                        )
                    )
        return GateEvaluation(decisions=decisions, removed=removed, allowed=allowed)

    def allows(self, view: WorldView, spec: SkillSpec, directive: Directive | None = None) -> tuple[bool, tuple[str, ...]]:
        """Would ``spec`` survive the gates now? Returns (allowed, blocking gate ids). Publishes nothing."""
        ev = self.evaluate(view, directive, [spec], publish=False)
        blockers = tuple(ev.blocked_by(spec.name))
        return (not blockers), blockers

    @staticmethod
    def _safe_evaluate(gate: Gate, view: WorldView, directive: Directive | None, candidates: Sequence[SkillSpec]) -> GateDecision:
        try:
            return gate.evaluate(view, directive, candidates)
        except Exception as exc:  # noqa: BLE001 - a broken gate must remove, never allow
            targeted = tuple(c.name for c in candidates if gate.spec.targets(c))
            return GateDecision(gate_id=gate.spec.id, active=True, removed=targeted, reason=f"gate raised {exc!r}; fail closed")


def undeclared_gate_tags(specs: Iterable[SkillSpec], catalog: Sequence[GateSpec] | None = None) -> set[str]:
    """Catalog tags that no skill in ``specs`` declares (an integration check for the runner)."""
    declared = {t for s in specs for t in s.gate_tags}
    used = {t for g in (catalog if catalog is not None else load_gate_catalog()) for t in g.removes_tags}
    return used - declared


def missing_exception_skills(registered: Iterable[str], catalog: Sequence[GateSpec] | None = None) -> set[str]:
    """Gate exception skills (gates.yaml) that are not registered (an integration check for the runner)."""
    names = set(registered)
    needed = {e for g in (catalog if catalog is not None else load_gate_catalog()) for e in g.exceptions}
    return needed - names
