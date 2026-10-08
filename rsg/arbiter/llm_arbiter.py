"""LlmArbiter: a general LLM as the skill picker over the gated OptionSet (pause tier).

Legacy comparison arm since 2026-10-08 (``--arbiter llm``; not a live controller: see rsg/arbiter/__init__.py).

``models.arbiter: llm``. The arbiter asks a model from :mod:`rsg.llm` (any
:class:`~rsg.llm.base.LlmClient`: Anthropic, OpenAI, a Claude Code subscription provider, a
test double) to choose exactly one offered option. It is provider-agnostic: it builds a
plain :class:`~rsg.llm.base.LlmRequest` (system text, stable-first context blocks, a JSON
answer schema, no tools) and reads ``LlmResponse.text``.

One decision:

1. **Coded screen first** (:meth:`rsg.arbiter.coded.CodedScheduler.screen`): forced options
   and safety-rule picks (fire, creeper, low health, hunger) are taken by code with no model
   call; fights below the retreat threshold, options on failure cool-down and idle options
   leave the pool. The coded scheduler's own pick is computed as well: it is the reference
   for the cadence and the fallback.
2. **Eligibility.** ``motor.*`` / ``reflex.*`` options are never put to the model (RC-S11).
   No eligible option, or exactly one, means no model call (the coded pick is issued).
3. **Cadence** (``consult_on``): ``every`` decision; ``ambiguous`` when the coded pick came
   from a weak tier (``phase_default``) and the runner-up's generator score is within
   ``ambiguity_margin``; ``after_failure`` on the first discretionary decision after a call
   reported FAILED / UNVERIFIED / UNAVAILABLE; ``alarm`` on the first discretionary decision
   after an ``AlarmRaised`` or ``InvariantViolated`` event (or :meth:`LlmArbiter.note_alarm`).
   Without a trigger the coded pick is issued and the skip is logged.
4. **The prompt**, most stable first: system = the arbiter RULES text plus the answer
   protocol; GOAL; PHASE_CARD (the cache breakpoint); PHASE, MILESTONES, PLACES, DIRECTIVE,
   INVENTORY (the existing :class:`~rsg.arbiter.text_state.TextStateRenderer`); OPTIONS (only
   the eligible options, keyed ``a0..aN``, with summary, skill id, params and flags; offered
   information actions are labelled); RECENT; NOW; QUESTION (why the model is consulted,
   the coded default). Game text and planner text stay JSON-quoted data.
5. **Strict answer.** One JSON object ``{"choice": "aK", "rationale": "..."}`` (a fenced or
   prose-wrapped object is accepted, the choice never repaired). The choice must be one of
   the request's keys. An unparseable or invalid answer, a refusal or truncation, a provider
   error and a timeout (``timeout_s``) all fall back to the coded scheduler's pick
   (``tier=coded_fallback``); the bad answer is logged (``ArbiterInvalidAnswer`` for invalid /
   unparseable) and never executed.
6. **Decision log.** Every decision publishes :class:`LlmArbiterDecision`
   (``arbiter.llm_decision``): triggers, outcome, model, raw choice, chosen / coded / issued
   skill, the model's one-line rationale, latency and tokens. The last ``log_size`` records
   are kept in :attr:`LlmArbiter.decision_log`. Every model call also publishes a
   :class:`~rsg.llm.calllog.ModelCallRecord` (role ``arbiter``), the per-attempt reasoning log.
7. **Grounded in the screen.** With a ``frame_source`` (the runner's
   :class:`~rsg.vision_advisor.frames.GameFrameKeeper`) the request carries the current in-game
   frame, downscaled to ``vision.frame_width`` (``LlmRequest.images``), and a SPOTTER block with
   the vision spotter's latest targets, so the pick is grounded in what is on screen. A provider
   that refuses images is asked text-only from then on.
8. **Usage limits.** A plan usage limit (429) trips the attempt's shared
   :class:`~rsg.llm.limits.UsageLimitLatch`: this and every later decision of the attempt is the
   coded scheduler's (``usage_limit`` / ``skipped_usage_limit``); the model is never retried.

**Tier.** The arbiter is built for the pause tier, where the executive pauses the world
around every decision of a slow arbiter. In the realtime tier construction raises
``NotConfigured`` unless ``allow_realtime`` is set.

**Kind.** Core's :class:`~rsg.core.arbiter.ArbiterKind` has no ``llm`` value yet (core change
request 6 in docs/modules/arbiter.md). Until it does, decisions carry the slow
``jev_hosted`` kind (so the executive pauses for them) plus ``model_id`` and ``tier=llm``;
events use the label ``llm``.

**Information actions.** Neither ``OptionSet`` nor ``ArbiterDecision`` has an information-
action channel (core change request 7). Options the generator offers whose names match
``info_skills`` (``*.look_back``, ``*.check_six``, ``*.request_keyframe`` ...) are labelled as
information actions in the prompt; nothing else can be requested.
"""

import asyncio
import inspect
import json
import logging
import re
import time
from collections import deque
from enum import StrEnum
from typing import Any, Callable, ClassVar, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.arbiter import ArbiterKind, ArbiterStatus
from rsg.core.availability import Availability, HealthReport
from rsg.core.config import LlmArbiterSettings, Settings
from rsg.core.directive import Directive
from rsg.core.errors import NotConfigured
from rsg.core.events import AlarmRaised, Event, EventBus, InvariantViolated
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import FactBase, PhaseCard
from rsg.core.latency import LatencyMonitor
from rsg.core.outcome import Outcome
from rsg.core.ruleset import Channel, Ruleset, TimingTier
from rsg.core.worldview import WorldView
from rsg.llm.base import ContextBlock, LlmClient, LlmError, LlmImage, LlmRequest, LlmResponse, LlmTimeout, RoundUsage, StopKind, TokenUsage, no_tools
from rsg.llm.calllog import ModelCallRecord
from rsg.llm.limits import UsageLimitLatch, is_usage_limit

