"""``build_arbiter(kind, settings, ruleset, bus)``: the runner's route to an arbiter (core.registry.ARBITER_FACTORY).

* ``kind`` accepts an :class:`ArbiterKind`, the ``models.arbiter`` setting values
  (``coded`` / ``jev`` / ``openjev`` / ``random`` / ``llm``) or ``None`` (use ``models.arbiter``).
* ``llm`` builds :class:`~rsg.arbiter.llm_arbiter.LlmArbiter` over ``llm_client`` (any
  ``rsg.llm`` client) or the provider named by ``models.llm_arbiter.provider`` (default
  ``models.strategist_provider``). It refuses the realtime tier unless
  ``models.llm_arbiter.allow_realtime`` is set (``NotConfigured``).
* An unconfigured decision model raises ``NotConfigured`` after publishing
  ``NotConfiguredEncountered``; the runner keeps the coded scheduler (the supervisor's
  fallback) and never fabricates a decision.
* A process whose role is not granted the LLM channel cannot build a decision model:
  ``PrivilegedChannelForbidden`` propagates after an ``ArbiterUnavailable`` event
  (reason ``channel_forbidden``).
* The random arbiter needs a real seed: an explicit ``seed`` or the ruleset's
  ``run_id``. With neither (``run_id == "unassigned"``) every random-arm run would share
  one seed, so construction raises ``NotConfigured``.
* The arbiter lives only in the tactic-arbiter slot (``Layer.ARBITER``). Asking for any
  other slot, the motor base in particular, raises ``ContractViolation`` (RC-S11).
"""

from typing import Any, Callable, Mapping

import httpx

from rsg.core.arbiter import Arbiter, ArbiterKind
from rsg.core.availability import Availability, HealthReport
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation, NotConfigured, PrivilegedChannelForbidden
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.knowledge import FactBase
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.ruleset import Ruleset
from rsg.core.skill import SkillRegistry
from rsg.llm.limits import UsageLimitLatch

from .base import ArbiterUnavailable, CallBuilder, CallPolicy, RiskPolicySource
from .coded import CodedScheduler, CodedSchedulerConfig
from .decision_model import DecisionModelConfig
from .jev import JevArbiter, jev_availability
from .llm_arbiter import ARBITER_LABEL, LLM_ARBITER_KIND, LlmArbiter, LlmArbiterConfig, LlmClientFactory, PhaseCardSource, llm_arbiter_availability
from .openjev import OpenJevArbiter, openjev_availability
from .random_arbiter import RandomArbiter, seed_from_run_id
from .text_state import TextStateRenderer
from .vision_input import FrameImageConfig

_KIND_ALIASES: dict[str, ArbiterKind] = {
    "coded": ArbiterKind.CODED,
    "jev": ArbiterKind.JEV_HOSTED,
    "jev_hosted": ArbiterKind.JEV_HOSTED,
    "openjev": ArbiterKind.OPENJEV,
    "random": ArbiterKind.RANDOM,
}


def is_llm_kind(value: ArbiterKind | str | None) -> bool:
    """``models.arbiter: llm`` (core has no ``ArbiterKind.LLM`` yet; see core change request 6)."""
    if value is None:
        return False
    if isinstance(value, ArbiterKind):
        return value.value == ARBITER_LABEL
    return str(value).strip().lower() == ARBITER_LABEL


def arbiter_kind(value: ArbiterKind | str) -> ArbiterKind:
    """Normalise an ArbiterKind or a ``models.arbiter`` value."""
    if isinstance(value, ArbiterKind):
        return value
    try:
        return _KIND_ALIASES[str(value).strip().lower()]
    except KeyError as exc:
        raise ValueError(f"unknown arbiter kind {value!r}; expected one of {sorted(_KIND_ALIASES)}") from exc


UNASSIGNED_RUN_ID = "unassigned"
"""``Ruleset.run_id`` default: not a seed source."""


