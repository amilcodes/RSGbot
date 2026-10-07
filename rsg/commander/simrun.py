"""Offline: the Commander driving the full upper stack on a SimBody world (docs/COMMANDER.md 14 item 4).

Same construction as :mod:`rsg.runner.sim_campaign` (OFFLINE_SIM, every registered skill, the
progression set pieces as SimBody drivers), with ``StackConfig.arbiter_factory`` building the
Commander and its planner as the before-cycle hook. Test instrument only (imports rsg.bodies.sim).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock, PauseController
from rsg.core.events import EventBus, MemorySink, PhaseChanged
from rsg.core.latency import LatencyMonitor
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.llm.base import LlmClient

from .config import CommanderConfig
from .wiring import CommanderHandle, commander_factory


@dataclass
class SimRunResult:
    outcome: str
    detail: str
    steps: int
    igt_s: float
    wall_s: float
    milestones: tuple[str, ...]
    phases: tuple[str, ...]
    summary: dict[str, Any]
    events: list[Any] = field(default_factory=list)
    handle: Any = None


async def run_sim_commander(
    seed: int,
    cfg: CommanderConfig,
    clients: Mapping[str, LlmClient],
    *,
    settings: Any = None,
    knowledge: Any = None,
    max_steps: int = 120,
    wall_timeout_s: float = 60.0,
    skills: str = "drivers",
    scenario: str = "fresh_spawn",
    out_dir: Path | None = None,
    pause_tier: bool = True,
) -> SimRunResult:
    from rsg.bodies.sim import SimConfig, build_scenario, build_sim_body
    from rsg.bodies.sim.actuator import align_clock
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase
    from rsg.runner.registry import build_skill_registry
    from rsg.runner.sim_drivers import SPEC_TAG_OVERRIDES, DriverPlan, SimDirector, driven_names, install_drivers
    from rsg.runner.stack import StackConfig, build_upper_stack
    from rsg.strategist import SchedulerConfig  # noqa: F401 - imported for parity with the campaign
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig

    settings = settings or Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    knowledge = knowledge or KnowledgeBase.load(settings)
    run_id = f"commander-sim-{seed}"
    ruleset = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, tier=TimingTier.PAUSE if pause_tier else TimingTier.REALTIME, run_id=run_id)
    bus = EventBus(run_id=run_id)
    sink = MemorySink()
    bus.add_sink(sink)
    clock = GameClock()
    world = build_scenario(scenario, seed, config=SimConfig(seed=seed, natural_spawning=False))
    body = build_sim_body(settings, ruleset, clock, bus, scenario=world, truth_sink=MemorySink())
    handles: list[CommanderHandle] = []
    try:
        await body.start()
        clock.start()
        align_clock(clock, world)
        latency = LatencyMonitor(settings.latency, publish=bus.publish)
        pause = PauseController(ruleset, clock, body, publish=bus.publish)
        lock = BodyLock(body, publish=bus.publish)
        registry = build_skill_registry()
        substituted: list[str] = []
        if skills == "drivers":
            director = SimDirector(world, DriverPlan.for_seed(seed, death_drill=False), knowledge.facts, knowledge.phases, knowledge.foods)
            registry = install_drivers(registry, director)
            substituted = list(driven_names(registry.names()))
        factory = commander_factory(cfg, clients=clients, out_dir=out_dir, on_built=handles.append)
        stack = build_upper_stack(
            settings=settings,
            ruleset=ruleset,
            clock=clock,
            bus=bus,
            body=body,
            pause=pause,
            lock=lock,
            knowledge=knowledge,
            latency=latency,
            registry=registry,
            config=StackConfig(
                arbiter_kind="commander",
                arbiter_factory=factory,
                knowledge_mode="none",
                supervisor=SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.01)),
                pump_mode="pull",
                record_lessons=False,
                run_index=seed,
                cycle_ticks=5,
                extra_tag_exemptions={t: f"sim driver for {k}" for k, tags in SPEC_TAG_OVERRIDES.items() if k in substituted for t in tags},
            ),
        )
        t0 = time.monotonic()
        try:
            res = await asyncio.wait_for(stack.run(max_steps=max_steps), timeout=wall_timeout_s)
            outcome = res.outcome.value if res.outcome is not None else "step_limit"
            detail, steps = res.detail or "", res.steps
        except TimeoutError:
            outcome, detail, steps = "wall_timeout", f"{wall_timeout_s}s", stack.executive.steps
        wall = time.monotonic() - t0
        h = handles[0] if handles else None
        for t in list(getattr(h.planner, "_glance_tasks", ())) if h is not None else ():
            t.cancel()
        if h is not None:
            await h.aclose()
        return SimRunResult(
            outcome=outcome,
            detail=detail,
            steps=steps,
            igt_s=clock.igt_seconds(),
            wall_s=wall,
            milestones=tuple(stack.supervisor.milestones.snapshot().ids()),
            phases=tuple(e.new for e in sink.of(PhaseChanged)),  # type: ignore[attr-defined]
            summary=h.summary() if h is not None else {},
            events=list(sink.events),
            handle=h,
        )
    finally:
        try:
            await body.stop()
        except Exception:  # noqa: BLE001
            pass
        bus.close()


__all__ = ["SimRunResult", "run_sim_commander"]