from .base import FAILURE_STATUSES, MOTOR_BASE_NAMESPACES, ArbiterInvalidAnswer, BaseArbiter, CallBuilder, DecisionDraft, matches_any, namespace_of, option_index, truncate
from .coded import CodedScheduler, CodedSchedulerConfig, CodedTier, Screened
from .text_state import TextStateRenderer
from .vision_input import IMAGE_RULE, FrameImageConfig, encode_frame, targets_text

log = logging.getLogger(__name__)

COMPONENT = "arbiter.llm"
ARBITER_LABEL = "llm"
ENABLE_HINT = (
    "select models.arbiter: llm; models.llm_arbiter.provider (default: models.strategist_provider) must build "
    "(anthropic needs ANTHROPIC_API_KEY; other providers via rsg.arbiter.register_llm_provider); pause tier, "
    "or models.llm_arbiter.allow_realtime: true"
)
LLM_ARBITER_KIND: ArbiterKind = getattr(ArbiterKind, "LLM", ArbiterKind.JEV_HOSTED)
"""``ArbiterKind.LLM`` once core adds it (change request 6); until then the slow hosted kind."""

INFO_SKILL_GLOBS: tuple[str, ...] = (
    "*.look_back",
    "*.check_six",
    "*.request_keyframe",
    "*.look_around",
    "*.look_around_*",
    "*.scan_surroundings",
)
"""Offered skills that only look or capture (labelled as information actions in the prompt)."""

ANSWER_PROTOCOL = (
    "You are consulted while the game world is paused. Answer with exactly one JSON object and nothing else: "
    '{"choice": "<one option key from OPTIONS, for example a0>", "rationale": "<one short sentence>"}. '
    "The choice must be one of the listed keys; you cannot add options, keys or parameters. "
    "An option marked as an information action only looks or captures; choose it only when you cannot choose well without that information. "
    "Any other answer is discarded and a coded scheduler decides instead."
)

LLM_QUESTION_INSTRUCTIONS = (
    "Choose the one offered skill to run now. Safety before speed: never trade the run for minutes. "
    "Follow the directive objective when it is offered; otherwise pick the option that best advances the next milestone "
    "within the phase card's procedure."
)

_FENCED = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class Cadence(StrEnum):
    """When the model is consulted (``models.llm_arbiter.consult_on``)."""

    EVERY = "every"
    AMBIGUOUS = "ambiguous"
    AFTER_FAILURE = "after_failure"
    ALARM = "alarm"


class ConsultOutcome(StrEnum):
    """What happened at one decision (the ``outcome`` of :class:`LlmArbiterDecision`)."""

    ACCEPTED = "accepted"  # the model's choice was validated and issued
    INVALID = "invalid"  # parsed, but the choice is not one of the request's keys
    UNPARSEABLE = "unparseable"  # no JSON object with a string "choice"
    REFUSED = "refused"  # the provider stopped without an answer (refusal, max tokens, tool limit, other)
    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"
    SKIPPED_SCREEN = "skipped_screen"  # forced / safety / no option: decided by the coded screen
    SKIPPED_NO_ELIGIBLE = "skipped_no_eligible"  # only motor-base options (or nothing resolvable) left
    SKIPPED_SINGLE = "skipped_single"
    SKIPPED_CADENCE = "skipped_cadence"
    SKIPPED_BACKOFF = "skipped_backoff"  # provider failing repeatedly: coded scheduler for a few decisions
    SKIPPED_REALTIME = "skipped_realtime"
    USAGE_LIMIT = "usage_limit"  # the provider reported the plan's usage limit: coded for the rest of the attempt
    SKIPPED_USAGE_LIMIT = "skipped_usage_limit"  # a usage limit was hit earlier in the attempt (any model role)


FALLBACK_OUTCOMES: frozenset[ConsultOutcome] = frozenset(
    {ConsultOutcome.INVALID, ConsultOutcome.UNPARSEABLE, ConsultOutcome.REFUSED, ConsultOutcome.TIMEOUT, ConsultOutcome.PROVIDER_ERROR, ConsultOutcome.USAGE_LIMIT}
)


class LlmArbiterDecision(Event):
    """Decision log of the LLM arbiter (one per decision, consulted or not)."""

    kind: ClassVar[str] = "arbiter.llm_decision"
    option_set_id: str | None = None
    view_seq: int = 0
    stage_epoch: int = 0
    phase: str | None = None
    consulted: bool = False
    outcome: str
    triggers: list[str] = Field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    answer: str | None = None  # the raw choice key, or the start of an unparseable answer
    chosen: str | None = None  # the skill the model chose (valid answers only)
    coded: str | None = None  # the coded scheduler's pick
    final: str | None = None  # the skill issued (None for NO_OPTION)
    rationale: str | None = None  # the model's one-line rationale
    detail: str = ""
    options: int = 0  # options put to the model
    latency_ms: float = 0.0
    tokens_in: int | None = None
    tokens_out: int | None = None
    cache_read_tokens: int | None = None
    images: int = 0  # frames attached to the request


class LlmArbiterConfig(BaseModel):
    """Arbiter knobs; :meth:`from_settings` maps ``models.llm_arbiter``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    consult_on: tuple[Cadence, ...] = (Cadence.EVERY,)
    timeout_s: float = Field(30.0, gt=0.0)
    ambiguity_margin: float = Field(0.5, ge=0.0)
    ambiguous_tiers: tuple[str, ...] = (CodedTier.PHASE_DEFAULT.value,)  # directive-driven coded picks are the planner's call
    allow_realtime: bool = False
    max_options: int = Field(24, ge=2, le=64)
    respect_forced: bool = True
    skip_single_option: bool = True
    refuse_namespaces: tuple[str, ...] = MOTOR_BASE_NAMESPACES
    info_skills: tuple[str, ...] = INFO_SKILL_GLOBS
    show_coded_pick: bool = True
    instructions: str = LLM_QUESTION_INSTRUCTIONS
    answer_protocol: str = ANSWER_PROTOCOL
    max_rationale_chars: int = Field(200, ge=20, le=400)
    phase_card_max_chars: int = Field(5000, ge=200)
    max_answer_chars: int = Field(4000, ge=100)  # longer answers are unparseable (never searched for a key)
    degraded_after_failures: int = Field(1, ge=1)
    backoff_after_failures: int = Field(3, ge=1)
    backoff_decisions: int = Field(5, ge=0)  # coded-only decisions after backoff_after_failures consecutive provider failures
    log_size: int = Field(256, ge=1)

    @classmethod
    def from_settings(cls, s: LlmArbiterSettings, **overrides: Any) -> "LlmArbiterConfig":
        base: dict[str, Any] = {
            "consult_on": tuple(Cadence(c) for c in s.consult_on),
            "timeout_s": s.timeout_s,
            "ambiguity_margin": s.ambiguity_margin,
            "allow_realtime": s.allow_realtime,
        }
        base.update(overrides)
        return cls(**base)


PhaseCardSource = Callable[[str | None], PhaseCard | str | None]
"""``phase -> card`` (the runner wires ``rsg.knowledge`` cards: ``lambda p: deck.card(p)``)."""


class AnswerUnparseable(ValueError):
    """The model's text holds no JSON object with a string ``choice``."""


