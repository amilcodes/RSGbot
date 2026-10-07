"""Overlay perception (M03 perception_overlay): parsers and ObservationSources.

    f3.F3Source             F3 debug screen -> F3Readout (cross-checked; UNKNOWN on doubt)
    pie.PieSource           Shift+F3 profiler legend -> PieChart; spawner_signal (V10)
    subtitles.SubtitleSource subtitle box -> Subtitle(text, key = sound event, direction, age)
    chat.ChatSource         chat / system / action bar -> ChatLine(GameText); death-cause classifier
    bossbar.BossBarSource   boss bar name + fraction (dragon HP via dragon_hp)
    death.DeathSource       death screen title + message -> DeathInfo
    factory                 build_overlay_sources / overlay_sources_from_settings
    geometry                FrameGeometry, GeometryState: one capture-geometry decision per frame (shared with HUD / GUI)
    synth                   synthetic overlay screens (tests, calibration probes)

All sources use provenance PIXEL_OVERLAY and share one :class:`OverlayContext`.
"""

from .base import OverlayContext, OverlaySource
from .bossbar import BAR_COLOURS, DRAGON_BAR_COLOUR, BossBarReader, BossBarSource, bar_reference_colours, dragon_hp
from .chat import (
    CHAT_TEMPLATE_KEY,
    DRAGON_NAME_KEY,
    LANG_SOURCE_PREFIX,
    SET_SPAWN_KEY,
    ChatReader,
    ChatSource,
    MessageRecogniser,
    RecognisedMessage,
    classify_death,
)
from .death import DeathScreenReader, DeathSource
from .f3 import BastionCheck, DimEndProof, F3Lines, F3Parse, F3Reader, F3Source, TextLine, bastion_check, lines_from_strings, parse_f3
from .geometry import FrameGeometry, GeometryState, shared_geometry_state
from .factory import build_overlay_sources, overlay_context_from_settings, overlay_sources_from_settings, sound_events_from_jar
from .pie import PieLegend, PieReader, PieSource, SpawnerSignal, parse_pie, spawner_signal
from .subtitles import SoundEventIndex, SubtitleLine, SubtitleReader, SubtitleSource, normalise_subtitle_key

__all__ = [
    "BAR_COLOURS",
    "DRAGON_BAR_COLOUR",
    "BastionCheck",
    "BossBarReader",
    "BossBarSource",
    "CHAT_TEMPLATE_KEY",
    "ChatReader",
    "ChatSource",
    "DRAGON_NAME_KEY",
    "DimEndProof",
    "DeathScreenReader",
    "DeathSource",
    "F3Lines",
    "FrameGeometry",
    "GeometryState",
    "LANG_SOURCE_PREFIX",
    "F3Parse",
    "F3Reader",
    "F3Source",
    "MessageRecogniser",
    "OverlayContext",
    "OverlaySource",
    "PieLegend",
    "PieReader",
    "PieSource",
    "RecognisedMessage",
    "SET_SPAWN_KEY",
    "SoundEventIndex",
    "SpawnerSignal",
    "SubtitleLine",
    "SubtitleReader",
    "SubtitleSource",
    "TextLine",
    "bar_reference_colours",
    "bastion_check",
    "build_overlay_sources",
    "classify_death",
    "dragon_hp",
    "lines_from_strings",
    "normalise_subtitle_key",
    "overlay_context_from_settings",
    "overlay_sources_from_settings",
    "parse_f3",
    "parse_pie",
    "shared_geometry_state",
    "sound_events_from_jar",
    "spawner_signal",
]
