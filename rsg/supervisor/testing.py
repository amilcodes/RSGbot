"""Test builders for supervisor scenarios (tests/supervisor and other modules' tests). Never used at run time.

Everything builds real core objects: views with a real ``ClockSnapshot`` at a chosen IGT
tick and day time, supervisors over the frozen ``phases.yaml``, and scripted skills that
return outcomes with evidence of a chosen provenance (so the ruleset-mode evidence rules
are exercised for real).
"""

import functools
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from rsg.core.clock import ClockSnapshot
from rsg.core.directive import Directive
from rsg.core.events import EventBus, MemorySink
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.knowledge import FactBase
from rsg.core.observation import Reading
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.skill import SkillContext, SkillRegistry, SkillSpec
from rsg.core.testing import TestHarness, build_test_harness
from rsg.core.stamp import Stamp
from rsg.core.worldview import WorldView
from rsg.gates.testing import coord, det, gate_view, hazard, inventory, make_spec, milestones, reading, skill_registry
from rsg.knowledge.facts import load_fact_base

from .config import ExecutiveConfig, SupervisorConfig
from .executive import Executive
from .supervisor import Supervisor

__all__ = [
    "ExecRig",
    "ScriptedSkill",
    "build_executive",
    "wire_executive",
    "at_tick",
    "coord",
    "default_facts",
    "det",
    "evidence",
    "failing",
    "gate_view",
    "hazard",
    "inventory",
    "make_directive",
    "make_spec",
    "make_supervisor",
    "milestones",
    "reading",
    "skill_registry",
    "sup_view",
]


@functools.cache
def default_facts() -> FactBase:
    """Core facts + data/facts (cached; the goal graph needs the recipe facts)."""
    return load_fact_base()


def evidence(provenance: Provenance = Provenance.SIM, summary: str = "test evidence", *, tick: int = 0) -> Evidence:
    return Evidence(kind=EvidenceKind.READING, provenance=provenance, stamp=Stamp(tick=tick, wall=tick / 20.0), source="test", summary=summary)


def at_tick(view: WorldView, tick: int, *, day_time: int | None = None, paused: bool = False) -> WorldView:
    """``view`` with its clock at IGT ``tick`` (and ``day_time``; default: the tick modulo a day)."""
    clock = ClockSnapshot(
        igt_ticks=tick,
        igt_exact=True,
        rta_seconds=tick / 20.0,
        paused=paused,
        loading=False,
        pause_count=0,
        paused_seconds=0.0,
        day_time_ticks=(tick % 24000) if day_time is None else day_time,
    )
    return view.evolve(clock=clock, stamp=Stamp(tick=tick, wall=tick / 20.0))


_GATE_VIEW_KEYS = frozenset(
    {"mode", "provenance", "dimension", "position", "detections", "hazards", "hud", "extras", "reached", "inventory_snapshot", "coords", "phase", "stage_epoch"}
)


def sup_view(tick: int = 0, *, day_time: int | None = None, seq: int = 1, **kw: Any) -> WorldView:
    """A view at IGT ``tick``: ``gate_view`` keywords, plus any other WorldView reading field
    (``f3``, ``screen``, ``eye``, ``death``, ``subtitles`` ...) given as a value or a Reading."""
    gate_kw = {k: v for k, v in kw.items() if k in _GATE_VIEW_KEYS}
    other = {k: v for k, v in kw.items() if k not in _GATE_VIEW_KEYS}
    view = gate_view(seq=seq, **gate_kw)
    prov = gate_kw.get("provenance", Provenance.SIM)
    if other:
        view = view.evolve(**{k: v if isinstance(v, Reading) else reading(v, prov) for k, v in other.items()})
    return at_tick(view, tick, day_time=day_time)


def make_supervisor(
    *,
    mode: RunMode = RunMode.OFFLINE_SIM,
    tier: TimingTier = TimingTier.PAUSE,
    config: SupervisorConfig | None = None,
    facts: FactBase | None = None,
    **kw: Any,
) -> tuple[Supervisor, EventBus, MemorySink]:
    """A supervisor over the frozen core data with a memory-sink bus."""
    if mode.is_ruleset:
        ruleset = Ruleset.ruleset_run(tier, role=ProcessRole.AGENT)
    else:
        ruleset = Ruleset.for_mode(mode, ProcessRole.TEST, tier=tier)
    bus = EventBus(run_id="supervisor-test")
    sink = MemorySink()
    bus.add_sink(sink)
    sup = Supervisor(ruleset, facts or default_facts(), bus, config=config, **kw)
    return sup, bus, sink


def make_directive(sup: Supervisor, **kw: Any) -> Directive:
    """A directive for the supervisor's current stage (override any field)."""
    data: dict[str, Any] = {"model_id": "test-model", "based_on_stage_epoch": sup.stage_epoch, "stage": sup.phase.value}
    data.update(kw)
    return Directive(**data)


