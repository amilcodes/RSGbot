"""HUD perception (M04 perception_hud_gui).

    layout.HudLayout            hotbar, status bars, XP, effects, crosshair geometry (calibratable)
    textures.TextureSource      jar textures + item models (JarTextureSource), core-asset adapter
    sprites                     sprite sheets, frame sampling, interval matching
    icons.IconLibrary           item icon templates (flat / tinted / 3-D block / captured) + IconMatcher
    blocks                      exact GUI renders of 3-D block items (model, display transform, GUI lighting)
    counts.CountReader          verified stack counts; slots.SlotReader -> SlotReading
    bars.StatusBarReader        hearts (all variants), hunger, armour, air, mount hearts
    indicators                  hotbar selection, offhand, XP, effects, attack indicator, overlays
    reader.HudReader            frame -> HudParse -> HudState
    source.HudSource            ObservationSource (HUD, PIXEL_HUD)
    context.HudGuiContext       shared state of the HUD and GUI readers
    calibration                 per-machine layout overrides and captured icons
    synth                       procedural assets and HUD renderer for tests

Entry point for bodies: :func:`hud_gui_sources_from_settings` (HudSource + ScreenSource).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rsg.core.body import ObservationSource
    from rsg.core.config import Settings

_EXPORTS: dict[str, str] = {
    "HudGuiCalibration": "calibration",
    "HudGuiCalibrationStore": "calibration",
    "BlockSample": "calibration",
    "capture_icon": "calibration",
    "fit_block_projection": "calibration",
    "BlockModel": "blocks",
    "render_block_gui": "blocks",
    "FrameGeometry": "context",  # one-wave alias of HudFrame (cleanup A2-3); removed in wave B
    "HudFrame": "context",
    "HudGuiContext": "context",
    "BlockProjection": "icons",
    "IconKind": "icons",
    "IconLibrary": "icons",
    "IconMatch": "icons",
    "IconMatcher": "icons",
    "ItemSpec": "icons",
    "ItemTemplate": "icons",
    "default_vocabulary": "icons",
    "vocabulary_from_facts": "icons",
    "HudLayout": "layout",
    "SpriteRef": "layout",
    "HudParse": "reader",
    "HudReader": "reader",
    "SlotAnalysis": "slots",
    "SlotReader": "slots",
    "HudSource": "source",
    "AssetTextureSource": "textures",
    "JarTextureSource": "textures",
    "TextureSource": "textures",
    "build_hud_gui_sources": "factory",
    "hud_gui_context_from_settings": "factory",
}


def hud_gui_sources_from_settings(settings: "Settings", **kw: Any) -> "list[ObservationSource]":
    """``[HudSource, ScreenSource]`` for a PixelBody / HybridBody. Raises NotConfigured until the client jar is set."""
    from .factory import hud_gui_sources_from_settings as build

    return build(settings, **kw)


__all__ = sorted([*_EXPORTS, "hud_gui_sources_from_settings"])


def __getattr__(name: str) -> Any:
    """Lazy exports (PEP 562): importing ``rsg.perception.hud.layout`` stays light, so the GUI
    package can use HUD geometry without an import cycle."""
    mod = _EXPORTS.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{mod}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
