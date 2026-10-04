"""M08 HybridBody: the Mineflayer actuator with per-channel STATE_LOS or pixel perception.

Stage two of the build plan (the perception ladder): the bot acts through the bridge while some
channels come from pixel perception of a real 1.16.1 client mirroring the bot, and the rest stay
line-of-sight state. Entry point (``rsg.core.registry``)::

    build_hybrid_body(settings, ruleset, clock, bus, pixel_channels, *tokens) -> ComposedBody

Pixel sources are loaded lazily by name from the perception modules (so this package has no
import-time dependency on them) or injected with ``pixel_sources=``; the mirror client's frames
come from ``frame_source=`` or the shell's capture factory. Anything missing raises
``NotConfigured``: the mirror client (``bridge.mirror_client``), the client jar the overlay
parsers need, the capture shell. Pixel sources must carry PIXEL_* provenance.

Mirror kinds (``mirror=``):

* ``"spectate"`` (default): a real client attached with ``/spectate`` (``mirror_player=``, sent
  by the bridge over RCON). A spectating 1.16.1 client renders the bot's view, F3, pie chart,
  sounds, chat and boss bars, but NOT the bot's hearts / hunger / hotbar (spectator HUD), its
  inventory or container screens and cursor, or its death screen. Swapping HUD, SCREEN or DEATH
  to pixels therefore raises ``NotConfigured("hybrid.mirror_protocol")``; the ladder for this
  mirror is :data:`SPECTATE_LADDER_ORDER`.
* ``"protocol"``: a read-only protocol mirror that re-serves the bot's own packets to an offline
  client, so it draws the bot's HUD, screens and cursor (the research's teacher-mirror pattern).
  It is not built: it needs an injected ``frame_source=`` that provides those frames, otherwise
  ``NotConfigured("hybrid.mirror_protocol")``.
"""

from collections.abc import Iterable, Mapping
from typing import Any, Callable, Literal

from rsg.core.availability import untested
from rsg.core.body import BodyKind, ComposedBody, FrameSource, ObservationSource
from rsg.core.clock import GameClock
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation, NotConfigured
from rsg.core.events import EventBus
from rsg.core.input_policy import InputPolicy
from rsg.core.knowledge import FactBase
from rsg.core.observation import ObsChannel
from rsg.core.provenance import PIXEL_PROVENANCES
from rsg.core.registry import load_factory
from rsg.core.ruleset import CapabilityToken, Ruleset

from ..state import (
    STATE_CHANNELS,
    BridgeTickSource,
    StateBodyTuning,
    SubtitleCatalog,
    build_state_parts,
    refuse_ruleset,
    remember_parts,
    state_capabilities,
)
from ..state.cursor import STATE_BODY_WIDGETS
from ..state.transport import Transport
from .ladder import (
    LADDER_ORDER,
    MIRROR_GUI_CHANNELS,
    SPECTATE_LADDER_ORDER,
    LadderVerdict,
    RungResult,
    drop_interval,
    evaluate_ladder,
    ladder_plan,
    rung_holds,
    wilson_interval,
)

PIXEL_SWAPPABLE: frozenset[ObsChannel] = frozenset(STATE_CHANNELS) | {ObsChannel.AUDIO}
"""Channels a hybrid body can take from pixels (HUD, SCREEN and DEATH only with a protocol mirror)."""

SPECTATOR_VISIBLE: frozenset[ObsChannel] = PIXEL_SWAPPABLE - MIRROR_GUI_CHANNELS
"""Channels a ``/spectate`` mirror client can show."""

MirrorKind = Literal["spectate", "protocol"]

PixelFamily = Callable[[Settings, Ruleset, EventBus, FactBase], list[ObservationSource]]


def _overlay_family(settings: Settings, ruleset: Ruleset, bus: EventBus, facts: FactBase) -> list[ObservationSource]:
    fn = load_factory("rsg.perception.overlay:overlay_sources_from_settings")
    return list(fn(settings, facts=facts))


def _detector_family(settings: Settings, ruleset: Ruleset, bus: EventBus, facts: FactBase) -> list[ObservationSource]:
    fn = load_factory("rsg.perception.detector:build_detector_sources")
    return list(fn(settings, facts, publish=bus.publish).all())


