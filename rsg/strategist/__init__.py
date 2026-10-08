"""rsg.strategist (M18): the asynchronous frontier-model strategist (layer 4).

* :mod:`.protocol` - the fixed PROTOCOL block (priorities in our own words; lint-clean).
* :mod:`.context` - :class:`ContextAssembler`: ~5K tokens in ``CONTEXT_ORDER``, goal and next
  milestone restated every call, at most 3 knowledge modules / 3 lessons, rolling summary,
  game text only inside quoted data blocks.
* :mod:`.parse` - the Directive wire schema and strict parsing (rejected and counted, never
  repaired).
* :mod:`.tools` - the M02 calculators and the M01 ``knowledge_plan`` tool for the model.
* :mod:`.strategist` - :class:`LlmStrategist` (Anthropic / OpenAI / Claude Code client behind it) and the
  fail-closed :class:`UnavailableStrategist`.
* :mod:`.scheduler` - :class:`StrategistScheduler`: event / deadline / periodic triggers,
  call budget, pause-tier think pauses, stale drop.
* :mod:`.lessons` - :class:`RunLessonRecorder`: run-loop lesson *candidates* only.

``build_strategist(settings, ruleset, bus)`` is the runner's factory
(``rsg.core.registry.STRATEGIST_FACTORY``); ``build_strategist_loop(...)`` wires the scheduler.
The strategist never imports the worldmodel, the supervisor, the runner or a body: state,
options, game text and the directive sink are injected callables.

**Status (2026-10-08, docs/ARCHITECTURE.md 0.2).** Part of the **legacy comparison arm** (``--arbiter llm`` with
``knowledge_mode: phase_cards``) and of the ``scripted_llm`` arm of ``tests/integration``; the Commander / Direct /
Direct v2 policies do not run it. Kept, not extended: deletion is deferred (docs/CLEANUP_PLAN.md D-2; blast radius in
docs/DEBT.md 2026-10-08 [cleanup]).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.gates import OptionSet
from rsg.core.knowledge import FactBase, load_phase_table
from rsg.core.latency import LatencyMonitor
from rsg.core.observation import GameText
from rsg.core.ruleset import Ruleset
from rsg.core.stamp import Stamp
from rsg.calculators.tools import CalculatorToolbox
from rsg.knowledge import GoalGraph, KnowledgeBase, load_fact_base
from rsg.llm.anthropic_client import AnthropicClient, AnthropicClientConfig
from rsg.llm.base import LlmClient
from rsg.llm.claude_code_client import ClaudeCodeClient
from rsg.llm.openai_client import OpenAIClient, OpenAIClientConfig
from rsg.llm.usage import UsageMeter

from .context import AssembledContext, ContextAssembler, ContextConfig, ContextInputs, TriggerNote, note_for_event
from .events import StrategistContextAssembled, StrategistOutputRejected, StrategistToolCalled
from .lessons import RunLessonRecorder
from .parse import DIRECTIVE_OUTPUT_SCHEMA, LessonNote, ParseContext, ParseResult, RejectReason, parse_directive
from .protocol import PROTOCOL_TEXT, PROTOCOL_VERSION, lint_protocol, protocol_hash
from .scheduler import CallRecord, DirectiveSink, SchedulerConfig, StrategistScheduler, StrategistState, ThinkHook
from .strategist import ConsultOutcome, LlmStrategist, StrategistStats, UnavailableStrategist
from .tools import StrategistToolbox, inventory_from_digest

COMPONENT = "strategist"


def build_client(
    settings: Settings,
    ruleset: Ruleset,
    *,
    env: Mapping[str, str] | None = None,
    http_client: Any = None,
    anthropic_config: AnthropicClientConfig | None = None,
    openai_config: OpenAIClientConfig | None = None,
    claude_code_options: Mapping[str, Any] | None = None,
) -> LlmClient:
    """The configured provider client; NotConfigured when its model id, key or login is missing.

    ``claude_code_options`` are extra keyword arguments for ``ClaudeCodeClient.from_settings``
    (tests inject a fake SDK query and auth probe through it)."""
    provider = settings.models.strategist_provider
    if provider == "anthropic":
        return AnthropicClient.from_settings(settings, ruleset, env=env, http_client=http_client, config=anthropic_config)
    if provider == "openai":
        return OpenAIClient.from_settings(settings, ruleset, env=env, http_client=http_client, config=openai_config)
    if provider == "claude_code":
        return ClaudeCodeClient.from_settings(settings, ruleset, **dict(claude_code_options or {}))
    raise NotConfigured(COMPONENT, "set models.strategist_provider to anthropic, openai or claude_code", config_key="models.strategist_provider")


def build_strategist(
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus | None = None,
    *,
    knowledge: KnowledgeBase | None = None,
    facts: FactBase | None = None,
    env: Mapping[str, str] | None = None,
    http_client: Any = None,
    usage: UsageMeter | None = None,
    anthropic_config: AnthropicClientConfig | None = None,
    openai_config: OpenAIClientConfig | None = None,
    claude_code_options: Mapping[str, Any] | None = None,
    tool_names: Sequence[str] | None = None,
    max_tool_rounds: int = 4,
    max_tool_calls: int = 8,
    strict: bool = False,
) -> LlmStrategist | UnavailableStrategist:
    """Build the strategist named by ``models.strategist_provider``.

    Without a usable provider (no key, no Astra model id, provider ``none``) this returns an
    :class:`UnavailableStrategist` that answers UNAVAILABLE and publishes
    ``NotConfiguredEncountered`` once; the supervisor then runs deadlines and scripted
    fallbacks alone. ``strict=True`` raises the ``NotConfigured`` instead (after publishing).
    A process role without the ``LLM_API`` grant raises ``PrivilegedChannelForbidden``.
    """
    try:
        client = build_client(
            settings,
            ruleset,
            env=env,
            http_client=http_client,
            anthropic_config=anthropic_config,
            openai_config=openai_config,
            claude_code_options=claude_code_options,
        )
    except NotConfigured as exc:
        if strict:
            if bus is not None:
                bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
            raise
        return UnavailableStrategist(exc.component, exc.what_to_set, bus=bus, detail=str(exc))
    fb = knowledge.facts if knowledge is not None else (facts if facts is not None else load_fact_base(settings))
    graph = knowledge.graph if knowledge is not None else GoalGraph(fb)
    toolbox = StrategistToolbox(CalculatorToolbox.from_settings(settings, fb), graph, names=tool_names, bus=bus)
    return LlmStrategist(
        client,
        toolbox=toolbox,
        bus=bus,
        usage=usage,
        max_tool_rounds=max_tool_rounds,
        max_tool_calls=max_tool_calls,
        phase_table=knowledge.phases if knowledge is not None else load_phase_table(),
        known_routes=knowledge.retriever.cards.all_routes().keys() if knowledge is not None else None,
    )


def build_strategist_loop(
    strategist: LlmStrategist | UnavailableStrategist,
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus,
    *,
    knowledge: KnowledgeBase | None,
    state: Callable[[], StrategistState],
    digest: Callable[[], Mapping[str, Any] | str | None],
    on_directive: DirectiveSink,
    options: Callable[[], OptionSet | None] | None = None,
    game_text: Callable[[], Sequence[GameText]] | None = None,
    think: ThinkHook | None = None,
    monitor: LatencyMonitor | None = None,
    config: SchedulerConfig | None = None,
    context_config: ContextConfig | None = None,
    stamp: Callable[[], Stamp] | None = None,
    run_index: int | None = None,
    record_lessons: bool = True,
    limit_latch: Any = None,
) -> StrategistScheduler:
    """Wire the assembler, the lesson recorder and the scheduler onto the run's bus (not started).

    Without ``knowledge`` the frozen core phase table still validates deadlines and milestones;
    route objectives are then rejected (no route cards to check them against). Without
    ``config`` the cadence comes from ``models.strategist_cadence``
    (:meth:`SchedulerConfig.from_settings`). ``limit_latch``: the attempt's shared
    :class:`rsg.llm.limits.UsageLimitLatch`.
    """
    assembler = ContextAssembler(
        knowledge.retriever if knowledge is not None else None,
        knowledge.phases if knowledge is not None else load_phase_table(),
        config=context_config,
    )
    lessons = None
    if record_lessons:
        lessons = RunLessonRecorder.from_settings(settings, ruleset, bus=bus, run_index=run_index)
        lessons.attach(bus)
    scheduler = StrategistScheduler(
        strategist,
        assembler,
        state=state,
        digest=digest,
        on_directive=on_directive,
        options=options,
        game_text=game_text,
        think=think,
        tier=ruleset.timing_tier,
        bus=bus,
        config=config if config is not None else SchedulerConfig.from_settings(settings),
        monitor=monitor,
        lessons=lessons,
        stamp=stamp,
        run_id=ruleset.run_id,
        limit_latch=limit_latch,
    )
    scheduler.attach(bus)
    return scheduler


__all__ = [
    "DIRECTIVE_OUTPUT_SCHEMA",
    "PROTOCOL_TEXT",
    "PROTOCOL_VERSION",
    "AssembledContext",
    "CallRecord",
    "ConsultOutcome",
    "ContextAssembler",
    "ContextConfig",
    "ContextInputs",
    "LessonNote",
    "LlmStrategist",
    "ParseContext",
    "ParseResult",
    "RejectReason",
    "RunLessonRecorder",
    "SchedulerConfig",
    "StrategistContextAssembled",
    "StrategistOutputRejected",
    "StrategistScheduler",
    "StrategistState",
    "StrategistStats",
    "StrategistToolCalled",
    "StrategistToolbox",
    "TriggerNote",
    "UnavailableStrategist",
    "build_client",
    "build_strategist",
    "build_strategist_loop",
    "inventory_from_digest",
    "lint_protocol",
    "note_for_event",
    "parse_directive",
    "protocol_hash",
]
