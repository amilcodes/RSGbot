"""Settings for the practice client the live segments play on.

The live settings are the ``practice`` client profile (``ClientSettingsProfile.preset("practice")``,
rsg.core.config): GUI scale 3, a 1440x900 pt window (2880x1744 px content on Retina), FOV 110
(Quake Pro; 30 for eye alignment, switched through the options menu while paused), gamma 5.0,
fast graphics, no clouds / bobbing / entity shadows, mipmaps and biome blend 0, solid text
backgrounds everywhere, attack indicator on the hotbar, advanced tooltips, render distance 12,
mouse sensitivity 0.5, pause on lost focus OFF. Write it into the instance with the game closed:

    rsg settings apply --profile practice --game-dir "$HOME/Library/Application Support/minecraft-rsg-practice"

(the 2026-10-06 bring-up ran on client defaults: gamma 0, FOV 70, fancy graphics, a crosshair
attack indicator and 50 % text backgrounds; its aim gain can be re-keyed: ``rsg settings
rekey-aim --from-key 9da92b88039c871f --profile practice``). A missing aim gain or layout record
for the profile is measured before the first attempt (``rsg.runner.calibration_gate``). F3+Esc
pauses are used (validation fact V20 validated 50/50); FOV switches take an Esc-menu pause.

``RSG__*`` environment variables and ``--config`` still override every default here.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

PRACTICE_PROFILE_ENV: dict[str, str] = {
    "RSG__CLIENT__GUI_SCALE": "3",
    # 2026-10-07: the practice window is 1496x900 pt; the mod's frame export reports a 2992x1800 framebuffer
    # (was 1440x900 pt / 2880x1744). The calibration records are keyed by this size (re-measured on first use).
    "RSG__CLIENT__WINDOW_WIDTH": "2992",
    "RSG__CLIENT__WINDOW_HEIGHT": "1800",
    "RSG__CLIENT__GAMMA": "5.0",
    "RSG__CLIENT__FOV_NORMAL": "110",
    "RSG__CLIENT__RENDER_DISTANCE": "12",
    "RSG__CLIENT__MOUSE_SENSITIVITY": "0.5",
    "RSG__CLIENT__PAUSE_ON_LOST_FOCUS": "false",
    "RSG__RUN__PREFERRED_PAUSE_VARIANT": "f3_esc",
}
LIVE_PROFILES: dict[str, dict[str, str]] = {
    "practice": {},
    # rsg.core.config.PRACTICE_LEAN_RENDER: the render-cost options only; the look is practice's
    "practice_lean": {
        "RSG__CLIENT__RENDER_DISTANCE": "8",
        "RSG__CLIENT__MAX_FPS": "60",  # 2026-10-08: 30 made each frozen look-around view ~115 ms (8 views ~0.9 s of visible spinning)
        "RSG__CLIENT__ENTITY_DISTANCE_SCALING": "1.0",
        "RSG__CLIENT__PARTICLES": "minimal",
    },
}
"""The live settings per client profile, on top of :data:`PRACTICE_PROFILE_ENV`. A named profile's
own keys are SET (not defaulted): a child started for a lean instance must not inherit a parent's
``RSG__CLIENT__RENDER_DISTANCE=12``. The profile must match the instance's options.txt
(``rsg instances status`` shows it; ``rsg.practice.instances.detect_profile``)."""

DEFAULT_CLIENT_JAR = Path.home() / "Library" / "Application Support" / "minecraft" / "versions" / "1.16.1" / "1.16.1.jar"


def live_env(base: Mapping[str, str] | None = None, *, profile: str | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    if profile is not None:
        if profile not in LIVE_PROFILES:
            raise ValueError(f"unknown live profile {profile!r} (one of {sorted(LIVE_PROFILES)})")
        for k in {key for vals in LIVE_PROFILES.values() for key in vals}:
            env.pop(k, None)  # inherited render-cost values belong to whichever profile the parent ran
        env.update(LIVE_PROFILES[profile])
    for k, v in PRACTICE_PROFILE_ENV.items():
        env.setdefault(k, v)
    if "RSG__PATHS__CLIENT_JAR_PATH" not in env and DEFAULT_CLIENT_JAR.exists():
        env["RSG__PATHS__CLIENT_JAR_PATH"] = str(DEFAULT_CLIENT_JAR)
    return env


def live_settings(config: Path | None = None, env: Mapping[str, str] | None = None, *, profile: str | None = None):  # noqa: ANN201
    from rsg.core.config import Settings

    return Settings.load(config, env=live_env(env, profile=profile))


__all__ = ["DEFAULT_CLIENT_JAR", "LIVE_PROFILES", "PRACTICE_PROFILE_ENV", "live_env", "live_settings"]
