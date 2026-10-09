"""SimHarness: one call to get a scenario world wired the way the runner wires a body.

    h = await SimHarness.create("booth_barter_site", seed=3)
    outcome = await h.run_skill(my_skill, {"batch": 8})
    assert h.scenario.success(h.world)          # ground truth (tests only)

It builds an OFFLINE_SIM / TEST ruleset, a GameClock over the exact SimTickSource
(started and aligned to the scenario's day time and nominal IGT), the SimBody, an event
bus with a memory sink (which also receives ``SimTruth`` directly, bypassing bus
subscribers), the PauseController, the BodyLock, ledgers with a WorldModel-like
writer key, :class:`~rsg.bodies.sim.views.SimViews`, the core predicate registry and the
fact base (core + sim tables), and creates :class:`~rsg.core.skill.SkillContext` objects.

The inventory ledger defaults to ``inventory_mode="observed"`` (committed only from an
open inventory screen, like a real body); pass ``"truth"`` explicitly for oracle or
set-piece tests that do not exercise reading the inventory.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

from rsg.core.bodylock import BodyLock, Lease, Priority
from rsg.core.clock import GameClock, PauseController
from rsg.core.events import EventBus, MemorySink
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordinateBook, InventoryLedger, MilestoneLedger, WriterKey
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.predicates import PredicateRegistry, default_registry
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.skill import CancellationToken, Skill, SkillContext, run_skill_call

from .actuator import SimQuickViews, SimTickFreezer, align_clock
from .body import SimComposedBody, build_sim_body, make_sim_clock
from .scenarios import SCENARIOS, Scenario, build_scenario
from .truth import SimTruthView
from .views import SimViews
from .world import SimConfig, SimWorld

__all__ = ["SimHarness"]


@dataclass
class SimHarness:
    world: SimWorld
    scenario: Scenario | None
    ruleset: Ruleset
    clock: GameClock
    body: SimComposedBody
    bus: EventBus
    sink: MemorySink
    pause: PauseController
    lock: BodyLock
    writer: WriterKey
    supervisor_key: WriterKey
    inventory: InventoryLedger
    coords: CoordinateBook
    milestones: MilestoneLedger
    views: SimViews
    predicates: PredicateRegistry
    facts: FactBase
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    async def create(
        cls,
        scenario: str | SimWorld = "fresh_spawn",
        seed: int = 0,
        *,
        tier: TimingTier = TimingTier.PAUSE,
        mode: RunMode = RunMode.OFFLINE_SIM,
        config: SimConfig | None = None,
        inventory_mode: Literal["observed", "truth"] = "observed",
        think_pause: Literal["menu", "tick_freeze"] = "menu",
        **params: Any,
    ) -> "SimHarness":
        """``think_pause="tick_freeze"``: the PauseController freezes ticks (:class:`~rsg.bodies.sim.actuator.SimTickFreezer`,
        the TRAINING think pause) instead of opening the pause menu, and the contexts get the quick-view
        port (:class:`~rsg.bodies.sim.actuator.SimQuickViews`, ``extras["quick_views"]``) as a TRAINING run
        with the practice mod's input and frames does."""
        world = scenario if isinstance(scenario, SimWorld) else build_scenario(scenario, seed, config=config, **params)
        sc = SCENARIOS.get(world.scenario_name)
        role = ProcessRole.TEST if mode is RunMode.OFFLINE_SIM else ProcessRole.TRAINER
        ruleset = Ruleset.for_mode(mode, role, tier=tier)
        clock, _src = make_sim_clock(world)
        clock.start()
        align_clock(clock, world)
        bus = EventBus(run_id=f"sim-{world.scenario_name}-{world.seed}")
        sink = MemorySink()
        bus.add_sink(sink)
        # ground truth goes straight into the harness's memory sink (the run record), never
        # to bus subscribers, so agent components under test cannot read it
        body = build_sim_body(None, ruleset, clock, bus, scenario=world, truth_sink=sink)
        pause = PauseController(ruleset, clock, SimTickFreezer(world) if think_pause == "tick_freeze" else body, publish=bus.publish)
        writer = WriterKey("worldmodel")
        sup = WriterKey("supervisor")
        inv = InventoryLedger(writer, ruleset.mode)
        coords = CoordinateBook(writer, ruleset.mode)
        ms = MilestoneLedger(sup, ruleset.mode)
        views = SimViews(body, world, clock, ruleset.mode, writer=writer, inventory=inv, coords=coords, milestones=ms, inventory_mode=inventory_mode)
        h = cls(world, sc, ruleset, clock, body, bus, sink, pause, BodyLock(body, publish=bus.publish), writer, sup, inv, coords, ms, views, default_registry(), world.rules.facts)
        if think_pause == "tick_freeze":
            h.extras["quick_views"] = SimQuickViews(world, body)
        await body.start()
        await views.refresh()
        return h

    @property
    def truth(self) -> SimTruthView:
        return SimTruthView(self.world)

    def success(self) -> bool:
        if self.scenario is None:
            raise ValueError("no scenario acceptance for a hand-built world")
        return self.scenario.success(self.world)

    def metrics(self) -> dict[str, Any]:
        return self.scenario.metrics(self.world) if self.scenario else {}

    def profile_extras(self) -> dict[str, Any]:
        """The simulated client as the run's client profile (``extras["client_profile"]``): the
        motor converts pixels to angles with its FOV and window size (rsg.motor.fov), so they must
        be the simulator's, not the ruleset profiles' Quake Pro default."""
        from rsg.core.config import ClientSettingsProfile

        cfg = self.world.config
        return {"client_profile": ClientSettingsProfile(fov_normal=int(round(cfg.fov)), window_width=int(cfg.window[0]), window_height=int(cfg.window[1]), gui_scale=int(cfg.gui_scale), render_distance=int(cfg.render_distance))}

    async def context(self, call: SkillCall, priority: Priority = Priority.SKILL, **extras: Any) -> tuple[SkillContext, Lease]:
        lease = await self.lock.acquire(f"skill:{call.skill}", priority)
        ctx = SkillContext(
            call=call,
            body=lease.body,
            clock=self.clock,
            pause=self.pause,
            views=self.views,
            inventory=self.inventory,
            coords=self.coords,
            bus=self.bus,
            facts=self.facts,
            predicates=self.predicates,
            ruleset=self.ruleset,
            cancel=CancellationToken(),
            extras={**self.profile_extras(), **self.extras, **extras},
        )
        return ctx, lease

    async def run_skill(self, skill: Skill, params: dict[str, Any] | None = None, *, tick_budget: int | None = None, issued_by: Issuer = Issuer.TEST, priority: Priority = Priority.SKILL, **extras: Any) -> Outcome:
        spec = skill.spec
        clean = spec.validate_params(params or {})
        call = SkillCall(skill=spec.name, params=clean, tick_budget=tick_budget or spec.default_tick_budget, issued_by=issued_by, stage_epoch=0)
        ctx, lease = await self.context(call, priority, **extras)
        try:
            return await run_skill_call(skill, ctx)
        finally:
            lease.release()
            await self.views.refresh()