@untested("written against the M04 entry point named in docs/modules/body_state.md; M04 is not built yet")
def _hud_gui_family(settings: Settings, ruleset: Ruleset, bus: EventBus, facts: FactBase) -> list[ObservationSource]:
    fn = load_factory("rsg.perception.hud:hud_gui_sources_from_settings")
    return list(fn(settings, facts=facts))


@untested("written against the M07 audio entry point named in docs/modules/body_state.md; not built yet")
def _audio_family(settings: Settings, ruleset: Ruleset, bus: EventBus, facts: FactBase) -> list[ObservationSource]:
    fn = load_factory("rsg.shell.audio:audio_source_from_settings")
    return [fn(settings)]


PIXEL_FAMILIES: dict[str, tuple[frozenset[ObsChannel], PixelFamily]] = {
    "perception_overlay": (
        frozenset({ObsChannel.F3, ObsChannel.PIE_CHART, ObsChannel.SUBTITLES, ObsChannel.CHAT, ObsChannel.BOSSBAR, ObsChannel.DEATH}),
        _overlay_family,
    ),
    "perception_detector": (frozenset({ObsChannel.DETECTIONS, ObsChannel.HAZARDS, ObsChannel.EYE_TRACK}), _detector_family),
    "perception_hud_gui": (frozenset({ObsChannel.HUD, ObsChannel.SCREEN}), _hud_gui_family),
    "shell_audio": (frozenset({ObsChannel.AUDIO}), _audio_family),
}
"""Lazily loaded pixel-source families (module, entry point) per channel group."""

MIRROR_FRAME_FACTORY = "rsg.shell.capture:frame_source_from_settings"


def load_pixel_sources(
    channels: frozenset[ObsChannel], settings: Settings, ruleset: Ruleset, bus: EventBus, facts: FactBase
) -> dict[ObsChannel, ObservationSource]:
    """Import the needed perception families and pick their sources for ``channels``."""
    out: dict[ObsChannel, ObservationSource] = {}
    for family, (covers, loader) in PIXEL_FAMILIES.items():
        wanted = channels & covers
        if not wanted:
            continue
        try:
            sources = loader(settings, ruleset, bus, facts)
        except (ImportError, AttributeError) as exc:
            raise NotConfigured(
                f"hybrid.{family}",
                f"pixel perception for {sorted(c.value for c in wanted)} is not built yet ({exc}); "
                "inject pixel_sources= or build the perception module",
            ) from exc
        for src in sources:
            if src.channel in wanted:
                out[src.channel] = src
    missing = channels - set(out)
    if missing:
        raise NotConfigured("hybrid.pixel_sources", f"no pixel source for {sorted(c.value for c in missing)}")
    return out


@untested("needs a real client mirroring the bot and the M07 capture shell")
def _mirror_frames(settings: Settings) -> FrameSource:
    try:
        fn = load_factory(MIRROR_FRAME_FACTORY)
    except (ImportError, AttributeError) as exc:
        raise NotConfigured(
            "hybrid.mirror_frames", f"capture of the mirror client is not available ({exc}); inject frame_source="
        ) from exc
    return fn(settings)


