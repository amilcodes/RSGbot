"""One run, end to end: settings -> ruleset -> guards -> body -> upper stack -> records.

:func:`run_agent` is what ``rsg run`` executes (docs/MODULES.md M22, ARCHITECTURE.md
sections 3, 4, 7 and 8):

1. **Ruleset.** ``--mode ruleset|rehearsal|offline`` x ``--tier pause|realtime`` gives
   ``RULESET_PAUSE/REALTIME`` (AGENT), ``REHEARSAL`` (AGENT) or ``OFFLINE_SIM`` (AGENT).
   The body policy is checked first: a ruleset run accepts only ``--body pixel``
   (:func:`check_cli_body_policy`, then ``rsg.core.registry.check_body_allowed``), always
   installs the process guards and always runs the evaluator (:func:`check_run_options`).
   These refusals raise ``RulesetViolation`` before any directory is created.
2. **Preflight** (ruleset runs): the game directory is required, the practice-mod scan runs
   in a child process, the ruleset sentinel is created (child process).
3. **Guards.** ``install_ruleset`` + ``install_process_guards`` (game directory forbidden, the
   client jar allow-listed). From here on the process cannot import privileged modules.
4. **Knowledge and skills.** The KnowledgeBase, the Track B policy (realtime tier only,
   :func:`rsg.runner.stack.build_motor_policy`) and the skill registry with its integration
   report.
5. **Evaluator** (ruleset runs): ``python -m rsg.eval during`` as a separate OS process; a
   spawn failure or an immediate exit refuses the start (NOT_CONFIGURED when it said so).
6. **Manifest and RULESET.md**, written before the first tick (notes: evaluator status, the
   gate tags no skill declares, known cross-module gaps).
7. **Body** through ``rsg.core.registry.body_factory`` (lazy import), then the clock starts;
   ``PauseController`` (V20 decides F3+Esc) and, for a pause-tier ruleset run, its startup
   self-test plus the PixelBody self-test must pass.
8. **Upper stack** (:func:`rsg.runner.stack.build_upper_stack`) and the executive loop.
9. **Termination, always** (also on Ctrl-C / task cancellation, shielded from a second
   cancel): the body is stopped first (every key released), ``RunEnded``, the evaluator stop,
   the sentinel removal, the attempt record (deaths, splits, LLM usage, pause accounting,
   NotConfigured components, evaluator problems), the post-run verification (skipped when
   interrupted), then the cancellation is re-raised.

A ``RulesetViolation`` before the first decision cycle is a refused start (exit 2, never an
attempt result); one raised during play is recorded as a ruleset violation during the run
(exit 1). The practice mod's announcement seen mid-run halts the executive at once
(``RunnerExecutive.halt``: the body preempted at OPERATOR priority).

Nothing is ever fabricated: an unconfigured dependency ends the run NOT_CONFIGURED with the
components named, and a refused start is recorded as such, never as an attempt result.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import ComposedBody
from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock, PauseController
from rsg.core.config import PROJECT_ROOT, Settings
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.events import EventBus, JsonlSink, MemorySink, NotConfiguredEncountered, OperatorKill, RunEnded, RunStarted
from rsg.core.knowledge import FactNotFound, FactStatus
from rsg.core.latency import LatencyMonitor
from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest, source_tree_hash
from rsg.core.registry import BODY_FACTORIES, body_factory, check_body_allowed
from rsg.core.ruleset import Channel, ProcessRole, ResetRegime, Ruleset, RunMode, TimingTier

from .evaluator import EvaluatorProcess, postrun_command, run_postrun
from .manifest import RunDirectory, build_attempt_record, build_manifest, declaration
from .preflight import PracticeAnnouncementWatch, RulesetSentinel, install_guards, practice_preflight, require_game_dir
from .registry import build_skill_registry, integration_problems
from .stack import IntegrationRefused, KnowledgeMode, StackConfig, UpperStack, build_motor_policy, build_upper_stack

log = logging.getLogger(__name__)
T = TypeVar("T")

__all__ = [
    "EXIT_COMPLETED",
    "EXIT_ENDED",
    "EXIT_NOT_CONFIGURED",
    "EXIT_REFUSED",
    "EXIT_UNVERIFIED",
    "RunMode_",
    "RunOptions",
    "RunResult",
    "check_cli_body_policy",
    "check_run_options",
    "exit_code_for",
    "resolve_ruleset",
    "run_agent",
]

EXIT_COMPLETED = 0
EXIT_ENDED = 1
EXIT_REFUSED = 2
EXIT_UNVERIFIED = 3  # a COMPLETED ruleset run whose post-run verdict is not "verified"
EXIT_NOT_CONFIGURED = 4

RunMode_ = Literal["ruleset", "rehearsal", "offline"]
BodyKind_ = Literal["pixel", "state", "sim", "hybrid"]
V20_FACT = "validation.pause_frame_f3esc"
SIM_CYCLE_TICKS = 5
"""World ticks per decision cycle for the stepped SimBody (the wall time a client keeps
running while the coded scheduler decides; see rsg.runner.perception)."""
EVALUATOR_GRACE_S = 0.5
"""How long after spawning the during-run evaluator the runner checks it is still alive."""
PRACTICE_VIOLATION = "ruleset violation: practice mod present"


class RunOptions(BaseModel):
    """What ``rsg run`` was asked to do."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier: TimingTier = TimingTier.PAUSE
    mode: RunMode_ = "ruleset"
    body: BodyKind_ = "pixel"
    run_id: str | None = None
    reset_regime: ResetRegime | None = None
    scenario: str | None = None  # SimBody only: a scenario reference ("fresh_spawn:3")
    arbiter: str | None = None
    knowledge_mode: KnowledgeMode = "phase_cards"
    max_steps: int | None = Field(None, ge=1)
    campaign_id: str | None = None
    attempt_index: int | None = None
    evaluator: bool = True
    world_dir: Path | None = None  # post-run only: the world to verify (the agent never resolves it)
    pixel_channels: tuple[str, ...] = ()  # hybrid ladder: channels read from the mirror client
    install_guards: bool = True  # False only for in-process tests of non-ruleset runs (enforced)


