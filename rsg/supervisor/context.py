"""Shared supervisor state that the ``supervisor.*`` predicates read, and the exit-gate checker.

Predicates are ``fn(view, args)`` (rsg.core.predicates), but several supervisor conditions
depend on state the WorldView does not carry: the active sub-route, whether a structure
has been chosen, a pending End death, the risk policy in force, whether the strategist's
last request restated the goal. :class:`SupervisorContext` holds that state; the
predicates are registered as closures over one context (one per run). The supervisor
components are its only writers.

:class:`ExitGateChecker` wraps the knowledge module's goal graph and food table (M01) for
the item and food part of an exit gate. When the knowledge data is missing it reports
UNKNOWN (``None``) and publishes ``NotConfiguredEncountered`` once: an exit gate is never
passed on missing evidence.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from rsg.core.directive import RiskPolicy
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.knowledge import FactBase, PhaseId, PhaseSpec, PhaseTable
from rsg.core.ledger import InventorySnapshot
from rsg.core.ruleset import RunMode
from rsg.knowledge.foods import FoodTable
from rsg.knowledge.goal_graph import ExitGateCheck, GoalGraph, exit_gate_check

from .config import SupervisorPolicy

__all__ = ["ExitGateChecker", "RouteState", "SupervisorContext"]


@dataclass
class RouteState:
    """The active sub-route of one phase.

    ``budget_route`` names the route whose ROUTE_MINUTES clock this activation advances:
    the route itself when it has a budget deadline, or the budget carried over from the
    route it replaced (``pearls.next_source`` keeps spending ``pearls.barter``'s budget).
    Time is accumulated per budget key in :attr:`SupervisorContext.route_elapsed`, so a
    route re-activated later resumes its clock instead of restarting it.
    """

    route_id: str
    started_tick: int
    source: str
    params: dict[str, Any] = field(default_factory=dict)
    budget_route: str | None = None

    @property
    def clock_key(self) -> str:
        """The key this activation's IGT is banked under (the budget route, else the route itself)."""
        return self.budget_route or self.route_id


class ExitGateChecker:
    """Item + food part of a phase exit gate, over the M01 goal graph and food table."""

    COMPONENT = "supervisor.exit_gates"

    def __init__(
        self,
        facts: FactBase,
        *,
        graph: GoalGraph | None = None,
        foods: FoodTable | None = None,
        bus: EventBus | None = None,
    ) -> None:
        self.facts = facts
        self._graph = graph
        self._foods = foods
        self._bus = bus
        self._problem: str | None = None
        self._relevant: dict[str, frozenset[str]] = {}

    def _load(self) -> tuple[GoalGraph, FoodTable] | None:
        if self._graph is not None and self._foods is not None:
            return self._graph, self._foods
        if self._problem is not None:
            return None
        try:
            if self._graph is None:
                self._graph = GoalGraph(self.facts)
            if self._foods is None:
                self._foods = FoodTable.from_facts(self.facts)
        except NotConfigured as exc:
            self._problem = str(exc)
            if self._bus is not None:
                self._bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
            return None
        except Exception as exc:  # noqa: BLE001 - malformed knowledge data must fail closed, not crash the supervisor
            self._problem = repr(exc)
            if self._bus is not None:
                self._bus.publish(NotConfiguredEncountered(component=self.COMPONENT, what_to_set=f"fix knowledge data: {exc!r}"))
            return None
        return self._graph, self._foods

    @property
    def available(self) -> bool:
        return self._load() is not None

    @property
    def problem(self) -> str | None:
        return self._problem

    @property
    def graph(self) -> GoalGraph | None:
        loaded = self._load()
        return None if loaded is None else loaded[0]

    @property
    def foods(self) -> FoodTable | None:
        loaded = self._load()
        return None if loaded is None else loaded[1]

    def check(
        self,
        phase_spec: PhaseSpec,
        inventory: InventorySnapshot | None,
        *,
        worn: Iterable[str] | None = None,
        following_eyes: bool = False,
    ) -> ExitGateCheck | None:
        """The knowledge module's verdict, or ``None`` when the goal graph is unavailable."""
        loaded = self._load()
        if loaded is None:
            return None
        graph, foods = loaded
        return exit_gate_check(phase_spec, inventory, graph=graph, foods=foods, worn=worn, following_eyes=following_eyes)

    def food_points(self, inventory: InventorySnapshot | None) -> float | None:
        loaded = self._load()
        if loaded is None:
            return None
        d = loaded[1].detail(inventory)
        return None if d is None else d.total

    def relevant_items(self, phase_spec: PhaseSpec) -> frozenset[str] | None:
        """Items whose count moving up is progress toward this phase's exit gate (gate items + prerequisites)."""
        key = phase_spec.id.value
        if key in self._relevant:
            return self._relevant[key]
        loaded = self._load()
        if loaded is None:
            return None
        graph = loaded[0]
        items: set[str] = set()
        for gi in phase_spec.exit_gate.items:
            for cand in graph.gate_candidates(gi):
                items.add(cand)
                try:
                    items |= set(graph.prerequisites(cand))
                except Exception:  # noqa: BLE001 - an item without recipe data still counts itself
                    pass
        # The planner names one tag member (oak logs); any variant of the same kind counts
        # (birch logs): add tag-mates that share the item's kind suffix (_log, _planks, _wool, _bed).
        for members in graph.tags.values():
            hit = items.intersection(members)
            for r in hit:
                if "_" in r:
                    suffix = "_" + r.rsplit("_", 1)[1]
                    items |= {m for m in members if m.endswith(suffix)}
        out = frozenset(items)
        self._relevant[key] = out
        return out


@dataclass
class SupervisorContext:
    """Mutable supervisor state read by the ``supervisor.*`` predicates (one per run)."""

    mode: RunMode
    facts: FactBase
    phase_table: PhaseTable
    exit_gates: ExitGateChecker
    risk: Callable[[], RiskPolicy] = RiskPolicy
    policy: SupervisorPolicy = field(default_factory=SupervisorPolicy)
    following_eyes: bool = False
    phase: PhaseId = PhaseId.OVERWORLD_KIT
    stage_epoch: int = 0
    phase_started_tick: int = 0
    routes: dict[str, RouteState] = field(default_factory=dict)
    abandoned_routes: dict[str, set[str]] = field(default_factory=dict)
    route_elapsed: dict[str, dict[str, int]] = field(default_factory=dict)  # phase -> clock key -> banked IGT ticks
    structure_choice: str | None = None  # a coordinate-entry id or CoordKind value the run committed to
    end_death_pending: bool = False  # a death in the End not yet answered by a re-entry
    goal_restated: bool | None = None  # INV-G: last strategist request restated goal + next milestone
    goal_detail: str = ""
    # INV-A: (IGT tick, carried irreplaceable counts) at 1 Hz, so an unread chest can be judged
    # against what left the inventory since it was placed (bounded: about an hour of samples)
    irreplaceable_history: deque[tuple[int, dict[tuple[str, str | None], int]]] = field(default_factory=lambda: deque(maxlen=3600))

    def risk_policy(self) -> RiskPolicy:
        try:
            r = self.risk()
        except Exception:  # noqa: BLE001 - a broken policy source falls back to the playbook defaults
            return RiskPolicy()
        return r if isinstance(r, RiskPolicy) else RiskPolicy()

    def floor(self) -> float:
        """Confidence floor for 'confident' readings (risk policy in force)."""
        return self.risk_policy().min_perception_confidence

    def active_route(self, phase: PhaseId | str | None = None) -> RouteState | None:
        p = PhaseId(phase) if phase is not None else self.phase
        return self.routes.get(p.value)

    def phase_spec(self, phase: PhaseId | str | None = None) -> PhaseSpec:
        return self.phase_table.phase(phase if phase is not None else self.phase)