def answer_schema(keys: Sequence[str]) -> dict[str, Any]:
    """JSON schema of the answer (structured outputs where the provider supports them)."""
    return {
        "type": "object",
        "properties": {
            "choice": {"type": "string", "enum": list(keys), "description": "the key of exactly one offered option"},
            "rationale": {"type": "string", "description": "one short sentence"},
        },
        "required": ["choice", "rationale"],
        "additionalProperties": False,
    }


def parse_answer(text: str) -> tuple[str, str | None]:
    """``(choice, rationale)`` from the model's text; raises :class:`AnswerUnparseable`.

    Accepts a bare JSON object, a fenced ```json block, or the outermost ``{...}`` of a
    prose-wrapped answer. The choice is returned stripped and otherwise unchanged (it is
    validated against the request's keys by the caller, never repaired).
    """
    t = (text or "").strip()
    candidates: list[str] = [t]
    m = _FENCED.search(t)
    if m:
        candidates.append(m.group(1))
    i, j = t.find("{"), t.rfind("}")
    if 0 <= i < j:
        candidates.append(t[i : j + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict) and isinstance(obj.get("choice"), str):
            r = obj.get("rationale")
            return obj["choice"].strip(), (r if isinstance(r, str) else None)
    raise AnswerUnparseable("no JSON object with a string 'choice'")


def one_line(text: str | None, limit: int) -> str | None:
    """First non-empty line, whitespace collapsed, truncated."""
    if not text:
        return None
    for line in text.splitlines():
        s = " ".join(line.split())
        if s:
            return truncate(s, limit)
    return None


# --- provider resolution ----------------------------------------------------------------------------------------------

LlmClientFactory = Callable[..., LlmClient]
"""``factory(settings, ruleset, *, env, model, effort) -> LlmClient``; raises NotConfigured when it cannot build."""

_REGISTERED: dict[str, LlmClientFactory] = {}


def register_llm_provider(name: str, factory: LlmClientFactory, *, replace: bool = False) -> None:
    """Make ``models.llm_arbiter.provider: <name>`` buildable (e.g. a Claude Code subscription client)."""
    key = name.strip().lower()
    if key in _REGISTERED and not replace and _REGISTERED[key] is not factory:
        raise ValueError(f"LLM provider {name!r} is already registered")
    _REGISTERED[key] = factory


def unregister_llm_provider(name: str) -> None:
    _REGISTERED.pop(name.strip().lower(), None)


def _anthropic_factory(settings: Settings, ruleset: Ruleset, *, env: Mapping[str, str] | None, model: str | None, effort: str | None) -> LlmClient:
    from rsg.llm.anthropic_client import AnthropicClient

    s = settings.model_copy(deep=True)
    if model:
        s.models.anthropic_model = model
    if effort:
        s.models.anthropic_effort = effort  # type: ignore[assignment]
    return AnthropicClient.from_settings(s, ruleset, env=env)


def _openai_factory(settings: Settings, ruleset: Ruleset, *, env: Mapping[str, str] | None, model: str | None, effort: str | None) -> LlmClient:
    from rsg.llm.openai_client import OpenAIClient

    s = settings.model_copy(deep=True)
    if model:
        s.models.openai_model = model
    return OpenAIClient.from_settings(s, ruleset, env=env)


def _claude_code_factory(settings: Settings, ruleset: Ruleset, *, env: Mapping[str, str] | None, model: str | None, effort: str | None) -> LlmClient:
    """Claude through the user's Claude Code login (subscription); NotConfigured without SDK, CLI or login."""
    from rsg.llm.claude_code_client import ClaudeCodeClient

    s = settings.model_copy(deep=True)
    if model:
        s.models.claude_code_model = model
    if effort:
        s.models.claude_code_effort = effort  # type: ignore[assignment]
    # One attempt bounded by the arbiter's own timeout: the coded scheduler is the retry.
    s.models.claude_code_timeout_s = min(float(s.models.claude_code_timeout_s), float(s.models.llm_arbiter.timeout_s))
    s.models.claude_code_max_retries = 0
    return ClaudeCodeClient.from_settings(s, ruleset)


_BUILTIN: dict[str, LlmClientFactory] = {"anthropic": _anthropic_factory, "openai": _openai_factory, "claude_code": _claude_code_factory}


def llm_provider_name(settings: Settings) -> str:
    """``models.llm_arbiter.provider`` or, unset, ``models.strategist_provider``."""
    return str(settings.models.llm_arbiter.provider or settings.models.strategist_provider).strip().lower()


def known_llm_providers() -> list[str]:
    return sorted(set(_BUILTIN) | set(_REGISTERED))


def resolve_llm_client(
    settings: Settings,
    ruleset: Ruleset,
    *,
    env: Mapping[str, str] | None = None,
    factory: LlmClientFactory | None = None,
) -> LlmClient:
    """Build the arbiter's provider; ``NotConfigured`` when none is selected or the name is unknown."""
    name = llm_provider_name(settings)
    if name in ("", "none"):
        raise NotConfigured(
            COMPONENT,
            "set models.llm_arbiter.provider (or models.strategist_provider) to a model provider",
            config_key="models.llm_arbiter.provider",
        )
    fac = factory or _REGISTERED.get(name) or _BUILTIN.get(name)
    if fac is None:
        raise NotConfigured(
            COMPONENT,
            f"no LLM provider named {name!r} (known: {', '.join(known_llm_providers())}); register one with "
            "rsg.arbiter.register_llm_provider or pass llm_client= to build_arbiter",
            config_key="models.llm_arbiter.provider",
        )
    la = settings.models.llm_arbiter
    model = la.model
    if model and model.startswith("claude-") and name not in ("anthropic", "claude_code") and name not in _REGISTERED:
        model = None  # the default Claude picker id means nothing to another provider: use its own model setting
    return fac(settings, ruleset, env=env, model=model, effort=la.effort)


def llm_arbiter_availability(settings: Settings, env: Mapping[str, str] | None = None, ruleset: Ruleset | None = None) -> HealthReport:
    """Configuration-level health without building the provider (``rsg doctor``)."""
    la = settings.models.llm_arbiter
    if ruleset is not None and not ruleset.allows(Channel.LLM_API):
        return HealthReport(
            component=COMPONENT,
            availability=Availability.UNAVAILABLE,
            detail=f"llm_api channel not granted to role {ruleset.role.value} in mode {ruleset.mode.value}",
            enable_hint=ENABLE_HINT,
        )
    if ruleset is not None and ruleset.timing_tier is TimingTier.REALTIME and not la.allow_realtime:
        return HealthReport(
            component=COMPONENT,
            availability=Availability.UNAVAILABLE,
            detail="realtime tier: the LLM arbiter is pause-tier only unless models.llm_arbiter.allow_realtime is set",
            enable_hint=ENABLE_HINT,
        )
    name = llm_provider_name(settings)
    if name in ("", "none") or (name not in _BUILTIN and name not in _REGISTERED):
        return HealthReport(
            component=COMPONENT,
            availability=Availability.NOT_CONFIGURED,
            detail=f"provider {name or 'none'!r} is not buildable here (known: {', '.join(known_llm_providers())})",
            enable_hint=ENABLE_HINT,
        )
    if name == "anthropic":
        try:
            settings.secret(settings.models.anthropic_api_key_env, component=COMPONENT, env=env)
        except NotConfigured as exc:
            return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    return HealthReport(
        component=COMPONENT,
        availability=Availability.UNTESTED,
        detail=f"provider {name}; model {la.model or 'provider default'}; consult_on {list(la.consult_on)}; timeout {la.timeout_s:.0f} s",
        enable_hint=ENABLE_HINT,
    )


# --- the arbiter ------------------------------------------------------------------------------------------------------


class LlmArbiter(BaseArbiter):
    """An LLM picks one gated option per decision; the coded scheduler screens first and is the fallback."""

    kind = LLM_ARBITER_KIND
    component: ClassVar[str] = COMPONENT

    def __init__(
        self,
        client: LlmClient,
        *,
        config: LlmArbiterConfig | None = None,
        timing_tier: TimingTier = TimingTier.PAUSE,
        renderer: TextStateRenderer | None = None,
        calls: CallBuilder | None = None,
        bus: EventBus | None = None,
        monitor: LatencyMonitor | None = None,
        history: int = 8,
        facts: FactBase | None = None,
        safety_config: CodedSchedulerConfig | None = None,
        phase_card: PhaseCardSource | None = None,
        usage_meter: Any = None,
        timer: Callable[[], float] = time.perf_counter,
        frame_source: Callable[[], tuple[Any, float | None]] | None = None,
        spotter: Callable[[], Any] | None = None,
        image_config: FrameImageConfig | None = None,
        limit_latch: UsageLimitLatch | None = None,
    ) -> None:
        cfg = config or LlmArbiterConfig()
        if timing_tier is TimingTier.REALTIME and not cfg.allow_realtime:
            raise NotConfigured(
                COMPONENT,
                "the LLM arbiter runs in the pause tier; set models.llm_arbiter.allow_realtime: true to use it in the realtime tier",
                config_key="models.llm_arbiter.allow_realtime",
            )
        super().__init__(bus=bus, monitor=monitor, calls=calls, history=history, timer=timer)
        self.client = client
        self.config = cfg
        self.timing_tier = timing_tier
        self.renderer = renderer or TextStateRenderer()
        self.phase_card = phase_card
        self.usage_meter = usage_meter
        self.guard = CodedScheduler(safety_config, facts=facts, calls=self.calls)
        self.decision_log: deque[LlmArbiterDecision] = deque(maxlen=cfg.log_size)
        self.model_calls = 0
        self.consecutive_failures = 0
        self.last_error: str | None = None
        self.outcomes: dict[str, int] = {}
        self._backoff_left = 0
        self._pending_failure: str | None = None
        self._pending_alarm: str | None = None
        self._accepts_on_round = _accepts_kw(client.complete, "on_round")
        self.frame_source = frame_source
        self.spotter = spotter
        self.image_config = image_config or FrameImageConfig()
        self.limit_latch = limit_latch
        self.images_refused: str | None = None  # the provider refused an image request: text-only from then on
        if bus is not None and Cadence.ALARM in cfg.consult_on:
            bus.subscribe(self._on_alarm_event, AlarmRaised)
            bus.subscribe(self._on_alarm_event, InvariantViolated)

    @property
    def label(self) -> str:
        return ARBITER_LABEL

    # -- construction ------------------------------------------------------------------------------------------
    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        ruleset: Ruleset,
        bus: EventBus | None = None,
        *,
        env: Mapping[str, str] | None = None,
        client: LlmClient | None = None,
        client_factory: LlmClientFactory | None = None,
        config: LlmArbiterConfig | None = None,
        renderer: TextStateRenderer | None = None,
        calls: CallBuilder | None = None,
        monitor: LatencyMonitor | None = None,
        facts: FactBase | None = None,
        phase_card: PhaseCardSource | None = None,
        usage_meter: Any = None,
        safety_config: CodedSchedulerConfig | None = None,
        frame_source: Callable[[], tuple[Any, float | None]] | None = None,
        spotter: Callable[[], Any] | None = None,
        image_config: FrameImageConfig | None = None,
        limit_latch: UsageLimitLatch | None = None,
    ) -> "LlmArbiter":
        """Channel first, then the tier, then the provider (NotConfigured when it cannot be built)."""
        ruleset.require(Channel.LLM_API)
        cfg = config or LlmArbiterConfig.from_settings(settings.models.llm_arbiter)
        if ruleset.timing_tier is TimingTier.REALTIME and not cfg.allow_realtime:
            raise NotConfigured(
                COMPONENT,
                "the LLM arbiter runs in the pause tier; set models.llm_arbiter.allow_realtime: true to use it in the realtime tier",
                config_key="models.llm_arbiter.allow_realtime",
            )
        if client is None:
            client = resolve_llm_client(settings, ruleset, env=env, factory=client_factory)
        return cls(
            client,
            config=cfg,
            timing_tier=ruleset.timing_tier,
            renderer=renderer,
            calls=calls,
            bus=bus,
            monitor=monitor,
            facts=facts,
            phase_card=phase_card,
            usage_meter=usage_meter,
            safety_config=safety_config,
            frame_source=frame_source,
            spotter=spotter,
            image_config=image_config or FrameImageConfig.from_settings(settings),
            limit_latch=limit_latch,
        )

    # -- health ------------------------------------------------------------------------------------------------
    def availability(self) -> HealthReport:
        where = f"{getattr(self.client, 'provider', '?')} {getattr(self.client, 'model', '?')}"
        if self.timing_tier is TimingTier.REALTIME and not self.config.allow_realtime:
            return HealthReport(component=COMPONENT, availability=Availability.UNAVAILABLE, detail="realtime tier not enabled", enable_hint=ENABLE_HINT)
        if self.consecutive_failures >= self.config.degraded_after_failures:
            return HealthReport(
                component=COMPONENT,
                availability=Availability.DEGRADED,
                detail=f"{self.consecutive_failures} consecutive model failures at {where} ({self.last_error}); the coded scheduler decides meanwhile",
                enable_hint=ENABLE_HINT,
            )
        try:
            inner = self.client.availability()
        except Exception as exc:  # noqa: BLE001 - a health probe must not raise
            return HealthReport(component=COMPONENT, availability=Availability.DEGRADED, detail=f"provider health raised {exc!r}", enable_hint=ENABLE_HINT)
        return HealthReport(component=COMPONENT, availability=inner.availability, detail=f"{where}: {inner.detail}", enable_hint=ENABLE_HINT)

    # -- triggers ----------------------------------------------------------------------------------------------
    def note_alarm(self, name: str) -> None:
        """Consult the model at the next discretionary decision (cadence ``alarm``)."""
        self._pending_alarm = name

    def _on_alarm_event(self, ev: Event) -> None:
        if isinstance(ev, AlarmRaised):
            self.note_alarm(f"alarm {ev.alarm_id}")
        elif isinstance(ev, InvariantViolated):
            self.note_alarm(f"invariant {ev.invariant_id}")

    def _on_outcome(self, outcome: Outcome, view: WorldView | None) -> None:
        self.guard.note_outcome(outcome, self.issued_params(outcome.call_id), view)
        if outcome.status in FAILURE_STATUSES:
            self._pending_failure = f"{outcome.skill} {outcome.status.value}" + (f" ({outcome.reason})" if outcome.reason else "")

    def _triggers(self, coded: DecisionDraft, eligible: Sequence[OfferedOption]) -> list[str]:
        c = set(self.config.consult_on)
        out: list[str] = []
        if Cadence.EVERY in c:
            out.append(Cadence.EVERY.value)
        if Cadence.AMBIGUOUS in c and self._ambiguous(coded, eligible):
            out.append(Cadence.AMBIGUOUS.value)
        if Cadence.AFTER_FAILURE in c and self._pending_failure:
            out.append(f"{Cadence.AFTER_FAILURE.value}: {self._pending_failure}")
        if Cadence.ALARM in c and self._pending_alarm:
            out.append(f"{Cadence.ALARM.value}: {self._pending_alarm}")
        return out

    def _ambiguous(self, coded: DecisionDraft, eligible: Sequence[OfferedOption]) -> bool:
        """The coded pick came from a weak tier and the runner-up is within the margin (or scores are unknown)."""
        if coded.call is None or (coded.tier or "") not in self.config.ambiguous_tiers or len(eligible) < 2:
            return False
        if coded.call.skill not in {o.skill for o in eligible}:
            return False
        top, second = eligible[0].score, eligible[1].score  # eligible is sorted best first
        if top is None or second is None:
            return True
        return (top - second) <= self.config.ambiguity_margin

    # -- decision ----------------------------------------------------------------------------------------------
    async def _decide(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        cfg = self.config
        sc = self.guard.screen(view, directive, options, forced=cfg.respect_forced)
        if sc.draft is not None:
            draft = sc.draft
            if draft.status is ArbiterStatus.OK:
                draft = draft.model_copy(update={"rationale": f"{draft.rationale}; model not consulted"})
            self._log(view, options, ConsultOutcome.SKIPPED_SCREEN, final=draft.call.skill if draft.call else None, detail=sc.draft.rationale or "")
            return draft
        coded = self.guard.decide_sync(view, directive, options)
        order = option_index(options)
        eligible = [o for o in sc.pool if namespace_of(o.skill) not in cfg.refuse_namespaces]
        eligible.sort(key=lambda o: (-(o.score if o.score is not None else float("-inf")), order.get(o.skill, 1 << 30), o.skill))
        eligible = eligible[: cfg.max_options]
        if not eligible:
            return self._coded(coded, view, options, ConsultOutcome.SKIPPED_NO_ELIGIBLE, "no model-eligible option (motor base only)")
        if len(eligible) == 1 and cfg.skip_single_option:
            return self._coded(coded, view, options, ConsultOutcome.SKIPPED_SINGLE, "single eligible option")
        if self.timing_tier is TimingTier.REALTIME and not cfg.allow_realtime:
            return self._coded(coded, view, options, ConsultOutcome.SKIPPED_REALTIME, "realtime tier not enabled")
        triggers = self._triggers(coded, eligible)
        if not triggers:
            return self._coded(coded, view, options, ConsultOutcome.SKIPPED_CADENCE, f"cadence {','.join(c.value for c in cfg.consult_on)}: no trigger")
        if self.limit_latch is not None and self.limit_latch.tripped:
            self.limit_latch.note_skip("arbiter")
            return self._coded(
                coded, view, options, ConsultOutcome.SKIPPED_USAGE_LIMIT, f"plan usage limit reached earlier ({self.limit_latch.role}): coded for the rest of the attempt", triggers=triggers
            )
        if self._backoff_left > 0:
            self._backoff_left -= 1
            return self._coded(
                coded, view, options, ConsultOutcome.SKIPPED_BACKOFF, f"{self.consecutive_failures} consecutive model failures; {self._backoff_left} backoff decisions left", triggers=triggers
            )
        self._pending_failure = None
        self._pending_alarm = None
        return await self._consult(view, directive, options, sc, eligible, coded, triggers)

    async def _consult(
        self,
        view: WorldView,
        directive: Directive | None,
        options: OptionSet,
        sc: Screened,
        eligible: list[OfferedOption],
        coded: DecisionDraft,
        triggers: list[str],
    ) -> DecisionDraft:
        cfg = self.config
        request, by_key = self.build_request(view, directive, eligible, coded, triggers)
        provider = str(getattr(self.client, "provider", "unknown"))
        requested = str(getattr(self.client, "model", "") or "") or None
        usage_box: list[TokenUsage] = []

        def on_round(ru: RoundUsage) -> None:
            usage_box.append(ru.usage)
            if self.usage_meter is not None:
                self.usage_meter.add_round(ru.provider, ru.model_served, ru.usage)

        self.model_calls += 1
        t0 = time.perf_counter()
        common: dict[str, Any] = {"triggers": triggers, "n_options": len(eligible), "provider": provider, "model": requested, "images": len(request.images)}
        try:
            if self._accepts_on_round:
                coro = self.client.complete(request, no_tools, on_round=on_round)
            else:
                coro = self.client.complete(request, no_tools)
            resp: LlmResponse = await asyncio.wait_for(coro, timeout=cfg.timeout_s)
        except asyncio.CancelledError:
            raise
        except (TimeoutError, LlmTimeout) as exc:
            self._count_call(provider, requested, complete=False)
            return self._fallback(coded, view, options, ConsultOutcome.TIMEOUT, f"no answer within {cfg.timeout_s:.1f} s ({type(exc).__name__})", t0, usage_box, failure=True, **common)
        except (LlmError, NotConfigured) as exc:
            self._count_call(provider, requested, complete=False)
            if self.limit_latch is not None and self.limit_latch.check("arbiter", exc, provider=provider, model=requested):
                return self._fallback(coded, view, options, ConsultOutcome.USAGE_LIMIT, truncate(str(exc), 300), t0, usage_box, **common)
            if self.limit_latch is None and is_usage_limit(exc):
                self.limit_latch = UsageLimitLatch(self.bus.publish if self.bus is not None else None)  # a private latch: never again this run
                self.limit_latch.trip("arbiter", str(exc), provider=provider, model=requested)
                return self._fallback(coded, view, options, ConsultOutcome.USAGE_LIMIT, truncate(str(exc), 300), t0, usage_box, **common)
            if request.images and "image" in str(exc).lower():
                self.images_refused = truncate(str(exc), 200)
            return self._fallback(coded, view, options, ConsultOutcome.PROVIDER_ERROR, truncate(str(exc), 300), t0, usage_box, failure=True, **common)
        except Exception as exc:  # noqa: BLE001 - a provider bug must never crash the executive
            log.exception("LLM arbiter provider raised")
            self._count_call(provider, requested, complete=False)
            return self._fallback(coded, view, options, ConsultOutcome.PROVIDER_ERROR, truncate(repr(exc), 300), t0, usage_box, failure=True, **common)
        if not usage_box and self.usage_meter is not None:
            self.usage_meter.add_round(resp.provider, resp.model_served, resp.usage)
        self._count_call(resp.provider, resp.model_served, complete=True)
        self.consecutive_failures = 0
        common["model"] = resp.model_served or requested
        usage = resp.usage
        if resp.stop is not StopKind.END or not resp.text:
            detail = f"stop {resp.stop.value}" + (f": {resp.stop_detail}" if resp.stop_detail else "") + ("" if resp.text else "; no text")
            return self._fallback(coded, view, options, ConsultOutcome.REFUSED, detail, t0, [usage], **common)
        text = resp.text
        if len(text) > cfg.max_answer_chars:
            return self._reject(coded, view, options, ConsultOutcome.UNPARSEABLE, text, f"answer of {len(text)} characters exceeds {cfg.max_answer_chars}", t0, usage, **common)
        try:
            choice, rationale = parse_answer(text)
        except AnswerUnparseable as exc:
            return self._reject(coded, view, options, ConsultOutcome.UNPARSEABLE, text, str(exc), t0, usage, **common)
        why = one_line(rationale, cfg.max_rationale_chars)
        chosen = by_key.get(choice)
        if chosen is None or not options.contains(chosen.skill):
            return self._reject(
                coded, view, options, ConsultOutcome.INVALID, choice, f"choice {choice!r} is not one of {sorted(by_key)}", t0, usage, rationale=why, **common
            )
        swap = self.guard.pre_fight_swap(view, chosen, sc)
        head = f"model {common['model'] or 'unknown'} chose {choice} ({chosen.skill}) [{'; '.join(triggers)}]"
        if swap is not None:
            draft = self.guard.pick_from(
                swap, view, directive, sc, tier=CodedTier.PRE_FIGHT, why=f"{head}; top up before {chosen.skill} (hunger below {sc.risk.pre_fight_min_hunger})"
            )
        else:
            draft = self.guard.pick_from(chosen, view, directive, sc, tier="llm", why=head + (f": {why}" if why else ""))
        draft = draft.model_copy(update={"model_id": common["model"]})
        self._log(
            view,
            options,
            ConsultOutcome.ACCEPTED,
            consulted=True,
            answer=choice,
            chosen=chosen.skill,
            coded=coded.call.skill if coded.call else None,
            final=draft.call.skill if draft.call else None,
            rationale=why,
            detail="pre-fight swap to " + swap.skill if swap is not None else "",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            usage=usage,
            **common,
        )
        return draft

    # -- request -----------------------------------------------------------------------------------------------
    def build_request(
        self,
        view: WorldView,
        directive: Directive | None,
        eligible: Sequence[OfferedOption],
        coded: DecisionDraft | None = None,
        triggers: Sequence[str] = (),
    ) -> tuple[LlmRequest, dict[str, OfferedOption]]:
        """The provider-neutral request and its ``key -> option`` map (keys ``a0..aN`` in ``eligible`` order)."""
        cfg = self.config
        state = self.renderer.render(view, directive, list(eligible), list(self.recent))
        secs = {s.name: s.text for s in state.sections}
        crit = self.renderer.criteria(list(eligible), directive)
        by_key = {k: o for k, o, _ in crit}
        option_lines = []
        for k, o, text in crit:
            if matches_any(o.skill, cfg.info_skills):
                text += " (information action: looks or captures only)"
            option_lines.append(f"{k}: {text}")
        blocks: list[ContextBlock] = [
            ContextBlock(name="GOAL", text=secs.get("GOAL", self.renderer.goal_text)),
            ContextBlock(name="PHASE_CARD", text=self._phase_card_text(view.phase), cache_breakpoint=True),
        ]
        for name in ("PHASE", "MILESTONES", "PLACES", "DIRECTIVE", "INVENTORY"):
            if name in secs:
                blocks.append(ContextBlock(name=name, text=secs[name]))
        blocks.append(ContextBlock(name="OPTIONS", text="\n".join(option_lines)))
        for name in ("RECENT", "NOW"):
            if name in secs:
                blocks.append(ContextBlock(name=name, text=secs[name]))
        images, screen_lines = self._screen(view)
        if screen_lines:
            blocks.append(ContextBlock(name="SCREEN", text="\n".join(screen_lines)))
        q = [cfg.instructions]
        if triggers:
            q.append("Consulted because: " + "; ".join(triggers) + ".")
        if cfg.show_coded_pick and coded is not None and coded.call is not None:
            ck = next((k for k, o in by_key.items() if o.skill == coded.call.skill), None)
            if ck is not None:
                q.append(f"The coded scheduler's default would be {ck} ({coded.tier}: {truncate(coded.rationale or '', 160)}).")
        q.append('Answer with JSON only: {"choice": one of [' + ", ".join(by_key) + '], "rationale": one short sentence}.')
        blocks.append(ContextBlock(name="QUESTION", text="\n".join(q)))
        system = self.renderer.rules_text + "\n\n" + cfg.answer_protocol
        if self.image_config.enabled:
            system += "\n\n" + IMAGE_RULE
        request = LlmRequest(
            system=system,
            blocks=tuple(blocks),
            tools=(),
            output_schema=answer_schema(list(by_key)),
            output_schema_name="rsg_arbiter_choice",
            max_tool_rounds=0,
            max_tool_calls=0,
            images=tuple(images),
        )
        return request, by_key

    def _screen(self, view: WorldView) -> tuple[list[LlmImage], list[str]]:
        """The current frame (downscaled) and the spotter's targets: what grounds the pick in the screen."""
        ic = self.image_config
        images: list[LlmImage] = []
        lines: list[str] = []
        if ic.enabled and self.frame_source is not None and self.images_refused is None:
            try:
                frame, age = self.frame_source()
            except Exception:  # noqa: BLE001 - no frame is not a reason to skip the decision
                frame, age = None, None
            if frame is not None and (age is None or age <= ic.max_age_s):
                img = encode_frame(frame, width=ic.width, fmt=ic.fmt, jpeg_quality=ic.jpeg_quality)
                if img is not None:
                    when = "" if age is None else f", captured {age:.1f} s before the world was frozen for this decision" if age >= 0.5 else ", captured just now"
                    img = img.model_copy(update={"label": f"image 0: {img.width}x{img.height}, the current in-game frame{when}"})
                    images.append(img)
                    lines.append(f"image 0 above is the current frame ({img.width}x{img.height}; the crosshair is at its centre).")
        if self.spotter is not None and ic.max_targets > 0:
            try:
                text = targets_text(self.spotter(), limit=ic.max_targets)
            except Exception:  # noqa: BLE001
                text = None
            if text:
                lines.append("vision spotter targets (x, y are 0..1 screen fractions):\n" + text)
            else:
                lines.append("vision spotter: no targets selected yet")
        return images, lines

    def _phase_card_text(self, phase: str | None) -> str:
        if self.phase_card is None:
            return f"phase {phase or 'unknown'}: no phase card provided"
        try:
            card = self.phase_card(phase)
        except (KeyError, ValueError, LookupError) as exc:
            return f"phase {phase or 'unknown'}: phase card unavailable ({type(exc).__name__})"
        if card is None:
            return f"phase {phase or 'unknown'}: no phase card"
        text = card.render() if isinstance(card, PhaseCard) else str(card)
        return truncate(text, self.config.phase_card_max_chars)

    # -- fallbacks and logging -----------------------------------------------------------------------------------
    def _coded(
        self, coded: DecisionDraft, view: WorldView, options: OptionSet, outcome: ConsultOutcome, why: str, *, triggers: Sequence[str] = ()
    ) -> DecisionDraft:
        """The coded scheduler's pick, model not consulted."""
        self._log(view, options, outcome, coded=coded.call.skill if coded.call else None, final=coded.call.skill if coded.call else None, detail=why, triggers=list(triggers))
        if coded.status is not ArbiterStatus.OK:
            return coded
        return coded.model_copy(update={"tier": "coded", "rationale": f"{coded.tier}: {coded.rationale}; model not consulted ({why})"})

    def _fallback(
        self,
        coded: DecisionDraft,
        view: WorldView,
        options: OptionSet,
        outcome: ConsultOutcome,
        detail: str,
        t0: float,
        usage: Sequence[TokenUsage] = (),
        *,
        failure: bool = False,
        answer: str | None = None,
        rationale: str | None = None,
        **common: Any,
    ) -> DecisionDraft:
        """Coded pick after a failed consultation (logged; the model's answer is never executed)."""
        self.last_error = f"{outcome.value}: {detail}"
        if failure:
            self.consecutive_failures += 1
            if self.consecutive_failures >= self.config.backoff_after_failures:
                self._backoff_left = self.config.backoff_decisions
        total = sum(usage, TokenUsage()) if usage else None
        log.warning("LLM arbiter %s (%s); coded scheduler decides", outcome.value, detail)
        self._log(
            view,
            options,
            outcome,
            consulted=True,
            answer=answer,
            coded=coded.call.skill if coded.call else None,
            final=coded.call.skill if coded.call else None,
            rationale=rationale,
            detail=detail,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            usage=total,
            **common,
        )
        if coded.status is not ArbiterStatus.OK:
            return coded
        return coded.model_copy(
            update={"tier": "coded_fallback", "rationale": f"model {outcome.value}: {truncate(detail, 200)}; coded {coded.tier}: {coded.rationale}"}
        )

    def _reject(
        self,
        coded: DecisionDraft,
        view: WorldView,
        options: OptionSet,
        outcome: ConsultOutcome,
        answer: str,
        detail: str,
        t0: float,
        usage: TokenUsage,
        *,
        rationale: str | None = None,
        **common: Any,
    ) -> DecisionDraft:
        """An invalid or unparseable answer: counted as ``ArbiterInvalidAnswer``, then the coded pick."""
        self._publish(
            ArbiterInvalidAnswer(
                stamp=view.stamp,
                arbiter=self.label,
                option_set_id=options.option_set_id,
                answer=truncate(answer, 200),
                detail=truncate(f"{outcome.value}: {detail}", 300),
            )
        )
        return self._fallback(coded, view, options, outcome, detail, t0, [usage], answer=truncate(answer, 200), rationale=rationale, **common)

    def _count_call(self, provider: str, model: str | None, *, complete: bool) -> None:
        if self.usage_meter is not None:
            self.usage_meter.count_call(provider, model or "unknown", complete=complete)

    def _log(
        self,
        view: WorldView,
        options: OptionSet,
        outcome: ConsultOutcome,
        *,
        consulted: bool = False,
        triggers: Sequence[str] = (),
        provider: str | None = None,
        model: str | None = None,
        answer: str | None = None,
        chosen: str | None = None,
        coded: str | None = None,
        final: str | None = None,
        rationale: str | None = None,
        detail: str = "",
        n_options: int = 0,
        latency_ms: float = 0.0,
        usage: TokenUsage | None = None,
        images: int = 0,
    ) -> LlmArbiterDecision:
        """Publish and keep one decision-log record."""
        self.outcomes[outcome.value] = self.outcomes.get(outcome.value, 0) + 1
        rec = LlmArbiterDecision(
            stamp=view.stamp,
            option_set_id=options.option_set_id,
            view_seq=view.seq,
            stage_epoch=view.stage_epoch,
            phase=view.phase,
            consulted=consulted,
            outcome=outcome.value,
            triggers=list(triggers),
            provider=provider,
            model=model,
            answer=answer,
            chosen=chosen,
            coded=coded,
            final=final,
            rationale=rationale,
            detail=truncate(detail, 300),
            options=n_options,
            latency_ms=latency_ms,
            tokens_in=usage.total_input if usage is not None else None,
            tokens_out=usage.output_tokens if usage is not None else None,
            cache_read_tokens=usage.cache_read_tokens if usage is not None else None,
            images=images,
        )
        if self.bus is not None:
            rec = self.bus.publish(rec)  # type: ignore[assignment]  # the stored record carries the bus seq / run id
            if consulted:
                self.bus.publish(
                    ModelCallRecord(
                        stamp=view.stamp,
                        role="arbiter",
                        provider=provider,
                        model=model,
                        trigger=";".join(triggers),
                        outcome=outcome.value,
                        decision=f"{chosen or answer or '-'} -> issued {final or '-'} (coded {coded or '-'})",
                        rationale=rationale,
                        latency_ms=round(latency_ms, 1),
                        tokens_in=rec.tokens_in,
                        tokens_out=rec.tokens_out,
                        cache_read_tokens=rec.cache_read_tokens,
                        images=images,
                        detail=truncate(detail, 300),
                        extra={"options": n_options, "phase": view.phase},
                    )
                )
        self.decision_log.append(rec)
        if consulted:
            log.info(
                "llm arbiter %s: chose=%s coded=%s final=%s triggers=%s rationale=%s",
                outcome.value,
                chosen,
                coded,
                final,
                ";".join(triggers),
                rationale,
            )
        return rec


def _accepts_kw(fn: Callable[..., Any], name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


__all__ = [
    "ANSWER_PROTOCOL",
    "ARBITER_LABEL",
    "COMPONENT",
    "ENABLE_HINT",
    "FALLBACK_OUTCOMES",
    "INFO_SKILL_GLOBS",
    "LLM_ARBITER_KIND",
    "LLM_QUESTION_INSTRUCTIONS",
    "AnswerUnparseable",
    "Cadence",
    "ConsultOutcome",
    "LlmArbiter",
    "LlmArbiterConfig",
    "LlmArbiterDecision",
    "LlmClientFactory",
    "PhaseCardSource",
    "answer_schema",
    "known_llm_providers",
    "llm_arbiter_availability",
    "llm_provider_name",
    "one_line",
    "parse_answer",
    "register_llm_provider",
    "resolve_llm_client",
    "unregister_llm_provider",
]
