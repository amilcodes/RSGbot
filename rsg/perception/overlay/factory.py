"""Builders for the six overlay ObservationSources.

``build_overlay_sources(ctx)`` returns F3Source, PieSource, SubtitleSource, ChatSource,
BossBarSource and DeathSource sharing one :class:`OverlayContext`.
``overlay_sources_from_settings(settings)`` is what the PixelBody (M07) calls: it opens
the user's 1.16.1 client jar (``paths.client_jar_path``; unset raises ``NotConfigured``,
a wrong version ``AssetVersionMismatch``), loads the calibration record for this
machine and client profile, and reads the boss-bar reference colours and the
``sounds.json`` sound-event index (subtitle keys -> sound events) from the jar.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from rsg.core.assets import AssetSource, JarAssetSource
from rsg.core.body import ObservationSource
from rsg.core.config import Settings
from rsg.core.knowledge import FactBase

from ..calibration.store import CalibrationRecord, CalibrationStore
from .base import OverlayContext
from .bossbar import BossBarSource, bar_reference_colours
from .chat import ChatSource
from .death import DeathSource
from .f3 import F3Source
from .pie import PieSource
from .subtitles import SoundEventIndex, SubtitleSource

SOUNDS_JSON = "assets/minecraft/sounds.json"


def build_overlay_sources(ctx: OverlayContext, assets: AssetSource | None = None, sound_events: SoundEventIndex | None = None) -> list[ObservationSource]:
    """The six overlay sources over one shared context."""
    refs = bar_reference_colours(assets, ctx.layout.bossbar) if assets is not None else None
    return [F3Source(ctx), PieSource(ctx), SubtitleSource(ctx, sound_events), ChatSource(ctx), BossBarSource(ctx, refs), DeathSource(ctx)]


def sound_events_from_jar(jar_path: Path | str) -> SoundEventIndex | None:
    """The subtitle -> sound-event index from the jar's ``sounds.json`` (None when it is missing).

    Without it subtitle keys fall back to the subtitle-key stem (see rsg.perception.overlay.subtitles).
    """
    try:
        with zipfile.ZipFile(Path(jar_path).expanduser()) as z:
            sounds = json.loads(z.read(SOUNDS_JSON))
    except (KeyError, OSError, ValueError, zipfile.BadZipFile):
        return None
    return SoundEventIndex.from_sounds_json(sounds) if isinstance(sounds, dict) else None


def overlay_context_from_settings(
    settings: Settings,
    *,
    facts: FactBase | None = None,
    machine_id: str | None = None,
    calibration: CalibrationRecord | None = None,
) -> tuple[OverlayContext, AssetSource]:
    """Context from the user's jar and calibration store. Raises NotConfigured without a jar."""
    assets = JarAssetSource(settings.paths.client_jar_path)
    record = calibration or CalibrationStore.from_settings(settings, machine_id).load(settings.client)
    return OverlayContext.from_assets(assets, record, facts=facts, profile=settings.client), assets


def overlay_sources_from_settings(
    settings: Settings,
    *,
    facts: FactBase | None = None,
    machine_id: str | None = None,
    calibration: CalibrationRecord | None = None,
) -> list[ObservationSource]:
    """All overlay sources for a PixelBody. Raises NotConfigured until the client jar is set."""
    ctx, assets = overlay_context_from_settings(settings, facts=facts, machine_id=machine_id, calibration=calibration)
    jar = settings.paths.client_jar_path
    events = sound_events_from_jar(jar) if jar is not None else None
    return build_overlay_sources(ctx, assets, events)
