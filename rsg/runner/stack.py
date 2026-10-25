"""The upper stack over any body: world model, supervisor, gates, options, arbiter, strategist.

:func:`build_upper_stack` is the one place the layers are wired (docs/ARCHITECTURE.md
section 8, the sketches in docs/modules/supervisor.md and strategist.md); the ruleset run,
rehearsal, the offline SimBody run and the simulated campaign all go through it.

    FactBase / PhaseTable / cards       KnowledgeBase.load (M01)
    Supervisor                          MilestoneLedger writer, phase sink = WorldModel (M16)
    WorldModel + PerceptionPump         single writer of views; every capture feeds it (M06)
    ExtrasHub                           skill trackers -> view extras (M12-M15)
    GateRegistry + GatedOptionGenerator phase-card guide with routes (M11)
    arbiter + coded fallback            build_arbiter; NotConfigured -> coded (M17); LLM kinds metered
    strategist + scheduler              build_strategist / build_strategist_loop; INV-G checked (M18)
    RunnerExecutive                     the decision loop (M16), risk policy for motor (M10)

With no policy named (``rsg run``, library callers) the stack's defaults are the legacy Claude top level
(``models.strategist_provider: claude_code``, ``models.arbiter: llm``, ``vision.enabled``; a comparison arm since
DECISIONS 2026-10-08 00:50 [cleanup]; live attempts default to the Commander, which plugs in through
``StackConfig.arbiter_factory``): the Opus strategist, the Claude skill picker at every decision (fed
the current in-game frame from :class:`~rsg.vision_advisor.frames.GameFrameKeeper` and the vision
spotter's targets from ``context_extras["vision_spotter"]``) and the vision spotter. Code
executes skills, enforces gates and reflexes, and the coded scheduler decides only when a model
errs, times out or hits the plan's usage limit. One :class:`~rsg.llm.limits.UsageLimitLatch`
(``UpperStack.limit_latch``, ``context_extras["usage_limit"]``) is shared by every model role:
after a usage limit, the rest of the attempt runs coded.

In the pause tier :meth:`RunnerExecutive.set_before_cycle` runs the strategist's due calls
(phase change, alarm, failed skill, every ``models.strategist_cadence.every_n_decisions``
decisions) before the next decision cycle, with the world paused.

Pause-tier think pauses: the strategist scheduler runs as its own task, so its think hook is
``RunnerExecutive.think_between_cycles``: it waits for the executive's current decision cycle
(and the skill it runs) to end before ``PauseController.think`` freezes the world, and the
next cycle starts only after the resume. The executive's own arbiter think pauses happen
inside its cycle. A think pause therefore never lands on a running skill.

Track B (realtime tier only): :func:`build_motor_policy` builds ``VptPolicy`` from
``models.policy_weights_path``; without weights (or torch) it publishes
``NotConfiguredEncountered(component="motor.policy")`` and the run continues without
``motor.policy_run``.

Knowledge modes (B4 ablation axis): ``phase_cards`` (default: the strategist with the phase
cards), ``none`` (no strategist: the supervisor runs deadlines and scripted fallbacks alone).
``large_static_kb`` is not implemented by the context assembler and fails closed.
"""

from __future__ import annotations

import os

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from rsg.core.body import ComposedBody
from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock, PauseController, PauseReason
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden
from rsg.core.events import Event, EventBus, NotConfiguredEncountered
from rsg.core.latency import LatencyMonitor
from rsg.core.predicates import default_registry
from rsg.core.availability import Availability, untested
from rsg.core.ruleset import Ruleset, TimingTier
from rsg.core.skill import SkillRegistry
from rsg.supervisor import ExecutiveResult, Supervisor, SupervisorConfig

from .executive import GoalCheckedStrategist, RunnerExecutive
from .extras import ExtrasHub, build_skill_extras_hub
from .perception import PerceptionPump, PumpMode, UnavailablePerceptionWatch
from .registry import IntegrationReport, build_skill_registry, integration_problems

log = logging.getLogger(__name__)

__all__ = ["KnowledgeMode", "StackConfig", "UpperStack", "build_motor_policy", "build_upper_stack", "IntegrationRefused"]

