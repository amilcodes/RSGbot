"""PixelBody events (namespaced ``body_pixel.*`` kinds) and reason codes."""

from typing import ClassVar

from rsg.core.events import Event
from rsg.core.outcome import register_reason_codes

REASON_NAMESPACE = "pixel"

register_reason_codes(
    REASON_NAMESPACE,
    {
        "focus_lost": "the game window lost focus; the batch was aborted and keys released",
        "killed": "the operator kill switch disabled input",
        "window_changed": "the game window moved, resized or closed",
        "facing_unknown": "the F3 facing could not be read for an absolute look",
        "look_residual": "the camera did not reach the requested facing within tolerance",
        "not_in_game": "the camera or the key needs the in-game view, but a screen is open (or the screen is unread)",
        "widget_not_visible": "the widget or slot is not among the current screen's widgets",
        "recipe_book_closed": "recipe-book crafting needs the recipe book open",
        "cannot_close": "the open screen cannot be closed by the body (death, title, loading or unread)",
        "cannot_pause": "the world cannot be paused from the current screen",
        "not_paused": "resume was requested but no pause screen is shown",
        "hold_limit": "the requested hold exceeds input.max_key_hold_s",
        "drop_stack_unsafe": "drop-stack needs Command+Q on macOS, which quits the client",
        "out_of_frame": "the target pixel lies outside the frame (or the game window)",
        "fov_dynamic": "screen aiming refused while sprint or use is held (the rendered FOV is scaled)",
        "screen_not_opened": "the screen the key should open is not shown after the key press",
    },
)


class UnexpectedPause(Event):
    """A pause screen appeared that the PauseController did not request (lost focus auto-pause)."""

    kind: ClassVar[str] = "body_pixel.unexpected_pause"
    screen: str
    clock_paused: bool


class SelfTestCompleted(Event):
    kind: ClassVar[str] = "body_pixel.selftest"
    ok: bool
    phase: str
    passed: list[str]
    failed: list[str]
    skipped: list[str]


class AimCalibrated(Event):
    kind: ClassVar[str] = "body_pixel.aim_calibrated"
    counts_per_degree_yaw: float
    counts_per_degree_pitch: float
    residual_deg: float | None


__all__ = ["AimCalibrated", "REASON_NAMESPACE", "SelfTestCompleted", "UnexpectedPause"]
