"""Pixel perception (core-owned package marker). Subpackages are owned by modules:

    text/, overlay/, calibration/   M03 perception_overlay   (F3, pie chart, subtitles, chat, boss bar, death)
    hud/, gui/                      M04 perception_hud_gui   (HUD, screens, slots, widgets, settings check)
    detector/, vision/              M05 perception_detector  (learned detector, classical CV, eye tracker, hazards)

Every source implements rsg.core.body.ObservationSource and emits CHANNEL_PAYLOAD types
with PIXEL_* provenance. Perception never imports bodies, skills or the supervisor.
"""
