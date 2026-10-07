"""M08 body_state: the line-of-sight Mineflayer StateBody (rehearsal, teacher, validation, training).

Privileged by construction: building it needs ``MINEFLAYER_STATE_LOS`` and ``INPUT_PROTOCOL``
capability tokens (``Ruleset.require`` refuses them in ruleset runs) and the import guard refuses
this package in a ruleset AGENT process. Entry point (``rsg.core.registry``)::

    build_state_body(settings, ruleset, clock, bus, *tokens) -> ComposedBody

The body is a ``ComposedBody`` of STATE_LOS sources (one per channel, exact ``CHANNEL_PAYLOAD``
types, the pixel body's None fields) over the Node bridge's line-of-sight snapshots, plus a
:class:`StateActuator` with keyboard-and-mouse semantics. ``body.start()`` connects to the bridge
(``NotConfigured`` when none answers) and returns once a world tick is known (``Unavailable`` if the
bot never spawns), so a ``GameClock`` started right after it anchors on the exact world age.
Readings fail closed: a lost or silent bridge gives UNAVAILABLE, never the last snapshot. Pass
``teacher=True`` (and a ``MINEFLAYER_STATE_FULL``
token) for the teacher variant whose snapshots carry privileged labels for
:class:`~rsg.bodies.state.recorder.TeacherRecorder`.
"""

import weakref
from dataclasses import dataclass
from typing import Callable

from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody
from rsg.core.clock import GameClock, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.events import EventBus
from rsg.core.input_policy import PIE_DIGITS, Chord, InputPolicy
from rsg.core.knowledge import FactBase
from rsg.core.observation import ObsChannel
from rsg.core.registry import check_body_allowed
from rsg.core.ruleset import CapabilityToken, Ruleset

from .actuator import ActionRecord, StateActuator
from .client import BridgeActionFailed, BridgeError, StateBridgeClient, TeacherBridgeClient
from .constants import PROPOSED_FACTS, StateBodyTuning, fact_num
from .cursor import STATE_BODY_WIDGETS, GuiGeometry
from .protocol import PROTOCOL_VERSION, WireSnapshot, session_config
from .sources import STATE_CHANNELS, SnapshotHub, StateSource, build_state_sources
from .subtitles import SubtitleCatalog
from .ticks import BridgeTickSource
from .transport import MemoryTransport, Transport, WebSocketTransport

STATE_CHORDS: frozenset[Chord] = frozenset(
    {Chord.F3, Chord.F3_B, Chord.F3_G, Chord.F3_H, Chord.F3_F, Chord.F3_SHIFT_F, Chord.F3_D, Chord.SHIFT_F3, *PIE_DIGITS}
)
"""Chords the bridge emulates (pause chords go through Body.pause/resume; denied chords are refused)."""


@dataclass
class StateParts:
    """Everything a state or hybrid body is composed of (kept for the runner, recorder and tests)."""

    client: StateBridgeClient
    actuator: StateActuator
    hub: SnapshotHub
    sources: list[StateSource]
    geometry: GuiGeometry
    facts: FactBase
    tuning: StateBodyTuning
    freeze: bool


_PARTS: "weakref.WeakKeyDictionary[ComposedBody, StateParts]" = weakref.WeakKeyDictionary()


def parts_of(body: ComposedBody) -> StateParts:
    """The client / actuator / hub behind a body built by this package."""
    return _PARTS[body]


def remember_parts(body: ComposedBody, parts: StateParts) -> None:
    """Record the parts of a state or hybrid body for :func:`parts_of`."""
    _PARTS[body] = parts


def refuse_ruleset(ruleset: Ruleset, body_kind: str) -> None:
    """Raise ``PrivilegedChannelForbidden`` in ruleset runs, ``RulesetViolation`` where the registry forbids the body."""
    if ruleset.mode.is_ruleset:
        raise PrivilegedChannelForbidden(f"the {body_kind} body is privileged and cannot be built in a {ruleset.mode.value} run")
    check_body_allowed(body_kind, ruleset)