def build_hybrid_body(
    settings: Settings,
    ruleset: Ruleset,
    clock: GameClock,
    bus: EventBus,
    pixel_channels: Iterable[ObsChannel | str],
    *tokens: CapabilityToken,
    transport: Transport | None = None,
    pixel_sources: Mapping[ObsChannel, ObservationSource] | Iterable[ObservationSource] | None = None,
    frame_source: FrameSource | None = None,
    facts: FactBase | None = None,
    tuning: StateBodyTuning | None = None,
    tick_source: BridgeTickSource | None = None,
    freeze: bool = False,
    subtitles: Callable[[], SubtitleCatalog] | None = None,
    mirror_player: str | None = None,
    mirror: MirrorKind = "spectate",
) -> ComposedBody:
    """Mineflayer actuator + STATE_LOS sources, except ``pixel_channels`` from the mirror client."""
    refuse_ruleset(ruleset, "hybrid")
    channels = frozenset(ObsChannel(c) for c in pixel_channels)
    unknown = channels - PIXEL_SWAPPABLE
    if unknown:
        raise ValueError(f"channels {sorted(c.value for c in unknown)} cannot be swapped to pixels")
    if mirror not in ("spectate", "protocol"):
        raise ValueError("mirror must be 'spectate' or 'protocol'")
    if channels and mirror == "spectate" and channels & MIRROR_GUI_CHANNELS:
        raise NotConfigured(
            "hybrid.mirror_protocol",
            f"a /spectate mirror cannot show the bot's {sorted(c.value for c in channels & MIRROR_GUI_CHANNELS)} "
            "(spectator HUD, no inventory, screens, cursor or death screen); these need the protocol mirror, "
            "which is not built (inject frame_source= with mirror='protocol')",
            doc="docs/modules/body_state.md",
        )
    if channels and mirror == "protocol" and frame_source is None:
        raise NotConfigured(
            "hybrid.mirror_protocol",
            "the protocol mirror (an offline client fed the bot's own packets) is not built; inject its frame_source=",
            doc="docs/modules/body_state.md",
        )
    if mirror_player is not None and mirror != "spectate":
        raise ValueError("mirror_player attaches a /spectate mirror; it does not apply to the protocol mirror")
    facts = facts if facts is not None else FactBase.load_core()
    parts = build_state_parts(
        settings, ruleset, bus, *tokens, transport=transport, facts=facts, tuning=tuning, freeze=freeze, subtitles=subtitles
    )
    if tick_source is not None:
        tick_source.bind(parts.client)

    pixel: dict[ObsChannel, ObservationSource] = {}
    if channels:
        if not settings.bridge.mirror_client:
            raise NotConfigured(
                "hybrid.mirror_client",
                "pixel channels need a real 1.16.1 client mirroring the bot: set bridge.mirror_client and run it",
                config_key="bridge.mirror_client",
                doc="docs/ENABLING.md#mineflayer-bridge",
            )
        if pixel_sources is None:
            pixel = load_pixel_sources(channels, settings, ruleset, bus, facts)
        else:
            given = dict(pixel_sources) if isinstance(pixel_sources, Mapping) else {s.channel: s for s in pixel_sources}
            pixel = {ch: src for ch, src in given.items() if ch in channels}
            missing = channels - set(pixel)
            if missing:
                raise NotConfigured("hybrid.pixel_sources", f"no pixel source injected for {sorted(c.value for c in missing)}")
        for ch, src in pixel.items():
            if src.channel is not ch:
                raise ContractViolation(f"pixel source {src.source_id} serves {src.channel.value}, not {ch.value}")
            if src.provenance not in PIXEL_PROVENANCES:
                raise ContractViolation(f"pixel source {src.source_id} has provenance {src.provenance.value}, not a pixel one")
        if frame_source is None:
            frame_source = _mirror_frames(settings)
        if mirror_player is not None:
            client = parts.client

            async def attach_mirror() -> None:
                await client.call("mirror_attach", player=mirror_player)

            parts.actuator.post_connect.append(attach_mirror)

    sources: list[Any] = [s for s in parts.sources if s.channel not in channels] + [pixel[ch] for ch in sorted(pixel, key=lambda c: c.value)]
    all_channels = frozenset(s.channel for s in sources)
    caps = state_capabilities(BodyKind.HYBRID, all_channels, freeze=freeze, has_frames=bool(channels)).model_copy(
        update={"has_audio": ObsChannel.AUDIO in channels}
    )
    body = ComposedBody(
        kind=BodyKind.HYBRID,
        capabilities=caps,
        actuator=parts.actuator,
        sources=sources,
        clock=clock,
        frame_source=frame_source if channels else None,
        input_policy=InputPolicy.for_ruleset(ruleset),
        known_widgets=STATE_BODY_WIDGETS,
    )
    remember_parts(body, parts)
    return body


__all__ = [
    "LADDER_ORDER",
    "MIRROR_GUI_CHANNELS",
    "LadderVerdict",
    "MirrorKind",
    "PIXEL_FAMILIES",
    "PIXEL_SWAPPABLE",
    "RungResult",
    "SPECTATE_LADDER_ORDER",
    "SPECTATOR_VISIBLE",
    "build_hybrid_body",
    "drop_interval",
    "evaluate_ladder",
    "ladder_plan",
    "load_pixel_sources",
    "rung_holds",
    "wilson_interval",
]
