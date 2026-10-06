"""The offline SimBody campaign (``rsg sim-campaign --seeds N``).

Every attempt runs the full upper stack exactly as a run does (:func:`build_upper_stack`:
WorldModel through the perception pump, supervisor, gates and option generator, the coded
scheduler or the random arbiter, every registered skill) over a fresh SimBody world
(``fresh_spawn:<seed>``) in OFFLINE_SIM, from spawn until a terminal status.

Strategist arms (the B4 knowledge-ablation axis, offline):

* ``none``: no strategist (knowledge mode ``none``): deadlines and scripted fallbacks only;
* ``scripted_llm``: the real strategist machinery (context assembler, parser, scheduler,
  directive gate, INV-G check) over :class:`ScriptedPlannerClient`, a deterministic
  stand-in LLM provider that answers with valid wire directives.

Skill profiles:

* ``drivers``: the progression set pieces are SimBody phase drivers
  (:mod:`rsg.runner.sim_drivers`, skill-layer doubles with the real specs); everything else
  is the real registered skill. This is the upper-stack campaign: completion here says the
  supervisor, gates, arbiter, strategist, world model and runner carry a run from spawn to
  the credits, not that the M13-M15 skills can.
* ``real``: only the real registered skills. Today it stalls early (docs/modules/runner.md,
  "Real-skill campaign"); the report shows how far each seed got.

The report gives, per arm: completion rate, IGT (median / mean over completions), deaths by
phase, the furthest phase reached, deadlines and fallbacks that fired, deaths recovered,
strategist directives accepted.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import Availability, HealthReport
from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock, PauseController
from rsg.core.config import Settings
from rsg.core.events import (
    DeadlineExpired,
    Death,
    DirectiveReceived,
    EventBus,
    FallbackTriggered,
    JsonlSink,
    MemorySink,
    PhaseChanged,
    Respawned,
    StrategistCalled,
)
from rsg.core.knowledge import PhaseId
from rsg.core.latency import LatencyMonitor
from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.version import TICKS_PER_SECOND
from rsg.llm.base import LlmRequest, LlmResponse, RoundCallback, RoundUsage, StopKind, TokenUsage, ToolExecutor, report_round

from .stack import StackConfig, build_upper_stack

log = logging.getLogger(__name__)

__all__ = [
    "ArmReport",
    "AttemptSummary",
    "CampaignConfig",
    "CampaignReport",
    "ScriptedPlannerClient",
    "crashed_summary",
    "render_report",
    "run_campaign",
    "run_sim_attempt",
]

Arm = Literal["none", "scripted_llm"]
SkillProfile = Literal["drivers", "real"]
PHASE_ORDER: tuple[str, ...] = tuple(p.value for p in PhaseId)

REAL_SKILL_HINTS: dict[str, list[dict[str, Any]]] = {
    "overworld_kit": [{"kind": "skill", "target": "overworld.craft_kit", "priority": 9, "params": [{"key": "gather", "value": True}]}],
}
"""Skill objectives the scripted planner adds in the ``real`` profile: what a strategist that
read the phase card would ask for (the coded scheduler alone never sets ``gather``)."""


# --- the scripted LLM provider ----------------------------------------------------------------------------------------

_OFFER_RE = re.compile(r"Offered now \(\d+ skills; phase (?P<phase>[a-z_]+|unknown);")
_NEXT_RE = re.compile(r"^Next milestone: (?P<id>[a-z_]+\.[a-z0-9_]+)\s*$")


class ScriptedPlannerClient:
    """A deterministic ``LlmClient`` for the offline campaign: no network, no model.

    It reads the GOAL and OPTIONS sections the context assembler rendered and answers in the
    directive wire format: the current phase as the stage, the next milestone (when it is a
    milestone id) as a priority-8 milestone objective, which the coded scheduler resolves to
    the offered skill that credits it, and the first offered progression skill (not
    ``survival.*``) as the preferred skill. The scheduler, the parser, the directive gate and
    INV-G treat it exactly as a real provider (the strategist arm of the campaign).
    """

    provider = "scripted"

    def __init__(self, model: str = "scripted-planner", *, phase_objectives: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.model = model
        self.calls = 0
        self.phase_objectives = dict(phase_objectives or {})

    def availability(self) -> HealthReport:
        return HealthReport(component="strategist.scripted_planner", availability=Availability.AVAILABLE, detail="offline deterministic planner (campaign only)")

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse:
        self.calls += 1
        text = request.user_text()
        phase, offered, next_ms = None, [], None
        in_options = False
        for line in text.splitlines():
            nm = _NEXT_RE.match(line.strip())
            if nm and next_ms is None:
                next_ms = nm.group("id")
            m = _OFFER_RE.search(line)
            if m:
                phase = m.group("phase")
                in_options = True
                continue
            if in_options:
                if line.startswith("- ") and ":" in line and not line.startswith("- ("):
                    offered.append(line[2:].split(":", 1)[0].strip())
                elif line.startswith("## "):
                    in_options = False
        preferred = [s for s in offered if not s.startswith("survival.")][:1]
        objectives = [dict(o) for o in self.phase_objectives.get(phase or "", []) if o.get("target") in offered]
        if next_ms:
            objectives.append({"kind": "milestone", "target": next_ms, "priority": 8, "params": []})
        answer = {
            "stage": phase if phase in PHASE_ORDER else None,
            "objectives": objectives[:5],
            "risk_policy": None,
            "deadline_adjustments": [],
            "preferred_skills": preferred,
            "option_bias": [],
            "lesson_notes": [],
            "rationale": "scripted planner: prefer the first offered progression skill",
        }
        usage = TokenUsage(input_tokens=max(1, len(text) // 4), output_tokens=60)
        report_round(on_round, RoundUsage(provider=self.provider, model_served=self.model, round=1, usage=usage))
        if answer["stage"] is None:
            return LlmResponse(provider=self.provider, model_requested=self.model, model_served=self.model, text="{}", stop=StopKind.END, usage=usage, rounds=1)
        return LlmResponse(provider=self.provider, model_requested=self.model, model_served=self.model, text=json.dumps(answer), stop=StopKind.END, usage=usage, rounds=1)


# --- configuration and results ---------------------------------------------------------------------------------------


class CampaignConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seeds: tuple[int, ...] = tuple(range(1, 11))
    arms: tuple[Arm, ...] = ("none", "scripted_llm")
    skills: SkillProfile = "drivers"
    tier: TimingTier = TimingTier.PAUSE
    arbiter: Literal["coded", "random"] = "coded"
    max_steps: int = Field(4000, ge=1)
    death_drill: bool = True
    scenario: str = "fresh_spawn"
    wall_timeout_s: float = Field(900.0, gt=0)
    cycle_ticks: int = Field(5, ge=0, le=20)  # world ticks per decision cycle (see PerceptionPump)
    natural_spawning: bool = False  # hostile spawning at night; off: deaths come from the drill, not from chance
    think_in_pause_tier: bool = False
    """Pause-tier strategist calls inside a think pause (serialised with the decision cycle by
    RunnerExecutive.think_between_cycles, as in ``rsg run``). Off by default so the campaign's
    recorded results stay comparable: with it on, the dragon phase sometimes stalls on a
    SimBody-driver liveness gap (docs/modules/runner.md, "Think pauses in the campaign")."""


class AttemptSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    seed: int
    arm: str
    skills: str
    outcome: str
    detail: str = ""
    igt_seconds: float
    wall_seconds: float
    steps: int
    furthest_phase: str | None
    phases: tuple[tuple[str, float], ...] = ()  # (phase, IGT seconds entered)
    milestones: tuple[str, ...] = ()
    deaths: tuple[tuple[str | None, str, bool], ...] = ()  # (phase, cause, recoverable)
    recovered_deaths: int = 0
    deadlines: tuple[str, ...] = ()
    fallbacks: tuple[str, ...] = ()
    directives_accepted: int = 0
    directives_dropped: int = 0
    strategist_calls: int = 0
    skill_calls: dict[str, int] = Field(default_factory=dict)
    substituted_skills: tuple[str, ...] = ()
    spec_overrides: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    not_configured: tuple[str, ...] = ()


class ArmReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    arm: str
    attempts: int
    completed: int
    completion_rate: float
    igt_minutes_median: float | None
    igt_minutes_mean: float | None
    deaths_by_phase: dict[str, int]
    deaths_recovered: int
    furthest_phase: dict[str, int]
    deadlines_fired: dict[str, int]
    fallbacks_fired: dict[str, int]
    directives_accepted: int
    outcomes: dict[str, int]


class CampaignReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: CampaignConfig
    arms: tuple[ArmReport, ...]
    attempts: tuple[AttemptSummary, ...]
    wall_seconds: float
    notes: tuple[str, ...] = ()


# --- one attempt -------------------------------------------------------------------------------------------------------


def _phase_index(phase: str | None) -> int:
    return PHASE_ORDER.index(phase) if phase in PHASE_ORDER else -1


def crashed_summary(seed: int, arm: str, config: CampaignConfig, exc: BaseException, wall_seconds: float = 0.0) -> AttemptSummary:
    """The summary of an attempt that raised: recorded as ``crashed``, never dropped."""
    return AttemptSummary(
        seed=seed,
        arm=arm,
        skills=config.skills,
        outcome=AttemptOutcome.CRASHED.value,
        detail=f"{type(exc).__name__}: {exc}"[:300],
        igt_seconds=0.0,
        wall_seconds=wall_seconds,
        steps=0,
        furthest_phase=None,
    )


async def run_sim_attempt(
    seed: int,
    arm: Arm,
    config: CampaignConfig,
    *,
    knowledge: Any,
    settings: Settings,
    out_dir: Path | None = None,
) -> AttemptSummary:
    """One fresh SimBody world played by the full upper stack (see the module docstring).

    Never raises for a bug in the attempt: an exception becomes an AttemptSummary with
    outcome ``crashed`` (like ``run_agent`` records CRASHED), so one attempt cannot lose the
    campaign's other results. Cancellation still propagates.
    """
    t0 = time.monotonic()
    try:
        return await _run_sim_attempt(seed, arm, config, knowledge=knowledge, settings=settings, out_dir=out_dir)
    except Exception as exc:  # noqa: BLE001 - recorded in the report, never hidden
        log.exception("sim attempt %s/%s crashed", arm, seed)
        return crashed_summary(seed, arm, config, exc, time.monotonic() - t0)


async def _run_sim_attempt(
    seed: int,
    arm: Arm,
    config: CampaignConfig,
    *,
    knowledge: Any,
    settings: Settings,
    out_dir: Path | None = None,
) -> AttemptSummary:
    from rsg.bodies.sim import SimConfig, build_scenario, build_sim_body

    run_id = f"simcampaign-{arm}-{config.skills}-{seed}"
    ruleset = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, tier=config.tier, run_id=run_id)
    bus = EventBus(run_id=run_id)
    sink = MemorySink()
    bus.add_sink(sink)
    truth = MemorySink()
    if out_dir is not None:
        bus.add_sink(JsonlSink(out_dir / run_id / "events.jsonl"))
    clock = GameClock()
    world = build_scenario(config.scenario, seed, config=SimConfig(seed=seed, natural_spawning=config.natural_spawning))
    body = build_sim_body(settings, ruleset, clock, bus, scenario=world, truth_sink=truth)
    try:
        return await _play_sim_attempt(seed, arm, config, knowledge=knowledge, settings=settings, ruleset=ruleset, bus=bus, sink=sink, clock=clock, world=world, body=body)
    finally:
        try:
            await body.stop()
        except Exception:  # noqa: BLE001 - shutdown must finish
            log.exception("sim body stop failed")
        bus.close()


async def _play_sim_attempt(
    seed: int,
    arm: Arm,
    config: CampaignConfig,
    *,
    knowledge: Any,
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus,
    sink: MemorySink,
    clock: GameClock,
    world: Any,
    body: Any,
) -> AttemptSummary:
    import asyncio

    from rsg.bodies.sim.actuator import align_clock
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig

    from .registry import build_skill_registry
    from .sim_drivers import SPEC_PRECONDITION_OVERRIDES, SPEC_TAG_OVERRIDES, DriverPlan, SimDirector, driven_names, install_drivers

    await body.start()
    clock.start()
    align_clock(clock, world)
    latency = LatencyMonitor(settings.latency, publish=bus.publish)
    pause = PauseController(ruleset, clock, body, publish=bus.publish)
    lock = BodyLock(body, publish=bus.publish)
    registry = build_skill_registry()
    substituted: tuple[str, ...] = ()
    overrides: dict[str, tuple[str, ...]] = {}
    director = None
    if config.skills == "drivers":
        director = SimDirector(world, DriverPlan.for_seed(seed, death_drill=config.death_drill), knowledge.facts, knowledge.phases, knowledge.foods)
        registry = install_drivers(registry, director)
        substituted = tuple(driven_names(registry.names()))
        overrides = {k: tuple(f"tag:{t}" for t in v) for k, v in SPEC_TAG_OVERRIDES.items() if k in substituted}
        for k, v in SPEC_PRECONDITION_OVERRIDES.items():
            if k in substituted:
                overrides[k] = overrides.get(k, ()) + tuple(f"precondition:{c}" for c in v)
    strategist = None
    if arm == "scripted_llm":
        from rsg.calculators.tools import CalculatorToolbox
        from rsg.strategist import LlmStrategist, StrategistToolbox

        toolbox = StrategistToolbox(CalculatorToolbox.from_settings(settings, knowledge.facts), knowledge.graph, bus=bus)
        planner = ScriptedPlannerClient(phase_objectives=REAL_SKILL_HINTS if config.skills == "real" else None)
        strategist = LlmStrategist(planner, toolbox=toolbox, bus=bus, phase_table=knowledge.phases, known_routes=knowledge.retriever.cards.all_routes().keys())
    sup_cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.01))
    from rsg.strategist import SchedulerConfig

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
        strategist=strategist,
        config=StackConfig(
            arbiter_kind=config.arbiter,
            arbiter_seed=seed,
            knowledge_mode="phase_cards" if arm == "scripted_llm" else "none",
            supervisor=sup_cfg,
            # pause tier, think_in_pause_tier: every strategist call freezes the world between decision cycles
            scheduler=SchedulerConfig(period_s=10.0, call_budget_s=3.0, debounce_s=0.0, think_in_pause_tier=config.think_in_pause_tier),
            pump_mode="pull",
            record_lessons=False,
            run_index=seed,
            cycle_ticks=config.cycle_ticks,
            extra_tag_exemptions={t: f"sim driver for {k} drops it (SPEC_TAG_OVERRIDES)" for k, tags in SPEC_TAG_OVERRIDES.items() if k in substituted for t in tags},
        ),
    )
    t0 = time.monotonic()
    detail = ""
    try:
        result = await asyncio.wait_for(stack.run(max_steps=config.max_steps), timeout=config.wall_timeout_s)
        outcome = result.outcome
        detail = result.detail
        steps = result.steps
    except TimeoutError:
        outcome, steps, detail = None, stack.executive.steps, f"wall-clock limit {config.wall_timeout_s:g} s"
    wall = time.monotonic() - t0
    phases = tuple((e.new, (e.stamp.tick or 0) / TICKS_PER_SECOND) for e in sink.of(PhaseChanged))  # type: ignore[attr-defined]
    reached = [p for p, _ in phases]
    furthest = max(reached, key=_phase_index) if reached else stack.supervisor.phase.value
    deaths = tuple((e.phase, e.cause, e.recoverable) for e in sink.of(Death))  # type: ignore[attr-defined]
    respawns = len(sink.of(Respawned))
    recovered = sum(1 for e in sink.events if getattr(e, "kind", "") == "skill_finished" and getattr(e, "skill", "") == "survival.death_recovery" and getattr(e, "status", "") == "succeeded")
    ds = sink.of(DirectiveReceived)
    summary = AttemptSummary(
        seed=seed,
        arm=arm,
        skills=config.skills,
        outcome=(outcome.value if outcome is not None else "step_limit"),
        detail=detail[:300],
        igt_seconds=clock.igt_seconds(),
        wall_seconds=wall,
        steps=steps,
        furthest_phase=furthest,
        phases=phases,
        milestones=tuple(stack.supervisor.milestones.snapshot().ids()),
        deaths=deaths,
        recovered_deaths=min(recovered, len(deaths)) if respawns else 0,
        deadlines=tuple(e.deadline_id for e in sink.of(DeadlineExpired)),  # type: ignore[attr-defined]
        fallbacks=tuple(e.fallback_id for e in sink.of(FallbackTriggered)),  # type: ignore[attr-defined]
        directives_accepted=sum(1 for e in ds if e.accepted),  # type: ignore[attr-defined]
        directives_dropped=sum(1 for e in ds if not e.accepted),  # type: ignore[attr-defined]
        strategist_calls=len(sink.of(StrategistCalled)),
        skill_calls=dict(director.calls) if director is not None else {},
        substituted_skills=substituted,
        spec_overrides=overrides,
        not_configured=tuple(dict.fromkeys(f"{e.component}" for e in stack.not_configured)),
    )
    return summary


# --- the campaign ------------------------------------------------------------------------------------------------------


def _arm_report(arm: str, attempts: Sequence[AttemptSummary]) -> ArmReport:
    done = [a for a in attempts if a.outcome == AttemptOutcome.COMPLETED.value]
    igt = [a.igt_seconds / 60.0 for a in done]
    deaths: Counter[str] = Counter()
    for a in attempts:
        for phase, _cause, _rec in a.deaths:
            deaths[phase or "unknown"] += 1
    return ArmReport(
        arm=arm,
        attempts=len(attempts),
        completed=len(done),
        completion_rate=(len(done) / len(attempts)) if attempts else 0.0,
        igt_minutes_median=statistics.median(igt) if igt else None,
        igt_minutes_mean=statistics.fmean(igt) if igt else None,
        deaths_by_phase=dict(deaths),
        deaths_recovered=sum(a.recovered_deaths for a in attempts),
        furthest_phase=dict(Counter(a.furthest_phase or "none" for a in attempts)),
        deadlines_fired=dict(Counter(d for a in attempts for d in a.deadlines)),
        fallbacks_fired=dict(Counter(f for a in attempts for f in a.fallbacks)),
        directives_accepted=sum(a.directives_accepted for a in attempts),
        outcomes=dict(Counter(a.outcome for a in attempts)),
    )


def _attempt_in_process(seed: int, arm: str, config_json: str, settings_json: str, out_dir: str | None) -> str:
    """Worker entry point (a separate process): one attempt, returned as JSON."""
    import asyncio

    from rsg.knowledge import KnowledgeBase

    config = CampaignConfig.model_validate_json(config_json)
    try:
        settings = Settings.model_validate_json(settings_json)
        knowledge = KnowledgeBase.load(settings)
        summary = asyncio.run(run_sim_attempt(seed, arm, config, knowledge=knowledge, settings=settings, out_dir=Path(out_dir) if out_dir else None))  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 - the worker's own setup failed: still one crashed row
        summary = crashed_summary(seed, arm, config, exc)
    return summary.model_dump_json()


async def run_campaign(config: CampaignConfig, *, out_dir: Path | None = None, settings: Settings | None = None, workers: int = 1) -> CampaignReport:
    """Every seed x arm attempt, then the per-arm report (written to ``out_dir`` when given).

    ``workers > 1`` runs attempts in separate processes (each its own world, stack and bus;
    attempts share nothing), which is how the integration test keeps ten seeds affordable.
    """
    import asyncio

    from rsg.knowledge import KnowledgeBase

    t0 = time.monotonic()
    base = settings or Settings.load()
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        lessons = out_dir / "lessons"
    else:
        lessons = None
    settings_ = base.model_copy(update={"paths": base.paths.model_copy(update={"lessons_dir": lessons or base.paths.lessons_dir})})
    jobs = [(seed, arm) for arm in config.arms for seed in config.seeds]
    attempts: list[AttemptSummary] = []
    if workers > 1:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor

        loop = asyncio.get_running_loop()
        ctx = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
            futs = [
                loop.run_in_executor(pool, _attempt_in_process, seed, arm, config.model_dump_json(), settings_.model_dump_json(), str(out_dir) if out_dir else None)
                for seed, arm in jobs
            ]
            for (seed, arm), raw in zip(jobs, await asyncio.gather(*futs, return_exceptions=True)):
                if isinstance(raw, BaseException):  # the worker process itself died
                    attempts.append(crashed_summary(seed, arm, config, raw))
                else:
                    attempts.append(AttemptSummary.model_validate_json(raw))
    else:
        knowledge = KnowledgeBase.load(settings_)
        for seed, arm in jobs:
            attempts.append(await run_sim_attempt(seed, arm, config, knowledge=knowledge, settings=settings_, out_dir=out_dir))
    arms = tuple(_arm_report(arm, [a for a in attempts if a.arm == arm]) for arm in config.arms)
    notes = []
    if config.skills == "drivers":
        notes.append("skills profile 'drivers': progression set pieces are SimBody phase drivers (skill-layer doubles with the real specs); completion measures the upper stack, not the M13-M15 skills")
    report = CampaignReport(config=config, arms=arms, attempts=tuple(attempts), wall_seconds=time.monotonic() - t0, notes=tuple(notes))
    if out_dir is not None:
        (out_dir / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
        (out_dir / "REPORT.md").write_text(render_report(report), encoding="utf-8")
    return report


def render_report(report: CampaignReport) -> str:
    """The terminal / REPORT.md rendering."""
    c = report.config
    lines = [
        "# SimBody campaign",
        "",
        f"- seeds: {len(c.seeds)} ({c.seeds[0]}..{c.seeds[-1]}), scenario {c.scenario}, tier {c.tier.value}, arbiter {c.arbiter}, skills {c.skills}",
        f"- wall time: {report.wall_seconds:.0f} s",
        *[f"- note: {n}" for n in report.notes],
        "",
        "| arm | completed | rate | IGT median (min) | IGT mean (min) | deaths (by phase) | recovered | directives |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for a in report.arms:
        med = "-" if a.igt_minutes_median is None else f"{a.igt_minutes_median:.1f}"
        mean = "-" if a.igt_minutes_mean is None else f"{a.igt_minutes_mean:.1f}"
        dbp = ", ".join(f"{k} {v}" for k, v in sorted(a.deaths_by_phase.items())) or "none"
        lines.append(f"| {a.arm} | {a.completed}/{a.attempts} | {a.completion_rate:.0%} | {med} | {mean} | {dbp} | {a.deaths_recovered} | {a.directives_accepted} |")
    lines += ["", "## Deadlines and fallbacks fired", ""]
    for a in report.arms:
        dl = ", ".join(f"{k} x{v}" for k, v in sorted(a.deadlines_fired.items())) or "none"
        fb = ", ".join(f"{k} x{v}" for k, v in sorted(a.fallbacks_fired.items())) or "none"
        lines.append(f"- {a.arm}: deadlines {dl}; fallbacks {fb}")
    lines += ["", "## Attempts", "", "| arm | seed | outcome | IGT (min) | furthest phase | deaths | deadlines |", "|---|---|---|---|---|---|---|"]
    for t in report.attempts:
        lines.append(f"| {t.arm} | {t.seed} | {t.outcome} | {t.igt_seconds / 60.0:.1f} | {t.furthest_phase} | {len(t.deaths)} | {', '.join(t.deadlines) or '-'} |")
    subs = next((t.substituted_skills for t in report.attempts if t.substituted_skills), ())
    if subs:
        lines += ["", f"Substituted skills ({len(subs)}): " + ", ".join(subs)]
    ov = next((t.spec_overrides for t in report.attempts if t.spec_overrides), {})
    if ov:
        lines += ["Spec tag overrides (gate deadlocks of the real specs): " + "; ".join(f"{k} drops {', '.join(v)}" for k, v in ov.items())]
    return "\n".join(lines) + "\n"