def arbiter_availability(
    kind: ArbiterKind | str, settings: Settings, env: Mapping[str, str] | None = None, ruleset: Ruleset | None = None
) -> HealthReport:
    """Configuration-level health of an arbiter kind, without building it (``rsg doctor``).

    With ``ruleset``, decision models report UNAVAILABLE for a role without the LLM channel.
    """
    if is_llm_kind(kind):
        return llm_arbiter_availability(settings, env, ruleset)
    k = arbiter_kind(kind)
    if k is ArbiterKind.JEV_HOSTED:
        return jev_availability(settings, env, ruleset)
    if k is ArbiterKind.OPENJEV:
        return openjev_availability(settings, env, ruleset)
    return HealthReport(component=f"arbiter.{k.value}", availability=Availability.AVAILABLE, detail="built in")


def build_arbiter(
    kind: ArbiterKind | str | None,
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus | None = None,
    *,
    registry: SkillRegistry | None = None,
    facts: FactBase | None = None,
    monitor: LatencyMonitor | None = None,
    risk_policy: RiskPolicySource = None,
    call_policy: CallPolicy | None = None,
    coded_config: CodedSchedulerConfig | None = None,
    decision_config: DecisionModelConfig | None = None,
    renderer: TextStateRenderer | None = None,
    seed: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    env: Mapping[str, str] | None = None,
    slot: Layer = Layer.ARBITER,
    llm_client: object | None = None,
    llm_client_factory: LlmClientFactory | None = None,
    llm_config: LlmArbiterConfig | None = None,
    phase_card: PhaseCardSource | None = None,
    usage_meter: object | None = None,
    frame_source: Callable[[], tuple[Any, float | None]] | None = None,
    spotter: Callable[[], Any] | None = None,
    image_config: FrameImageConfig | None = None,
    limit_latch: UsageLimitLatch | None = None,
) -> Arbiter:
    """Build the arbiter of ``kind`` (see module docstring)."""
    raw = kind if kind is not None else settings.models.arbiter
    llm = is_llm_kind(raw)
    k = LLM_ARBITER_KIND if llm else arbiter_kind(raw)
    if slot is not Layer.ARBITER:
        raise ContractViolation(
            f"arbiters live only in the tactic-arbiter slot, not {slot.value!r}: a Jev-style model never sits at the motor base (RC-S11)"
        )
    if monitor is None:
        monitor = LatencyMonitor(budgets=settings.latency, publish=bus.publish if bus is not None else None)
    calls = CallBuilder(call_policy, registry=registry, risk_policy=risk_policy)
    if k is ArbiterKind.CODED:
        return CodedScheduler(coded_config, facts=facts, calls=calls, bus=bus, monitor=monitor)
    if k is ArbiterKind.RANDOM:
        if seed is None and ruleset.run_id == UNASSIGNED_RUN_ID:
            exc = NotConfigured(
                "arbiter.random",
                "give the ruleset a run_id or pass an explicit seed (an unassigned run id would give every random-arm run the same seed)",
            )
            if bus is not None:
                bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
            raise exc
        s = seed if seed is not None else seed_from_run_id(ruleset.run_id)
        return RandomArbiter(s, calls=calls, bus=bus, monitor=monitor, facts=facts)
    try:
        if llm:
            return LlmArbiter.from_settings(
                settings,
                ruleset,
                bus,
                env=env,
                client=llm_client,  # type: ignore[arg-type]
                client_factory=llm_client_factory,
                config=llm_config,
                renderer=renderer,
                calls=calls,
                monitor=monitor,
                facts=facts,
                phase_card=phase_card,
                usage_meter=usage_meter,
                safety_config=coded_config,
                frame_source=frame_source,
                spotter=spotter,
                image_config=image_config,
                limit_latch=limit_latch,
            )
        builder = JevArbiter if k is ArbiterKind.JEV_HOSTED else OpenJevArbiter
        return builder.from_settings(
            settings,
            ruleset,
            bus,
            env=env,
            transport=transport,
            config=decision_config,
            renderer=renderer,
            calls=calls,
            monitor=monitor,
            facts=facts,
        )
    except NotConfigured as exc:
        if bus is not None:
            bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
        raise
    except PrivilegedChannelForbidden as exc:
        if bus is not None:
            bus.publish(ArbiterUnavailable(arbiter=ARBITER_LABEL if llm else k.value, reason="channel_forbidden", detail=str(exc)[:300]))
        raise


__all__ = ["arbiter_availability", "arbiter_kind", "build_arbiter", "is_llm_kind"]