OutcomeFn = Callable[[SkillContext], Awaitable[Outcome] | Outcome]


class ScriptedSkill:
    """A registrable skill whose ``run`` is a test function; records every context it ran with.

    The default behaviour succeeds with one evidence item of ``provenance`` (SIM by default),
    so ruleset-mode tests can check that SIM evidence is never credited.
    """

    def __init__(
        self,
        spec: SkillSpec,
        fn: OutcomeFn | None = None,
        *,
        provenance: Provenance = Provenance.SIM,
        hold_ticks: int = 0,
    ) -> None:
        self.spec = spec
        self._fn = fn
        self.provenance = provenance
        self.hold_ticks = hold_ticks
        self.runs: list[SkillContext] = []
        self.idles = 0

    async def run(self, ctx: SkillContext) -> Outcome:
        self.runs.append(ctx)
        if self.hold_ticks:
            await ctx.body.wait_ticks(self.hold_ticks)
        if self._fn is not None:
            res = self._fn(ctx)
            if isinstance(res, Outcome):
                return res
            return await res
        return Outcome.succeeded(ctx.call, [evidence(self.provenance, f"{self.spec.name} done")])

    async def safe_idle(self, ctx: SkillContext) -> None:
        self.idles += 1


def failing(reason: str = "core.verification_failed") -> OutcomeFn:
    return lambda ctx: Outcome.failed(ctx.call, reason, "scripted failure")


# --- executive rig -------------------------------------------------------------------------------------------------


@dataclass
class ExecRig:
    """An Executive over the core test harness (RecordingActuator, StaticViews), real gates and option generator."""

    harness: TestHarness
    supervisor: Supervisor
    executive: Executive
    registry: SkillRegistry

    @property
    def sink(self) -> MemorySink:
        return self.harness.sink

    @property
    def actuator(self) -> Any:
        return self.harness.actuator

    def set_view(self, view: WorldView) -> None:
        self.harness.views.view = view

    def events(self, cls: type) -> list[Any]:
        return [e for e in self.harness.sink.events if isinstance(e, cls)]


def wire_executive(
    *skills: Any,
    ruleset: Ruleset,
    clock: Any,
    pause: Any,
    lock: Any,
    views: Any,
    bus: EventBus,
    predicates: Any,
    inventory: Any,
    coords: Any,
    capabilities: Any = None,
    arbiter: Any = None,
    fallback_arbiter: Any = "coded",
    config: SupervisorConfig | None = None,
    guide: Any = None,
    facts: FactBase | None = None,
    **sup_kw: Any,
) -> tuple[Supervisor, Executive, SkillRegistry]:
    """Supervisor + real gates + option generator + coded scheduler + Executive over any body stack.

    Tests pass the parts of ``rsg.core.testing.build_test_harness`` or of a SimBody harness
    (the package itself never imports a body). ``arbiter=None`` uses the coded scheduler.
    """
    from rsg.arbiter import CallBuilder, CodedScheduler
    from rsg.gates import GatedOptionGenerator, GateRegistry

    facts = facts or default_facts()
    cfg = config or SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005))
    sup = Supervisor(ruleset, facts, bus, config=cfg, predicates=predicates, **sup_kw)
    registry = SkillRegistry()
    for s in skills:
        registry.register(s)
    gates = GateRegistry(facts, sup.predicates, bus=bus, risk_policy=lambda: sup.policy_in_force)
    gen = GatedOptionGenerator(gates, bus, guide=guide, predicates=sup.predicates, capabilities=capabilities)

    def coded() -> Any:
        return CodedScheduler(facts=facts, bus=bus, calls=CallBuilder(registry=registry, risk_policy=lambda: sup.policy_in_force))

    arb = arbiter if arbiter is not None else coded()
    fb = coded() if fallback_arbiter == "coded" else fallback_arbiter
    ex = Executive(
        sup,
        clock=clock,
        pause=pause,
        lock=lock,
        views=views,
        skills=registry,
        options=gen,
        arbiter=arb,
        fallback_arbiter=fb,
        inventory=inventory,
        coords=coords,
    )
    return sup, ex, registry


def build_executive(
    *skills: Any,
    tier: TimingTier = TimingTier.PAUSE,
    view: WorldView | None = None,
    **kw: Any,
) -> ExecRig:
    """:func:`wire_executive` over ``rsg.core.testing.build_test_harness`` (RecordingActuator, StaticViews)."""
    h = build_test_harness(tier=tier, view=view or sup_view(0))
    sup, ex, registry = wire_executive(
        *skills,
        ruleset=h.ruleset,
        clock=h.clock,
        pause=h.pause,
        lock=h.lock,
        views=h.views,
        bus=h.bus,
        predicates=h.predicates,
        inventory=h.inventory,
        coords=h.coords,
        capabilities=h.body.capabilities,
        **kw,
    )
    return ExecRig(harness=h, supervisor=sup, executive=ex, registry=registry)
