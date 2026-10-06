"""Building the vision advisor from settings, and attaching it to a run.

``build_vision_advisor`` never raises: when the provider cannot be built (no Claude Code login,
no API key, a provider without image input, the realtime tier, the LLM channel not granted) it
returns an advisor with no client whose ``unavailable()`` says why, and the skills use their
scripted finders. Providers with image input: ``claude_code`` (the Claude Code subscription
login; the default) and ``anthropic`` (API key).

Skills find the advisor in their context extras under :data:`VISION_EXTRA`
(``ctx.extras["vision_advisor"]``); :func:`attach_vision_advisor` puts it into an
``UpperStack``'s ``context_extras`` with a frame provider bound to the stack's raw body.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden
from rsg.core.ruleset import Ruleset, TimingTier
from rsg.llm.base import LlmClient

from .advisor import VisionAdvisor, VisionAdvisorConfig
from .frames import FrameProvider, pixel_frame_provider

log = logging.getLogger("rsg.vision")

VISION_EXTRA = "vision_advisor"
IMAGE_PROVIDERS = ("claude_code", "anthropic")
COMPONENT = "vision.spotter"


def vision_provider_name(settings: Any) -> str:
    v = getattr(settings, "vision", None)
    name = getattr(v, "provider", None) or settings.models.strategist_provider
    return str(name).strip().lower()


def build_vision_client(settings: Any, ruleset: Ruleset, *, env: Mapping[str, str] | None = None) -> LlmClient:
    """The image-capable client the ``vision`` settings name; NotConfigured otherwise."""
    name = vision_provider_name(settings)
    v = getattr(settings, "vision", None)
    model = getattr(v, "model", None)
    effort = getattr(v, "effort", None)
    timeout = float(getattr(v, "timeout_s", 30.0))
    if name == "claude_code":
        from rsg.llm.claude_code_client import ClaudeCodeClient

        s = settings.model_copy(deep=True)
        if model:
            s.models.claude_code_model = model
        if effort:
            s.models.claude_code_effort = effort
        # one attempt bounded by the spotter's timeout: the scripted finders are the retry
        s.models.claude_code_timeout_s = min(float(s.models.claude_code_timeout_s), timeout)
        s.models.claude_code_max_retries = 0
        return ClaudeCodeClient.from_settings(s, ruleset)
    if name == "anthropic":
        from rsg.llm.anthropic_client import AnthropicClient

        s = settings.model_copy(deep=True)
        if model:
            s.models.anthropic_model = model
        if effort:
            s.models.anthropic_effort = effort
        return AnthropicClient.from_settings(s, ruleset, env=env)
    raise NotConfigured(COMPONENT, f"vision.provider {name!r} does not take images here (use one of {', '.join(IMAGE_PROVIDERS)})", config_key="vision.provider")


def build_vision_advisor(
    settings: Any,
    ruleset: Ruleset,
    *,
    frames: FrameProvider | None = None,
    publish: Callable[[Any], Any] | None = None,
    latch: Any = None,
    usage_meter: Any = None,
    client: LlmClient | None = None,
    env: Mapping[str, str] | None = None,
    config: VisionAdvisorConfig | None = None,
) -> VisionAdvisor:
    """A VisionAdvisor for this run; with no usable client it is built disabled (never raises)."""
    cfg = config or VisionAdvisorConfig.from_settings(settings)
    reason: str | None = None
    if not cfg.enabled:
        reason = "vision.enabled is false"
    elif ruleset.timing_tier is TimingTier.REALTIME and not cfg.allow_realtime:
        reason = "realtime tier: the spotter needs the world paused while it looks"
    elif client is None:
        try:
            client = build_vision_client(settings, ruleset, env=env)
        except (NotConfigured, PrivilegedChannelForbidden) as exc:
            reason = str(exc)
            if publish is not None:
                try:
                    from rsg.core.events import NotConfiguredEncountered

                    publish(NotConfiguredEncountered(component=COMPONENT, what_to_set=getattr(exc, "what_to_set", str(exc))))
                except Exception:  # noqa: BLE001
                    pass
    if reason is not None:
        log.warning("vision spotter unavailable (%s): skills use their scripted finders", reason)
        return VisionAdvisor(None, cfg, frames=frames, publish=publish, latch=latch, usage_meter=usage_meter, unavailable_reason=reason)
    log.info("vision spotter: %s %s (frame width %d, %s, <= %d calls per decision)", getattr(client, "provider", "?"), getattr(client, "model", "?"), cfg.frame_width, cfg.image_format, cfg.max_calls_per_decision)
    return VisionAdvisor(client, cfg, frames=frames, publish=publish, latch=latch, usage_meter=usage_meter)


SPOTTER_EXTRA = "vision_spotter"
"""The key the runner's skill picker reads the spotter from (``rsg.runner.stack``)."""


def install_vision(
    context_extras: dict[str, Any],
    *,
    settings: Any,
    ruleset: Ruleset,
    body: Any,
    publish: Callable[[Any], Any] | None = None,
    latch: Any = None,
    usage_meter: Any = None,
    client: LlmClient | None = None,
) -> VisionAdvisor:
    """Build the advisor for a run and put it into the skills' context extras under both
    :data:`VISION_EXTRA` (the skills) and :data:`SPOTTER_EXTRA` (the skill picker's SPOTTER
    block). The frames come from ``body.last_frame`` (PixelBody); a body without frames
    (SimBody, StateBody) gets an advisor with no frame provider, which the skills skip."""
    if usage_meter is None:
        from rsg.llm.usage import UsageMeter

        usage_meter = UsageMeter()
    frames = pixel_frame_provider(body)
    if frames is None and client is None:
        # nothing to look at: no provider is built (no CLI probe, no login check)
        adv = VisionAdvisor(None, VisionAdvisorConfig.from_settings(settings), publish=publish, latch=latch, usage_meter=usage_meter, unavailable_reason="this body has no frames")
    else:
        try:
            adv = build_vision_advisor(settings, ruleset, frames=frames, publish=publish, latch=latch, usage_meter=usage_meter, client=client)
        except Exception as exc:  # noqa: BLE001 - the run goes on with the scripted finders
            log.exception("vision spotter could not be built")
            adv = VisionAdvisor(None, publish=publish, latch=latch, usage_meter=usage_meter, unavailable_reason=f"build failed: {exc}"[:200])
    context_extras[VISION_EXTRA] = adv
    context_extras[SPOTTER_EXTRA] = adv
    context_extras.setdefault("vision_usage", usage_meter)
    return adv


def attach_vision_advisor(stack: Any, *, advisor: VisionAdvisor | None = None, latch: Any = None, usage_meter: Any = None, client: LlmClient | None = None) -> VisionAdvisor:
    """Build (unless given) and put the advisor into ``stack.context_extras`` for every skill call.
    The frame provider is bound to the stack's raw body (a PixelBody's ``last_frame``)."""
    if advisor is None:
        raw = stack.lock.raw_body if hasattr(stack, "lock") else getattr(stack, "body", None)
        return install_vision(stack.context_extras, settings=stack.settings, ruleset=stack.ruleset, body=raw, publish=stack.bus.publish, latch=latch if latch is not None else getattr(stack, "limit_latch", None), usage_meter=usage_meter, client=client)
    stack.context_extras[VISION_EXTRA] = advisor
    stack.context_extras[SPOTTER_EXTRA] = advisor
    return advisor


__all__ = ["COMPONENT", "IMAGE_PROVIDERS", "SPOTTER_EXTRA", "VISION_EXTRA", "install_vision", "attach_vision_advisor", "build_vision_advisor", "build_vision_client", "vision_provider_name"]