KnowledgeMode = Literal["none", "phase_cards", "large_static_kb"]


class IntegrationRefused(RuntimeError):
    """The skill registry does not resolve what the frozen core data names (start refused)."""

    def __init__(self, report: IntegrationReport) -> None:
        self.report = report
        super().__init__("integration checks failed:\n  " + "\n  ".join(report.problems()))


@dataclass
class StackConfig:
    """Wiring choices for one run (engineering knobs, not game numbers)."""

    arbiter_kind: str | None = None  # None: settings.models.arbiter
    knowledge_mode: KnowledgeMode = "phase_cards"
    supervisor: SupervisorConfig | None = None
    scheduler: Any = None  # rsg.strategist.SchedulerConfig
    pump_mode: PumpMode = "pull"
    record_lessons: bool = True
    strict_integration: bool = True
    run_index: int | None = None
    arbiter_seed: int | None = None
    cycle_ticks: int = 0  # pull mode only: world ticks per decision cycle while no lease is held
    unavailable_captures: int = 20  # consecutive all-UNAVAILABLE captures -> NOT_CONFIGURED
    # ... lasting at least this long (wall seconds). 600: on the cloud machine both games render in software (llvmpipe); a
    # world generated on the other instance starved one client's rendering for over 2 min and ended a healthy attempt
    # (live 2026-10-25 i1 093902: 'no frame ... within 3000 ms', 20 captures in 120 s)
    unavailable_min_s: float = 600.0
    arbiter_llm_client: Any = None  # tests only: an offline LlmClient for the LLM arbiter (rsg.arbiter.testing.FakeLlmProvider)
    extra_tag_exemptions: dict[str, str] = field(default_factory=dict)  # test registries only (the campaign's SimBody drivers)
    start_phase: str | None = None  # None: the phase table's first phase (overworld_kit); live segments start mid-run
    arbiter_factory: Any = None  # parts dict -> arbiter (core change request 4; rsg.commander.wiring.commander_factory); its ``before_cycle`` becomes the executive's hook


@dataclass
class UpperStack:
    """Everything above the body for one run."""

    settings: Settings
    ruleset: Ruleset
    clock: GameClock
    bus: EventBus
    body: ComposedBody
    pause: PauseController
    lock: BodyLock
    knowledge: Any  # rsg.knowledge.KnowledgeBase
    latency: LatencyMonitor
    registry: SkillRegistry
    integration: IntegrationReport
    supervisor: Supervisor
    world_model: Any  # rsg.worldmodel.WorldModel
    hub: ExtrasHub
    pump: PerceptionPump
    gates: Any
    options: Any
    arbiter: Any
    coded: Any
    strategist: Any | None
    scheduler: Any | None
    executive: RunnerExecutive
    context_extras: dict[str, Any]
    not_configured: list[NotConfiguredEncountered] = field(default_factory=list)
    arbiter_usage: Any = None  # rsg.llm.usage.UsageMeter of an LLM arbiter (None for coded / random / Jev)
    limit_latch: Any = None  # rsg.llm.limits.UsageLimitLatch shared by every model role of the run
    frame_keeper: Any = None  # rsg.vision_advisor.frames.GameFrameKeeper (newest in-game frame)

    @property
    def facts(self) -> Any:
        return self.knowledge.facts

    async def run(self, *, max_steps: int | None = None, monitor: bool = True) -> ExecutiveResult:
        """Start perception and the strategist, run the executive to a terminal status, stop both."""
        self.pump.install()
        self.pump.start()
        await self.pump.refresh()
        if self.scheduler is not None:
            self.scheduler.start()
        try:
            return await self.executive.run(max_steps=max_steps, monitor=monitor)
        finally:
            if self.scheduler is not None:
                try:
                    await self.scheduler.stop()
                except Exception:  # noqa: BLE001 - shutdown must finish
                    log.exception("strategist scheduler stop failed")
            await self.pump.stop()
            try:
                await self.bus.drain()
            except Exception:  # noqa: BLE001
                log.exception("bus drain failed")

    def llm_usage(self) -> tuple[Any, ...]:
        """``AttemptRecord.llm`` rows: the strategist's meter, then the LLM arbiter's."""
        rows: list[Any] = []
        for meter in (getattr(self.strategist, "usage", None), self.arbiter_usage):
            snap = getattr(meter, "snapshot", None)
            if callable(snap):
                rows.extend(snap())
        return tuple(rows)