@dataclass
class RunResult:
    run_id: str
    run_dir: Path
    outcome: AttemptOutcome
    attempt: AttemptRecord
    manifest: RunManifest | None
    detail: str = ""
    refused: bool = False
    evaluator_exit: int | None = None
    postrun: tuple[int | None, str] | None = None
    stack: UpperStack | None = field(default=None, repr=False)


def check_cli_body_policy(mode: RunMode_, body: BodyKind_) -> None:
    """The CLI rule: a ruleset run is played by the PixelBody only (ARCHITECTURE.md section 4)."""
    if body not in BODY_FACTORIES:
        raise ValueError(f"unknown body {body!r}")
    if mode == "ruleset" and body != "pixel":
        raise RulesetViolation(f"--body {body} is refused with a ruleset run: only the PixelBody plays under the declared ruleset")


def check_run_options(options: RunOptions, ruleset: Ruleset) -> None:
    """A ruleset run always installs the process guards and always runs the evaluator."""
    if not ruleset.mode.is_ruleset:
        return
    if not options.install_guards:
        raise RulesetViolation("a ruleset run always installs the process guards (install_guards=False is for in-process tests of offline runs)")
    if not options.evaluator:
        raise RulesetViolation("a ruleset run needs the during-run evaluator (--no-evaluator is for rehearsal and offline runs)")


def resolve_ruleset(options: RunOptions, settings: Settings) -> Ruleset:
    """The process ruleset for these options (AGENT role)."""
    run_id = options.run_id or f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    tier = options.tier
    if options.mode == "ruleset":
        cap = settings.run.igt_cap_minutes_pause if tier is TimingTier.PAUSE else settings.run.igt_cap_minutes_realtime
        return Ruleset.ruleset_run(
            tier,
            run_id=run_id,
            reset_regime=options.reset_regime or settings.run.reset_regime,
            calculator_mode=settings.run.calculator_mode,
            igt_cap_minutes=cap,
        )
    mode = RunMode.REHEARSAL if options.mode == "rehearsal" else RunMode.OFFLINE_SIM
    return Ruleset.for_mode(mode, ProcessRole.AGENT, tier=tier, run_id=run_id)


