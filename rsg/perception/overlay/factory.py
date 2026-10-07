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

from rsg.core.assets import LANG_PATH, AssetSource, JarAssetSource, launcher_sounds_json
from rsg.core.body import ObservationSource
from rsg.core.config import Settings
from rsg.core.knowledge import FactBase

from ..calibration.store import CalibrationRecord, CalibrationStore
from .base import OverlayContext
from .geometry import GeometryState, shared_geometry_state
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


def sound_events_from_jar(jar_path: Path | str, *, assets_dir: Path | str | None = None) -> SoundEventIndex | None:
    """The subtitle -> sound-event index from ``sounds.json`` (None when it cannot be found).

    The jar's own ``sounds.json`` wins; the 1.16.1 jar has none, so it is then read from the
    launcher asset index next to the jar (``paths.launcher_assets_dir`` / ``assets_dir``, default
    ``<jar>/../../../assets``; :func:`rsg.core.assets.launcher_sounds_json`). The index is shared
    by every 1.16.x, so events whose subtitle key is not in the 1.16.1 jar's ``en_us.json``
    (``piglin_brute``, 1.16.2) are dropped; without the jar's language table the index is not used.
    Without an index subtitle keys fall back to the subtitle-key stem (see rsg.perception.overlay.subtitles).
    """
    try:
        with zipfile.ZipFile(Path(jar_path).expanduser()) as z:
            names = set(z.namelist())
            sounds = json.loads(z.read(SOUNDS_JSON)) if SOUNDS_JSON in names else None
            lang = json.loads(z.read(LANG_PATH)) if LANG_PATH in names else None
    except (KeyError, OSError, ValueError, zipfile.BadZipFile):
        return None
    if sounds is None:
        if not isinstance(lang, dict):
            return None
        sounds = launcher_sounds_json(jar_path, assets_dir)
        if sounds is None:
            return None
        sounds = {ev: spec for ev, spec in sounds.items() if not (isinstance(spec, dict) and isinstance(spec.get("subtitle"), str) and spec["subtitle"] not in lang)}
    return SoundEventIndex.from_sounds_json(sounds) if isinstance(sounds, dict) else None


def overlay_context_from_settings(
    settings: Settings,
    *,
    facts: FactBase | None = None,
    machine_id: str | None = None,
    calibration: CalibrationRecord | None = None,
    geometry: GeometryState | None = None,
) -> tuple[OverlayContext, AssetSource]:
    """Context from the user's jar and calibration store. Raises NotConfigured without a jar.

    The capture geometry is shared with every other context built for the same ``settings``
    object (the HUD / GUI factory's; :func:`~rsg.perception.overlay.geometry.shared_geometry_state`)
    unless ``geometry`` is given.
    """
    assets = JarAssetSource(settings.paths.client_jar_path)
    record = calibration or CalibrationStore.from_settings(settings, machine_id).load(settings.client)
    geo = geometry if geometry is not None else shared_geometry_state(settings, machine_id)
    return OverlayContext.from_assets(assets, record, facts=facts, profile=settings.client, geometry=geo), assets


def overlay_sources_from_settings(
    settings: Settings,
    *,
    facts: FactBase | None = None,
    machine_id: str | None = None,
    calibration: CalibrationRecord | None = None,
    geometry: GeometryState | None = None,
) -> list[ObservationSource]:
    """All overlay sources for a PixelBody. Raises NotConfigured until the client jar is set.

    Their capture geometry is shared with the HUD / GUI sources built for the same ``settings``.
    """
    ctx, assets = overlay_context_from_settings(settings, facts=facts, machine_id=machine_id, calibration=calibration, geometry=geometry)
    jar = settings.paths.client_jar_path
    events = sound_events_from_jar(jar, assets_dir=settings.paths.launcher_assets_dir) if jar is not None else None
    return build_overlay_sources(ctx, assets, events)
