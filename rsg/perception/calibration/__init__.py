"""Per-machine perception calibration (M03 perception_overlay).

    layout.OverlayLayout        1.16.1 HUD geometry defaults (F3, chat, subtitles, boss bar, death, pie)
    store.CalibrationStore      JSON records keyed by machine id + ClientSettingsProfile.calibration_key()
    store.bastion_threshold     V09 entity-counter threshold (validated calibration, else fact base)
    store.pie_spawner_policy    V10 pie-chart spawner policy (calibration, else fact base)
"""

from .layout import (
    ActionBarLayout,
    BossBarLayout,
    ChatLayout,
    DeathScreenLayout,
    F3Layout,
    OverlayLayout,
    ParserPolicy,
    PieLayout,
    PlausibilityLimits,
    SubtitleLayout,
)
from .store import (
    MACHINE_ID_ENV,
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
    pie_spawner_policy,
)

__all__ = [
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
    "OverlayLayout",
    "ParserPolicy",
    "PieCalibration",
    "PieLayout",
    "PlausibilityLimits",
    "SCHEMA_VERSION",
    "SubtitleLayout",
    "ThresholdLookup",
    "bastion_threshold",
    "default_machine_id",
    "pie_spawner_policy",
]