def exit_code_for(result: RunResult) -> int:
    """0 completed (and verified, for a ruleset run), 1 ended, 2 refused, 3 completed but not
    verified, 4 NOT_CONFIGURED."""
    if result.outcome is AttemptOutcome.COMPLETED:
        if result.postrun is not None and result.postrun[0] != 0:
            return EXIT_UNVERIFIED
        return EXIT_COMPLETED
    if result.outcome is AttemptOutcome.NOT_CONFIGURED:
        return EXIT_NOT_CONFIGURED
    if result.refused:
        return EXIT_REFUSED
    return EXIT_ENDED


def _v20_validated(facts: Any) -> bool:
    try:
        return facts.effective_status(V20_FACT) is FactStatus.VALIDATED
    except (FactNotFound, AttributeError):
        return False


def _model_ids(settings: Settings, options: RunOptions, *, motor_policy: Any = None) -> dict[str, str]:
    m = settings.models
    out = {"arbiter": options.arbiter or m.arbiter, "strategist_provider": m.strategist_provider if options.knowledge_mode != "none" else "none"}
    if motor_policy is not None:
        out["motor_policy"] = f"{getattr(motor_policy, 'name', type(motor_policy).__name__)}:{getattr(motor_policy, 'weights_path', '')}"
    if out["strategist_provider"] == "anthropic":
        out["strategist"] = m.anthropic_model
    elif out["strategist_provider"] == "openai" and m.openai_model:
        out["strategist"] = m.openai_model
    elif out["strategist_provider"] == "claude_code":
        out["strategist"] = m.claude_code_model
    return out


async def _build_body(kind: BodyKind_, settings: Settings, ruleset: Ruleset, clock: GameClock, bus: EventBus, options: RunOptions, facts: Any, latency: LatencyMonitor) -> ComposedBody:
    """The body through the registry (the factory module is imported only now)."""
    factory = body_factory(kind, ruleset)
    if kind == "pixel":
        return factory(settings, ruleset, clock, bus, facts=facts, latency=latency)
    if kind == "sim":
        return factory(settings, ruleset, clock, bus, scenario=options.scenario)
    tokens = [ruleset.require(Channel.MINEFLAYER_STATE_LOS), ruleset.require(Channel.INPUT_PROTOCOL)]
    from rsg.bodies.state.ticks import BridgeTickSource  # rehearsal / teacher processes only

    ticks = BridgeTickSource()
    clock._tick_source = ticks  # type: ignore[attr-defined]  # workaround: core has no late tick-source binding (body_state CR 2)
    if kind == "state":
        return factory(settings, ruleset, clock, bus, *tokens, facts=facts, tick_source=ticks)
    tokens.append(ruleset.require(Channel.FRAME))
    return factory(settings, ruleset, clock, bus, options.pixel_channels, *tokens, facts=facts, tick_source=ticks)


def client_settings_preflight(settings: Settings, *, bus: EventBus | None = None) -> Any:
    """options.txt of the game directory against the run's client profile, in a child process
    (before the guards forbid the directory); refuses the run on a mismatch. A directory without
    options.txt (a client never started there) is reported, not refused: the options screens are
    verified through pixels in the self-test either way."""
    from rsg.core.events import RulesetViolationAttempt

    from .client_settings import options_preflight

    game_dir = require_game_dir(settings)
    res = options_preflight(game_dir, settings.client, refuse=False)
    if res.ok:
        return res
    if res.report.get("missing_file"):
        return res  # noted in the manifest by run_agent (no event: the run has not started yet)
    msg = f"client settings preflight: {res.summary()} (fix with: rsg settings apply --profile <name> --game-dir {game_dir}, game closed)"
    if bus is not None:
        bus.publish(RulesetViolationAttempt(detail=msg[:500]))
    raise RulesetViolation(msg)


async def _pixel_selftest(body: Any, settings: Settings, ruleset: Ruleset, pause: PauseController, bus: EventBus, facts: Any) -> dict[str, Any]:
    """The PixelBody world-stage self-test; a ruleset run refuses to start unless it passes.

    When the active profile has no calibrated aim gain on this machine (a new profile key), the
    self-test measures it from F3 deltas now (``rsg.runner.calibration_gate``) and stores it."""
    from rsg.bodies.pixel.aim import AimGainStore
    from rsg.bodies.pixel.selftest import PixelSelfTest, require_selftest_pass
    from rsg.perception.calibration.store import default_machine_id

    from .calibration_gate import calibration_status

    mid = default_machine_id()
    kw: dict[str, Any] = {}
    if calibration_status(settings, mid).needs_aim:
        kw.update(calibrate_aim=True, aim_store=AimGainStore.from_settings(settings, mid))
    report = await PixelSelfTest(body, settings, ruleset, pause=pause, publish=bus.publish, **kw).run("world")
    require_selftest_pass([report], ruleset, facts=facts)
    return report.model_dump(mode="json")