def build_state_parts(
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus,
    *tokens: CapabilityToken,
    transport: Transport | None = None,
    teacher: bool = False,
    facts: FactBase | None = None,
    tuning: StateBodyTuning | None = None,
    freeze: bool = False,
    subtitles: Callable[[], SubtitleCatalog] | None = None,
) -> StateParts:
    """Construct the capability-gated client, actuator and sources (no connection yet)."""
    if ruleset.mode.is_ruleset:
        raise PrivilegedChannelForbidden(f"the Mineflayer bridge cannot be used in a {ruleset.mode.value} run")
    tuning = tuning or StateBodyTuning()
    facts = facts if facts is not None else FactBase.load_core()
    c = settings.client
    geometry = GuiGeometry(c.window_width, c.window_height, c.gui_scale)
    config = session_config(
        fov_deg=c.fov_normal, width=c.window_width, height=c.window_height, f3_open=c.f3_open,
        entity_scaling=c.entity_distance_scaling, facts=facts, tuning=tuning,
    )
    if transport is None:
        transport = WebSocketTransport(
            f"ws://{settings.bridge.bridge_host}:{settings.bridge.bridge_port}", connect_timeout_s=tuning.connect_timeout_s
        )
    client_cls = TeacherBridgeClient if teacher else StateBridgeClient
    client = client_cls(
        *tokens, transport=transport, config=config, bus=bus,
        request_timeout_s=tuning.request_timeout_s, snapshot_rate_hz=tuning.snapshot_rate_hz,
    )
    if subtitles is None and settings.paths.client_jar_path is not None:
        jar, assets_dir = settings.paths.client_jar_path, settings.paths.launcher_assets_dir
        subtitles = lambda: SubtitleCatalog.from_jar(jar, assets_dir)  # noqa: E731 - lazily read the user's jar
    hub = SnapshotHub(client, facts=facts, tuning=tuning, geometry=geometry, subtitles=subtitles)
    actuator = StateActuator(client, geometry, request_timeout_s=tuning.request_timeout_s, spawn_timeout_s=tuning.spawn_timeout_s)
    return StateParts(client, actuator, hub, build_state_sources(hub), geometry, facts, tuning, freeze)


def state_capabilities(kind: BodyKind, channels: frozenset[ObsChannel], *, freeze: bool, has_frames: bool = False) -> BodyCapabilities:
    """Capabilities of a state or hybrid body (pause only with the Carpet freeze).

    ``exact_ticks``: every tick reported is an exact server world-age sample (``BridgeTickSource``),
    up to one time-packet interval old with the Mineflayer world.
    """
    return BodyCapabilities(
        kind=kind,
        channels=channels,
        has_frames=has_frames,
        has_audio=False,
        aim_at_screen=True,
        can_pause=freeze,
        pause_variants=frozenset({PauseVariant.ESC_MENU, PauseVariant.F3_ESC}) if freeze else frozenset(),
        exact_ticks=True,
        sync_stepping=False,
        real_cursor_gui=True,
        recipe_book=True,
        chords=STATE_CHORDS,
        max_actions_per_tick=1,
    )


def build_state_body(
    settings: Settings,
    ruleset: Ruleset,
    clock: GameClock,
    bus: EventBus,
    *tokens: CapabilityToken,
    transport: Transport | None = None,
    teacher: bool = False,
    facts: FactBase | None = None,
    tuning: StateBodyTuning | None = None,
    tick_source: BridgeTickSource | None = None,
    freeze: bool = False,
    subtitles: Callable[[], SubtitleCatalog] | None = None,
) -> ComposedBody:
    """The StateBody: LOS Mineflayer sources plus the Mineflayer actuator.

    ``freeze=True`` declares the pause capability (Carpet tick freeze on the server, issued by the
    bridge; untested live). ``tick_source`` is bound to the client so the run clock is exact.
    """
    refuse_ruleset(ruleset, "state")
    parts = build_state_parts(
        settings, ruleset, bus, *tokens, transport=transport, teacher=teacher, facts=facts,
        tuning=tuning, freeze=freeze, subtitles=subtitles,
    )
    if tick_source is not None:
        tick_source.bind(parts.client)
    body = ComposedBody(
        kind=BodyKind.STATE,
        capabilities=state_capabilities(BodyKind.STATE, frozenset(STATE_CHANNELS), freeze=freeze),
        actuator=parts.actuator,
        sources=parts.sources,
        clock=clock,
        frame_source=None,
        input_policy=InputPolicy.for_ruleset(ruleset),
        known_widgets=STATE_BODY_WIDGETS,
    )
    remember_parts(body, parts)
    return body


__all__ = [
    "PROPOSED_FACTS",
    "PROTOCOL_VERSION",
    "STATE_CHANNELS",
    "STATE_CHORDS",
    "ActionRecord",
    "BridgeActionFailed",
    "BridgeError",
    "BridgeTickSource",
    "MemoryTransport",
    "SnapshotHub",
    "StateActuator",
    "StateBodyTuning",
    "StateBridgeClient",
    "StateParts",
    "StateSource",
    "SubtitleCatalog",
    "TeacherBridgeClient",
    "WebSocketTransport",
    "WireSnapshot",
    "build_state_body",
    "build_state_parts",
    "fact_num",
    "parts_of",
    "refuse_ruleset",
    "remember_parts",
    "state_capabilities",
]
