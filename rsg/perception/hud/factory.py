"""Builders: the HUD and SCREEN sources for a PixelBody / HybridBody from :class:`~rsg.core.config.Settings`.

``hud_gui_sources_from_settings(settings)`` (the entry point the hybrid body loads as
``rsg.perception.hud:hud_gui_sources_from_settings``) opens the user's 1.16.1 client jar
(``paths.client_jar_path``; unset raises ``NotConfigured``, a wrong version
``AssetVersionMismatch``), loads the overlay calibration record (capture geometry) and
the HUD / GUI calibration record (layout overrides, captured icons) for this machine
and client profile, builds the icon library from the jar's item models and textures,
and returns ``[HudSource, ScreenSource]`` sharing one :class:`HudGuiContext`.
"""

from __future__ import annotations

from rsg.core.availability import Availability, HealthReport
from rsg.core.body import ObservationSource
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase

from ..calibration.store import CalibrationRecord, CalibrationStore
from ..gui.source import ScreenSource
from ..overlay.geometry import GeometryState, shared_geometry_state
from ..text.font import BitmapFont
from ..text.lexicon import LangLexicon
from .calibration import HudGuiCalibration, HudGuiCalibrationStore
from .context import HudGuiContext
from .icons import IconLibrary, vocabulary_from_facts
from .source import HudSource
from .textures import require_jar_textures

COMPONENT = "perception.hud_gui"


def hud_gui_context_from_settings(
    settings: Settings,
    *,
    facts: FactBase | None = None,
    machine_id: str | None = None,
    calibration: CalibrationRecord | None = None,
    hud_gui: HudGuiCalibration | None = None,
    geometry: GeometryState | None = None,
) -> HudGuiContext:
    """Context over the user's jar and calibration stores. Raises NotConfigured without a jar.

    The capture geometry (origin, GUI scale) is shared with the overlay sources built for the same
    ``settings`` object (:func:`~rsg.perception.overlay.geometry.shared_geometry_state`), unless
    ``geometry`` is given: HUD, screen, F3 and chat readers decide each frame's geometry once.
    """
    textures = require_jar_textures(settings.paths.client_jar_path)
    assets = textures.assets
    record = calibration or CalibrationStore.from_settings(settings, machine_id).load(settings.client)
    store = HudGuiCalibrationStore.from_settings(settings, machine_id or record.machine_id)
    hg = hud_gui or store.load(settings.client)
    library = IconLibrary.from_textures(textures, vocabulary_from_facts(facts), projection=hg.block_projection)
    store.load_icons(settings.client, library)
    return HudGuiContext(
        BitmapFont.from_assets(assets),
        textures,
        lexicon=LangLexicon.from_assets(assets),
        calibration=record,
        hud_gui=hg,
        library=library,
        facts=facts,
        profile=settings.client,
        geometry=geometry if geometry is not None else shared_geometry_state(settings, machine_id),
    )


def build_hud_gui_sources(ctx: HudGuiContext) -> list[ObservationSource]:
    """HudSource and ScreenSource over one shared context."""
    return [HudSource(ctx), ScreenSource(ctx)]


def hud_gui_sources_from_settings(
    settings: Settings,
    *,
    facts: FactBase | None = None,
    machine_id: str | None = None,
    calibration: CalibrationRecord | None = None,
    geometry: GeometryState | None = None,
) -> list[ObservationSource]:
    """``[HudSource, ScreenSource]`` for a PixelBody. Raises NotConfigured until the client jar is set."""
    return build_hud_gui_sources(hud_gui_context_from_settings(settings, facts=facts, machine_id=machine_id, calibration=calibration, geometry=geometry))


def availability(settings: Settings) -> HealthReport:
    """For ``rsg doctor``: whether HUD / GUI perception can be built here."""
    try:
        require_jar_textures(settings.paths.client_jar_path)
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=exc.what_to_set)
    except Exception as exc:  # a broken / wrong-version jar
        return HealthReport(component=COMPONENT, availability=Availability.UNAVAILABLE, detail=repr(exc))
    return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail="jar opens; HUD/GUI layouts not yet confirmed against a live client (practice mod)")