async def _shielded(fn: Callable[[], Awaitable[T]]) -> T:
    """Run ``fn`` to completion even if the calling task is cancelled meanwhile (the cleanup
    of a run must finish: keys released, sentinel removed, evaluator stopped, records written)."""
    task = asyncio.ensure_future(fn())
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                raise
            log.warning("run cleanup: a further cancellation was ignored until the cleanup finished")


async def run_agent(options: RunOptions, settings: Settings | None = None, *, bus_sinks: tuple[Any, ...] = ()) -> RunResult:
    """Run one attempt (see the module docstring). Never raises for a missing dependency; an
    interruption (task cancellation, Ctrl-C) is re-raised after the cleanup ran."""
    check_cli_body_policy(options.mode, options.body)
    settings = settings or Settings.load()
    ruleset = resolve_ruleset(options, settings)
    check_body_allowed(options.body, ruleset)
    check_run_options(options, ruleset)
    run_dir = RunDirectory.for_run(settings.paths.runs_dir, ruleset.run_id).create()
    bus = EventBus(run_id=ruleset.run_id)
    bus.add_sink(JsonlSink(run_dir.events))
    memory = MemorySink()
    bus.add_sink(memory)
    for s in bus_sinks:
        bus.add_sink(s)
    t_wall = time.monotonic()
    clock = GameClock()
    pause: PauseController | None = None
    body: ComposedBody | None = None
    stack: UpperStack | None = None
    manifest: RunManifest | None = None
    sentinel: RulesetSentinel | None = None
    evaluator: EvaluatorProcess | None = None
    source_hash = ""
    outcome = AttemptOutcome.CRASHED
    detail = ""
    refused = False
    interrupted: BaseException | None = None
    guards: dict[str, Any] = {}
    stop_reason: dict[str, str] = {}
    operator: Any = None  # operator pause coordinator (pixel body with real input only)
    client_pre: Any = None  # options.txt preflight result (ruleset runs)

    def operator_stop(detail_: str, *, violation: bool = False) -> None:
        """Operator kill or a ruleset violation seen mid-run: halt now (body preempted)."""
        stop_reason["detail"] = f"{PRACTICE_VIOLATION} ({detail_})" if violation else detail_
        if stack is not None:
            stack.supervisor.set_terminal(AttemptOutcome.ABORTED_OPERATOR, stop_reason["detail"][:500])
            halt = getattr(stack.executive, "halt", None)
            if callable(halt):
                halt(stop_reason["detail"])
            else:
                stack.executive.stop()

    try:
        source_hash = source_tree_hash(PROJECT_ROOT)
        if ruleset.mode.is_ruleset:
            practice_preflight(settings, bus=bus)
            client_pre = client_settings_preflight(settings, bus=bus)
            sentinel = RulesetSentinel(require_game_dir(settings), ruleset.run_id)
            sentinel.create()
        if options.install_guards:
            guards = install_guards(ruleset, settings)
        from rsg.knowledge import KnowledgeBase

        knowledge = KnowledgeBase.load(settings, ruleset=ruleset)
        latency = LatencyMonitor(settings.latency, publish=bus.publish)
        motor_policy = build_motor_policy(settings, ruleset, bus)
        registry = build_skill_registry(policy=motor_policy)
        integration = integration_problems(registry, knowledge.cards, knowledge.phases)
        notes = [integration.summary()]
        if client_pre is not None and not getattr(client_pre, "ok", True):
            notes.append(f"client settings: {client_pre.summary()} (verified through the options screens only)")
        if ruleset.mode.is_ruleset:
            evaluator = EvaluatorProcess.for_run(ruleset.run_id, ruleset.timing_tier, run_dir.root, regime=ruleset.reset_regime)
            if not evaluator.start():
                raise RulesetViolation(f"the during-run evaluator could not be started: {evaluator.error}; a ruleset run needs it")
            await asyncio.sleep(EVALUATOR_GRACE_S)
            early = evaluator.early_exit_error()
            if early is not None:
                raise early
            notes.append(f"evaluator: during-run child started ({' '.join(evaluator.command[1:4])})")
        else:
            notes.append(f"evaluator: none ({ruleset.mode.value} run)")
        manifest = build_manifest(
            ruleset,
            settings,
            body_kind=options.body,
            model_ids=_model_ids(settings, options, motor_policy=motor_policy),
            guards=guards,
            campaign_id=options.campaign_id,
            source_hash=source_hash,
            notes="; ".join(notes)[:2000],
        )
        run_dir.write_manifest(manifest)
        run_dir.write_declaration(declaration(ruleset, manifest))
        bus.publish(RunStarted(ruleset_hash=ruleset.ruleset_hash(), mode=ruleset.mode.value, body_kind=options.body))
        body = await _build_body(options.body, settings, ruleset, clock, bus, options, knowledge.facts, latency)
        await body.start()
        if not clock.started:
            clock.start()
        if options.body == "sim":
            from rsg.bodies.sim.actuator import align_clock

            align_clock(clock, body.world)  # type: ignore[attr-defined]
        pause = PauseController(
            ruleset,
            clock,
            body,
            preferred_variant=settings.run.preferred_pause_variant,
            pause_frame_validated=_v20_validated(knowledge.facts),
            publish=bus.publish,
        )
        lock = BodyLock(body, publish=bus.publish)
        bind = getattr(body, "bind_lock", None)
        if callable(bind):
            bind(lock)
        if ruleset.mode.is_ruleset and ruleset.timing_tier is TimingTier.PAUSE:
            st = await pause.self_test()
            if not st.get("ok"):
                raise RulesetViolation(f"pause self-test failed: {st.get('detail')}")
        if ruleset.mode.is_ruleset and options.body == "pixel":
            await _pixel_selftest(body, settings, ruleset, pause, bus, knowledge.facts)

        checks: tuple[Any, ...] = ()
        if ruleset.mode.is_ruleset:
            checks = (PracticeAnnouncementWatch(bus, lambda d: operator_stop(d, violation=True)),)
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
            motor_policy=motor_policy,
            config=StackConfig(
                arbiter_kind=options.arbiter,
                knowledge_mode=options.knowledge_mode,
                pump_mode="pull" if options.body == "sim" else "push",
                cycle_ticks=SIM_CYCLE_TICKS if options.body == "sim" else 0,
                run_index=options.attempt_index,
            ),
            checks=checks,
        )
        bus.subscribe(lambda ev: operator_stop(getattr(ev, "reason", "operator kill")), OperatorKill)
        if options.body == "pixel":
            # operator pause (Ctrl+Alt+Shift+P / rsg operator pause): no oracle here, so the world is
            # frozen by the in-game pause (only while the game is in front) and the gate keeps the run
            # from resuming it while paused; the resume waits for the game window to be frontmost
            from rsg.bodies.pixel.operator import maybe_coordinator

            operator = maybe_coordinator(body, agent_pause=pause, log_fn=lambda a, r="": log.warning("run %s: %s %s", ruleset.run_id, a, r), what=f"run {ruleset.run_id}")
            if operator is not None:
                operator.start()
        if evaluator is not None:
            early = evaluator.early_exit_error()
            if early is not None:
                raise early
        result = await stack.run(max_steps=options.max_steps)
        outcome = result.outcome or AttemptOutcome.ABORTED_OPERATOR
        detail = result.detail or ""
        if result.outcome is None:
            detail = f"stopped after {result.steps} steps without a terminal status" + (f" ({stop_reason['detail']})" if stop_reason else "")
    except NotConfigured as exc:
        bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
        outcome, detail = AttemptOutcome.NOT_CONFIGURED, str(exc)
    except (RulesetViolation, PrivilegedChannelForbidden, IntegrationRefused) as exc:
        if stack is None or stack.executive.steps == 0:
            outcome, detail, refused = AttemptOutcome.ABORTED_OPERATOR, f"start refused: {exc}", True
        else:
            # a guard tripped during play: a ruleset violation of the attempt, not a refused start
            log.error("run %s: ruleset violation during the run: %s", ruleset.run_id, exc)
            outcome, detail = AttemptOutcome.ABORTED_OPERATOR, f"ruleset violation during the run: {exc}"
    except (asyncio.CancelledError, KeyboardInterrupt, SystemExit) as exc:
        outcome, detail, interrupted = AttemptOutcome.ABORTED_OPERATOR, f"cancelled ({type(exc).__name__}); cleanup ran", exc
    except Exception as exc:  # noqa: BLE001 - a crash is recorded, never hidden
        log.exception("run %s crashed", ruleset.run_id)
        outcome, detail = AttemptOutcome.CRASHED, f"{type(exc).__name__}: {exc}"

    async def finish() -> RunResult:
        nonlocal detail
        # 1. the body first: every key and button released before anything slow happens
        if operator is not None:
            try:
                await operator.stop()
            except Exception:  # noqa: BLE001
                log.exception("operator pause coordinator stop failed")
        if stack is not None:
            wait_halted = getattr(stack.executive, "wait_halted", None)
            if callable(wait_halted):
                await wait_halted()
        if body is not None:
            try:
                await body.stop()
            except Exception:  # noqa: BLE001
                log.exception("body stop failed")
        terminal_phase = stack.supervisor.phase.value if stack is not None and stack.executive.steps > 0 else None
        bus.publish(RunEnded(outcome=outcome.value, terminal_phase=terminal_phase, detail=detail[:500]))
        # 2. the evaluator child and the sentinel (child processes; off the event loop)
        evaluator_exit: int | None = None
        notes = [detail] if detail else []
        if evaluator is not None:
            evaluator_exit = await asyncio.to_thread(evaluator.stop)
            note = evaluator.status_note()
            if note:
                log.warning("run %s: %s", ruleset.run_id, note)
                notes.append(note)
        if sentinel is not None:
            removed = await asyncio.to_thread(sentinel.remove)
            if not removed and sentinel.created:
                notes.append(f"ruleset sentinel was not removed: delete {sentinel.game_dir / 'rsg-ruleset-run.lock'} by hand")
        # 3. the attempt record
        nc = [f"{e.component}: {e.what_to_set}" for e in memory.of(NotConfiguredEncountered)]  # type: ignore[attr-defined]
        attempt = build_attempt_record(
            ruleset,
            outcome=outcome,
            source_hash=source_hash,
            clock=clock if stack is not None else None,
            accountant=pause.accountant if pause is not None else None,
            terminal_phase=terminal_phase,
            milestones=stack.supervisor.milestones.snapshot() if stack is not None else None,
            deaths=stack.supervisor.death_records() if stack is not None else (),
            llm=stack.llm_usage() if stack is not None else (),
            not_configured=nc,
            campaign_id=options.campaign_id,
            attempt_index=options.attempt_index,
            wall_clock_total_s=time.monotonic() - t_wall,
            notes="; ".join(notes)[:2000],
        )
        run_dir.write_attempt(attempt)
        # 4. the post-run verification (not after an interruption)
        postrun: tuple[int | None, str] | None = None
        if evaluator is not None and manifest is not None:
            if interrupted is None:
                cmd = postrun_command(ruleset.run_id, run_dir.root, options.world_dir, source_root=PROJECT_ROOT, config_hash=manifest.config_hash, declaration=run_dir.declaration)
                postrun = await asyncio.to_thread(run_postrun, cmd)
            else:
                postrun = (None, "postrun skipped: the run was interrupted")
        if evaluator is not None and evaluator.process is not None and outcome is AttemptOutcome.COMPLETED and postrun is not None and postrun[0] != 0:
            detail = f"{detail}; post-run verdict {postrun[1]}".strip("; ")
        bus.close()
        return RunResult(
            run_id=ruleset.run_id,
            run_dir=run_dir.root,
            outcome=outcome,
            attempt=attempt,
            manifest=manifest,
            detail=detail,
            refused=refused,
            evaluator_exit=evaluator_exit,
            postrun=postrun,
            stack=stack,
        )

    result = await _shielded(finish)
    if interrupted is not None:
        raise interrupted
    return result