def _lang(settings: Settings) -> Mapping[str, str] | None:
    """The client's en_us table when the jar is configured (chat lang-key resolution), else None."""
    if settings.paths.client_jar_path is None:
        return None
    try:
        from rsg.core.assets import JarAssetSource

        return JarAssetSource(settings.paths.client_jar_path).lang()
    except Exception as exc:  # noqa: BLE001 - chat falls back to key-tagged lines only
        log.warning("client jar language table unavailable: %r", exc)
        return None


@untested("loading a TorchScript policy needs the converted weights and torch; only the NOT_CONFIGURED path is tested")
def _client_profile(settings: Settings, body: Any) -> Any:
    """The run's client profile as the motor sees it. A simulated body renders with its own
    world's FOV (``SimWorld.config.fov``; the campaign scenarios are built at 70), so the profile
    follows it there: pixel -> angle conversions must use the FOV actually rendered."""
    cfg = getattr(getattr(body, "world", None), "config", None)
    fov = getattr(cfg, "fov", None)
    if isinstance(fov, (int, float)) and int(round(fov)) != settings.client.fov_normal:
        return settings.client.model_copy(update={"fov_normal": int(round(fov))})
    return settings.client


def _fov_state() -> Any:
    from rsg.motor.fov import FovState

    return FovState()


def _load_policy(policy: Any) -> None:
    policy.load()


def build_motor_policy(settings: Settings, ruleset: Ruleset, bus: EventBus) -> Any:
    """The Track B learned policy for a realtime run, or ``None`` (pause tier, or not configured).

    ``models.policy_weights_path`` decides: unset, missing, or unloadable (no torch, not a
    TorchScript export) publishes ``NotConfiguredEncountered(component="motor.policy")`` with
    what to set and returns ``None``, so ``motor.policy_run`` is simply not registered.

    Pause tier: ``None``, except for the experimental native VPT/STEVE-1 backend
    (``models.policy_weights_path`` = a ``.weights`` file or ``models/policy_vpt.yaml``), which is
    built with ``task_skills_only`` so only its pause-chunked task skills (``policy.chop_tree`` ...)
    are registered (rsg.policy_vpt.skills).
    """
    from rsg.motor.policy.vpt import COMPONENT, VptPolicy

    policy = VptPolicy(settings)
    if ruleset.timing_tier is not TimingTier.REALTIME:
        if policy.native is None:
            return None
        policy.task_skills_only = True
    rep = policy.availability()
    if rep.availability is Availability.NOT_CONFIGURED:
        bus.publish(NotConfiguredEncountered(component=COMPONENT, what_to_set=f"{rep.detail}; {rep.enable_hint}".strip("; ")))
        return None
    try:
        _load_policy(policy)
    except NotConfigured as exc:
        bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
        return None
    return policy


