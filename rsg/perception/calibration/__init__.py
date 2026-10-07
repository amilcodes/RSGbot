"""Per-machine perception calibration (M03 perception_overlay).

    layout.OverlayLayout        1.16.1 HUD geometry defaults (F3, chat, subtitles, boss bar, death, pie)
    store.CalibrationStore      JSON records keyed by machine id + ClientSettingsProfile.calibration_key()
    store.bastion_threshold     V09 entity-counter threshold (validated calibration, else fact base)
    store.pie_spawner_policy    V10 pie-chart spawner policy (calibration, else fact base)
    geometry                    window title bar, pause-menu dim (detect / invert)
    probe                       GUI scale + origin from the F3 first line
"""

from .layout import (
    ActionBarLayout,
    BossBarLayout,
    ChatLayout,
    DeathScreenLayout,
    F3Layout,
    OverlayLayout,
    ParserPolicy,
    PauseDimLayout,
    PieLayout,
    PlausibilityLimits,
    SubtitleLayout,
)
from .geometry import TITLE_BAR_CANDIDATES_PX, detect_title_bar, dim_pixels, dim_present, undim
from .store import (
    MACHINE_ID_ENV,
    MACHINE_ID_FILE_ENV,
    SCHEMA_VERSION,
    BastionCalibration,
    BossBarCalibration,
    CalibrationMismatch,
    CalibrationRecord,
    CalibrationStore,
    GlyphCalibration,
    PieCalibration,
    ThresholdLookup,
    bastion_threshold,
    default_machine_id,
    machine_id_file,
    pie_spawner_policy,
)

__all__ = [
    "TITLE_BAR_CANDIDATES_PX",
    "detect_title_bar",
    "dim_pixels",
    "dim_present",
    "undim",
    "ActionBarLayout",
    "BastionCalibration",
    "BossBarCalibration",
    "BossBarLayout",
    "CalibrationMismatch",
    "CalibrationRecord",
    "CalibrationStore",
    "ChatLayout",
    "DeathScreenLayout",
    "F3Layout",
    "GlyphCalibration",
    "MACHINE_ID_ENV",
    "MACHINE_ID_FILE_ENV",
    "OverlayLayout",
    "ParserPolicy",
    "PauseDimLayout",
    "PieCalibration",
    "PieLayout",
    "PlausibilityLimits",
    "SCHEMA_VERSION",
    "SubtitleLayout",
    "ThresholdLookup",
    "bastion_threshold",
    "default_machine_id",
    "machine_id_file",
    "pie_spawner_policy",
]
