"""OpenJevArbiter: a self-hosted Jev-compatible server (DiffusionGemma-26B-A4B as a Jev-style chooser).

OpenJev (razorback16, Apache-2.0) serves DiffusionGemma-26B-A4B behind "the same wire
API as TypeSafe's Jev" (reported p50 27 ms for one question; at least 24 GB VRAM for the
NVFP4 checkpoint, about 50 GB in the MCJev configuration). Hao AI Lab's DJev-serve
implements the NanoJev ``POST /api/evaluate`` contract. Without ``models.openjev_base_url``
construction raises ``NotConfigured``. Never exercised against a live server here.

Enabling (docs/ENABLING.md#openjev)::

    models.arbiter: openjev
    models.openjev_base_url: http://127.0.0.1:8000          # bare host -> /api/evaluate; or a full URL
    models.openjev_model: diffusiongemma-26b-a4b            # optional; omitted from the request when unset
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
from rsg.core.ruleset import Channel, Ruleset

from .base import CallBuilder
from .decision_model import DecisionModelArbiter, DecisionModelConfig
from .jev import decision_timeout_s, llm_channel_denied
from .text_state import TextStateRenderer
from .wire import DecisionClient, WireDialect

COMPONENT = "arbiter.openjev"
ENABLE_HINT = "run an OpenJev-compatible server, set models.openjev_base_url (and models.openjev_model), select models.arbiter: openjev"
PAUSE_TIER_TIMEOUT_S = 1.0


def openjev_availability(settings: Settings, env: Mapping[str, str] | None = None, ruleset: Ruleset | None = None) -> HealthReport:
    """Configuration check without constructing the arbiter (``rsg doctor``); see :func:`jev_availability`."""
    denied = llm_channel_denied(COMPONENT, ruleset, ENABLE_HINT)
    if denied is not None:
        return denied
    try:
        settings.require("models.openjev_base_url", component=COMPONENT, what="set models.openjev_base_url")
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail="configured; server never exercised here", enable_hint=ENABLE_HINT)


@placeholder(COMPONENT, ENABLE_HINT)
@untested("no OpenJev / DiffusionGemma server available in this environment; wire format tested with mocked HTTP only")
class OpenJevArbiter(DecisionModelArbiter):
    """Self-hosted Jev-style arbiter. Raises NotConfigured until enabled; UNAVAILABLE decisions on transport failure."""

    kind = ArbiterKind.OPENJEV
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
    ) -> "OpenJevArbiter":
        ruleset.require(Channel.LLM_API)  # authorise first, then read configuration
        base_url = settings.require("models.openjev_base_url", component=COMPONENT, what="set models.openjev_base_url to the OpenJev server")
        try:
            client = DecisionClient(
                base_url,
                dialect=WireDialect.OPENJEV,
                model=settings.models.openjev_model,
                api_key=None,
                timeout_s=decision_timeout_s(settings, ruleset, PAUSE_TIER_TIMEOUT_S),
                transport=transport,
            )
        except ValueError as exc:
            raise NotConfigured(COMPONENT, str(exc), config_key="models.openjev_base_url") from exc
        return cls(
            client,
            latency_budget_ms=settings.latency.get(Layer.ARBITER).target_ms,
            config=config,
            renderer=renderer,
            calls=calls,
            bus=bus,
            monitor=monitor,
            facts=facts,
        )