def build_upper_stack(
    *,
    settings: Settings,
    ruleset: Ruleset,
    clock: GameClock,
    bus: EventBus,
    body: ComposedBody,
    pause: PauseController,
    lock: BodyLock,
    knowledge: Any,
    latency: LatencyMonitor,
    config: StackConfig | None = None,
    registry: SkillRegistry | None = None,
    strategist: Any = None,
    motor_policy: Any = None,
    world_model_config: Any = None,
    checks: tuple[Callable[[Any], Any], ...] = (),
) -> UpperStack:
    """Wire the upper stack (see the module docstring).

    ``strategist``: an already built strategist (tests, the simulated campaign's scripted
    provider); ``None`` builds the configured one (``UnavailableStrategist`` without a key).
    ``registry``: a prepared skill registry; ``None`` registers every skill module.
    """
    from rsg.arbiter import build_arbiter
    from rsg.arbiter.factory import is_llm_kind
    from rsg.gates import GatedOptionGenerator, GateRegistry, StaticPhaseGuide
    from rsg.skills.endgame.memory import EndgameMemory
    from rsg.worldmodel import WorldModel

    cfg = config or StackConfig()
    facts = knowledge.facts
    not_configured: list[NotConfiguredEncountered] = []

    def on_nc(ev: Event) -> None:
        if isinstance(ev, NotConfiguredEncountered):
            not_configured.append(ev)

    bus.subscribe(on_nc, NotConfiguredEncountered)

    # -- skills ------------------------------------------------------------------------------------------------
    policy = motor_policy if ruleset.timing_tier is TimingTier.REALTIME else None
    reg = registry if registry is not None else build_skill_registry(policy=policy)
    integration = integration_problems(reg, knowledge.cards, knowledge.phases, extra_tag_exemptions=cfg.extra_tag_exemptions)
    if not integration.ok and cfg.strict_integration:
        raise IntegrationRefused(integration)

    # -- supervisor + world model ----------------------------------------------------------------------------------
    sched_ref: dict[str, Any] = {}

    def request_replan(trigger: Any, note: Any) -> None:
        """Supervisor -> scheduler. The supervisor's callback passes a plain reason string; the
        scheduler's context assembler takes ``TriggerNote`` objects only (a bare string failed
        every call's assembly with a ValidationError), so the runner adapts it here."""
        sched = sched_ref.get("scheduler")
        if sched is None:
            return
        if isinstance(note, str):
            from rsg.strategist.context import TriggerNote

            note = TriggerNote(kind=getattr(trigger, "value", str(trigger)), text=note[:300])
        sched.request(trigger, note)

    supervisor = Supervisor(
        ruleset,
        facts,
        bus,
        phase_table=knowledge.phases,
        predicates=default_registry(),
        config=cfg.supervisor,
        phase_routes={p.value: tuple(knowledge.cards.routes(p)) for p in knowledge.cards.phases()},
        skill_names=reg.names,
        request_replan=request_replan,
        **({"start_phase": cfg.start_phase} if cfg.start_phase is not None else {}),
    )
    wm_kwargs: dict[str, Any] = {"lang": _lang(settings)}
    if world_model_config is not None:
        wm_kwargs["config"] = world_model_config
    world_model = WorldModel(ruleset, clock, bus, facts, **wm_kwargs)
    supervisor.bind_world_model(world_model)
    hub = build_skill_extras_hub(bus, facts, registered=reg.names())

    def unconfigured(detail: str) -> None:
        from rsg.core.records import AttemptOutcome

        supervisor.set_terminal(AttemptOutcome.NOT_CONFIGURED, f"every perception channel is unavailable: {detail}"[:500])

    watch = UnavailablePerceptionWatch(bus, unconfigured, after=cfg.unavailable_captures, min_s=cfg.unavailable_min_s)
    from rsg.vision_advisor.frames import GameFrameKeeper
    from rsg.llm.limits import UsageLimitLatch

    frame_keeper = GameFrameKeeper(body)
    limit_latch = UsageLimitLatch(bus.publish)
    pump = PerceptionPump(
        body,
        world_model,
        hub,
        mode=cfg.pump_mode,
        latency=latency,
        checks=(*checks, watch, frame_keeper),
        cycle_ticks=cfg.cycle_ticks if cfg.pump_mode == "pull" else 0,
        idle=lambda: lock.current() is None,
    )

    _wire_sleep_clock(bus, clock)

    # -- gates and options ------------------------------------------------------------------------------------------
    gates = GateRegistry(facts, supervisor.predicates, bus=bus, risk_policy=lambda: supervisor.policy_in_force)
    cards = knowledge.cards
    guide = StaticPhaseGuide.from_cards([cards.card(p) for p in cards.phases()], routes=cards.all_routes())
    options = GatedOptionGenerator(gates, bus, guide=guide, predicates=supervisor.predicates, capabilities=body.capabilities)

    # -- arbiters ------------------------------------------------------------------------------------------------
    def risk() -> Any:
        return supervisor.policy_in_force

    common: dict[str, Any] = {"registry": reg, "facts": facts, "monitor": latency, "risk_policy": risk}
    coded = build_arbiter("coded", settings, ruleset, bus, **common)
    kind = cfg.arbiter_kind if cfg.arbiter_kind is not None else settings.models.arbiter
    arbiter: Any = coded
    arbiter_usage: Any = None
    if kind != "coded" and cfg.arbiter_factory is None:
        try:
            extra: dict[str, Any] = {}
            if kind == "random" and cfg.arbiter_seed is not None:
                extra["seed"] = cfg.arbiter_seed
            if is_llm_kind(kind):
                from rsg.llm.usage import UsageMeter

                arbiter_usage = UsageMeter()
                extra["phase_card"] = lambda phase: cards.card(phase) if phase in cards else None
                extra["usage_meter"] = arbiter_usage
                extra["frame_source"] = frame_keeper.latest
                extra["spotter"] = lambda: context_extras.get("vision_spotter")  # installed by the vision module (may come later)
                extra["limit_latch"] = limit_latch
                if cfg.arbiter_llm_client is not None:
                    extra["llm_client"] = cfg.arbiter_llm_client
            arbiter = build_arbiter(kind, settings, ruleset, bus, **common, **extra)
        except (NotConfigured, PrivilegedChannelForbidden) as exc:
            # the factory already published NotConfiguredEncountered / ArbiterUnavailable
            log.warning("arbiter %s unavailable, the coded scheduler decides: %s", kind, exc)
            arbiter = coded
            arbiter_usage = None

    # -- strategist -------------------------------------------------------------------------------------------------
    strat: Any = None
    if cfg.knowledge_mode == "large_static_kb":
        exc = NotConfigured("strategist.large_static_kb", "the context assembler has no large-static-KB mode; use knowledge_mode none or phase_cards")
        bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
        raise exc
    if cfg.knowledge_mode == "phase_cards":
        if strategist is None:
            from rsg.strategist import build_strategist

            strategist = build_strategist(settings, ruleset, bus, knowledge=knowledge)
        strat = GoalCheckedStrategist(strategist, supervisor)

    from rsg.skills.overworld.kit import OverworldMemory

    context_extras: dict[str, Any] = {
        "endgame_memory": EndgameMemory(),
        "overworld_memory": OverworldMemory(),
        "latency": latency,
        "vision": settings.vision,  # the vision spotter's settings (enabled, model, max calls per decision, frame width)
        "frame_keeper": frame_keeper,
        "usage_limit": limit_latch,
        "client_profile": _client_profile(settings, body),  # rsg.motor.fov: the FOVs, window size and options of this run
        "fov_state": _fov_state(),  # one per run: what set_fov left in force, shared by every skill call
    }
    if wm_kwargs["lang"] is not None:
        context_extras["lang"] = wm_kwargs["lang"]
    if "vision_spotter" not in context_extras:
        # the Claude vision spotter (rsg.vision_advisor): skills ask it first and fall back to
        # their scripted finders; the skill picker shows its latest targets. Never raises: an
        # unbuildable provider gives a disabled advisor (and SimBody has no frames to show it).
        from rsg.vision_advisor import install_vision

        install_vision(context_extras, settings=settings, ruleset=ruleset, body=body, publish=bus.publish, latch=limit_latch)
    quick = getattr(body, "quick_views", None)
    if callable(quick) and "quick_views" not in context_extras and os.environ.get("RSG_QUICK_VIEWS", "1") != "0":
        # instant multi-view sweeps (rsg.motor.sweep): one exact turn + one frame per view through
        # the practice mod, perception afterwards; only for mod input + mod frames (else None)
        port = quick()
        if port is not None:
            context_extras["quick_views"] = port
    executive = RunnerExecutive(
        supervisor,
        clock=clock,
        pause=pause,
        lock=lock,
        views=pump,
        skills=reg,
        options=options,
        arbiter=arbiter,
        fallback_arbiter=coded,
        inventory=world_model.inventory,
        coords=world_model.coords,
        facts=facts,
        bus=bus,
        on_outcome=world_model.ingest_outcome,
        context_extras=context_extras,
    )

    factory_hook: Any = None
    if cfg.arbiter_factory is not None:
        parts = {
            "settings": settings, "ruleset": ruleset, "clock": clock, "bus": bus, "body": body, "pause": pause, "lock": lock,
            "knowledge": knowledge, "facts": facts, "latency": latency, "registry": reg, "supervisor": supervisor,
            "world_model": world_model, "gates": gates, "options": options, "coded": coded, "executive": executive,
            "context_extras": context_extras, "limit_latch": limit_latch, "frame_keeper": frame_keeper,
        }
        try:
            built = cfg.arbiter_factory(parts)
            arbiter = built
            executive.arbiter = built
            factory_hook = getattr(built, "before_cycle", None)
        except (NotConfigured, PrivilegedChannelForbidden) as exc:
            bus.publish(NotConfiguredEncountered(component="arbiter.factory", what_to_set=str(exc)[:300]))
            log.warning("arbiter factory unavailable, the coded scheduler decides: %s", exc)

    scheduler = None
    if strat is not None:
        from rsg.strategist import StrategistState, build_strategist_loop

        def state() -> StrategistState:
            view = world_model.latest()
            dim = view.dimension.value_or_none()
            fields = dict(supervisor.strategist_state(view))
            for key in ("deadlines", "deadline_remaining"):  # a deadline without a number yet (None) is not a clock reading
                if isinstance(fields.get(key), dict):
                    fields[key] = {k: v for k, v in fields[key].items() if v is not None}
            return StrategistState(
                **fields,
                view_seq=view.seq,
                dimension=dim.value if dim is not None else None,
                run_index=cfg.run_index,
            )

        def game_text() -> list[Any]:
            lines = world_model.latest().chat.value_or_none() or ()
            return [ln.text for ln in lines]

        # never a raw pause.think: the think pause waits for the running cycle (see the module doc)
        think = (lambda: executive.think_between_cycles(PauseReason.THINK_STRATEGIST)) if ruleset.timing_tier is TimingTier.PAUSE else None
        scheduler = build_strategist_loop(
            strat,
            settings,
            ruleset,
            bus,
            knowledge=knowledge,
            state=state,
            digest=world_model.digest,
            on_directive=supervisor.directives.submit,
            options=lambda: executive.last_option_set,
            game_text=game_text,
            think=think,
            monitor=latency,
            config=cfg.scheduler,
            stamp=clock.stamp,
            run_index=cfg.run_index,
            record_lessons=cfg.record_lessons,
            limit_latch=limit_latch,
        )
        sched_ref["scheduler"] = scheduler
        if ruleset.timing_tier is TimingTier.PAUSE:
            executive.set_before_cycle(scheduler.process_due)  # think between cycles, world paused
    if factory_hook is not None and ruleset.timing_tier is TimingTier.PAUSE:
        if scheduler is not None:
            sched_hook = scheduler.process_due

            async def chained() -> None:
                await sched_hook()
                await factory_hook()

            executive.set_before_cycle(chained)
        else:
            executive.set_before_cycle(factory_hook)

    return UpperStack(
        settings=settings,
        ruleset=ruleset,
        clock=clock,
        bus=bus,
        body=body,
        pause=pause,
        lock=lock,
        knowledge=knowledge,
        latency=latency,
        registry=reg,
        integration=integration,
        supervisor=supervisor,
        world_model=world_model,
        hub=hub,
        pump=pump,
        gates=gates,
        options=options,
        arbiter=arbiter,
        coded=coded,
        strategist=strat,
        scheduler=scheduler,
        executive=executive,
        context_extras=context_extras,
        not_configured=not_configured,
        arbiter_usage=arbiter_usage,
        limit_latch=limit_latch,
        frame_keeper=frame_keeper,
    )


def _wire_sleep_clock(bus: EventBus, clock: GameClock) -> None:
    """The GameClock owner resets the day time when a bed click slept through the night
    (``survival.bed_clicked`` with ``slept=True``; the skill no longer writes the clock)."""
    try:
        from rsg.skills.survival.events import BedClicked
    except ImportError:  # pragma: no cover - the survival module is part of every run
        return

    def on_bed(ev: Event) -> None:
        if isinstance(ev, BedClicked) and ev.slept:
            clock.on_slept()

    bus.subscribe(on_bed, BedClicked)
