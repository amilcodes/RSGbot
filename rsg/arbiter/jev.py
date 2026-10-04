"""JevArbiter: TypeSafe hosted Jev (directly or through OpenRouter) in the tactic-arbiter slot.

Built in place, failing closed: without ``models.jev_endpoint`` and the API key named by
``models.jev_api_key_env`` (default ``TYPESAFE_API_KEY``) construction raises
``NotConfigured`` and the coded scheduler stays in charge. Jev is text-only, answers in
70-500 ms and flips about 10% of decisions on identical input; it is used only over gated
scripted skills, never at the motor base. Never exercised against the live API here.

Enabling (docs/ENABLING.md#typesafe-jev)::

    models.arbiter: jev
    models.jev_endpoint: https://openrouter.ai          # or TypeSafe's full decisions URL
    models.jev_model: typesafe/jev-1.13                 # pin the model for hash-pinned builds
    export TYPESAFE_API_KEY=...                          # or point models.jev_api_key_env at OPENROUTER_API_KEY
"""

from typing import Mapping

import httpx

from rsg.core.arbiter import ArbiterKind
from rsg.core.availability import Availability, HealthReport, placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.ruleset import Channel, Ruleset, TimingTier

from .base import CallBuilder
from .decision_model import DecisionModelArbiter, DecisionModelConfig
from .text_state import TextStateRenderer
from .wire import DecisionClient, WireDialect, default_model, detect_dialect

COMPONENT = "arbiter.jev"
ENABLE_HINT = "set models.jev_endpoint (and models.jev_model), export the key named by models.jev_api_key_env (TYPESAFE_API_KEY), select models.arbiter: jev"
PAUSE_TIER_TIMEOUT_S = 2.0  # the world is paused around slow decisions in the pause tier


def llm_channel_denied(component: str, ruleset: Ruleset | None, enable_hint: str) -> HealthReport | None:
    """UNAVAILABLE when ``ruleset`` does not grant the LLM channel to this process, else ``None``."""
    if ruleset is None or ruleset.allows(Channel.LLM_API):
        return None
    return HealthReport(
        component=component,
        availability=Availability.UNAVAILABLE,
        detail=f"llm_api channel not granted to role {ruleset.role.value} in mode {ruleset.mode.value}",
        enable_hint=enable_hint,
    )


def decision_timeout_s(settings: Settings, ruleset: Ruleset, pause_tier_s: float) -> float:
    """Pause tier: ``pause_tier_s``. Realtime tier: the arbiter layer's alarm bound."""
    if ruleset.timing_tier is TimingTier.REALTIME:
        return settings.latency.get(Layer.ARBITER).alarm_ms / 1000.0
    return pause_tier_s


def jev_availability(settings: Settings, env: Mapping[str, str] | None = None, ruleset: Ruleset | None = None) -> HealthReport:
    """Configuration check without constructing the arbiter (``rsg doctor``).

    With ``ruleset``, a process whose role is not granted the LLM channel is UNAVAILABLE:
    it can never build this arbiter, however it is configured.
    """
    denied = llm_channel_denied(COMPONENT, ruleset, ENABLE_HINT)
    if denied is not None:
        return denied
    try:
        settings.require("models.jev_endpoint", component=COMPONENT, what="set models.jev_endpoint")
        settings.secret(settings.models.jev_api_key_env, component=COMPONENT, env=env)
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail="configured; live endpoint never exercised here", enable_hint=ENABLE_HINT)


@placeholder(COMPONENT, ENABLE_HINT)
@untested("TypeSafe hosted Jev / OpenRouter decisions endpoint not available in this environment; wire format tested with mocked HTTP only")
class JevArbiter(DecisionModelArbiter):
    """TypeSafe hosted Jev as the tactic arbiter. Raises NotConfigured until enabled; UNAVAILABLE decisions on transport failure."""

    kind = ArbiterKind.JEV_HOSTED
    component = COMPONENT
    enable_hint = ENABLE_HINT

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        ruleset: Ruleset,
        bus: EventBus | None = None,
        *,
        env: Mapping[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        config: DecisionModelConfig | None = None,
        renderer: TextStateRenderer | None = None,
        calls: CallBuilder | None = None,
        monitor: LatencyMonitor | None = None,
        facts: FactBase | None = None,
    ) -> "JevArbiter":
        ruleset.require(Channel.LLM_API)  # authorise first, then read configuration and the secret
        endpoint = settings.require("models.jev_endpoint", component=COMPONENT, what="set models.jev_endpoint to the TypeSafe or OpenRouter decisions URL")
        key = settings.secret(settings.models.jev_api_key_env, component=COMPONENT, env=env)
        dialect = detect_dialect(endpoint)
        model = settings.models.jev_model or default_model(dialect)
        try:
            client = DecisionClient(
                endpoint,
                dialect=dialect,
                model=model,
                api_key=key,
                timeout_s=decision_timeout_s(settings, ruleset, PAUSE_TIER_TIMEOUT_S),
                transport=transport,
            )
        except ValueError as exc:
            raise NotConfigured(COMPONENT, str(exc), config_key="models.jev_endpoint") from exc
        return cls(
            client,
            latency_budget_ms=settings.latency.get(Layer.ARBITER).alarm_ms,
            config=config,
            renderer=renderer,
            calls=calls,
            bus=bus,
            monitor=monitor,
            facts=facts,
        )

    @property
    def dialect(self) -> WireDialect:
        return self.client.dialect
