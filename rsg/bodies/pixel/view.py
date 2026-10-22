"""What the PixelBody last saw, for its actuator and its frame hints.

The actuator needs the latest F3 facing (absolute looks, screen aiming), the screen state
(GUI clicks are mapped through ``ScreenState.widgets``; the camera only turns in game) and
the frame size; the detector sources need the ``perception.*`` view hints in
``Frame.meta``. :class:`PixelView` keeps those values with their wall-clock times so the
actuator can tell stale from fresh, and builds the meta dictionary the capture attaches to
each frame (hints describe the PREVIOUS frame's readings: one frame of lag, documented).

Invalidation: a facing is timed by the CAPTURE START of the frame it was read from, and every
relative mouse move the body sends stamps ``turned_wall`` (:meth:`PixelView.mark_turned`). A
facing read from pixels captured before ``turned_wall + turn_latency_s`` is invalid: it is
neither fresh for the actuator nor emitted as the ``perception.facing`` hint (a detection's
world bearing would be off by the whole turn). The position hint is left out while movement
keys are held (``moving``). Unknown stays None.

:func:`overlay_exclusion_rects` gives the animated overlay rectangles (F3 columns, HUD) that
the freeze test ignores. The scene detectors get only the HUD strip in
``perception.exclude_rects`` (:meth:`PixelView.hint_exclusion_rects`) plus
``perception.debug_screen``: they measure the F3 line boxes in each frame
(:func:`rsg.perception.vision.gui_mask.f3_line_rects`), so only the text is excluded, not the
half-frame columns (live 2026-10-09: the columns left 1-5 % of the view verified and masked
the crosshair). While the F3 state is still unknown the columns are sent as before.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from rsg.core.observation import F3Readout, Frame, ObsChannel, Observation, ScreenState, ScreenType
from rsg.core.units import Dimension, Facing, Vec3
from rsg.perception.calibration.layout import F3Layout
from rsg.perception.gui.screen import CURSOR_META_KEY
from rsg.perception.hud.layout import HudLayout
from rsg.perception.text.ink import auto_gui_scale
from rsg.perception.vision.hints import (
    META_DEBUG_SCREEN,
    META_DIMENSION,
    META_EXCLUDE,
    META_FACING,
    META_FOV,
    META_HITBOXES,
    META_POSITION,
    META_SCENE_VISIBLE,
    META_SNEAKING,
    META_LAVA_CELLS,
)

Rect = tuple[int, int, int, int]

CONTAINER_SCREENS: frozenset[ScreenType] = frozenset(
    {ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE, ScreenType.FURNACE, ScreenType.CHEST_SMALL, ScreenType.CHEST_LARGE}
)
PAUSE_SCREENS: frozenset[ScreenType] = frozenset({ScreenType.PAUSE_MENU, ScreenType.PAUSE_F3ESC})
SCENE_SCREENS: frozenset[ScreenType] = frozenset({ScreenType.IN_GAME, ScreenType.PAUSE_F3ESC})
"""Screens that leave the 3D view unobstructed."""

DEFAULT_F3_LINES: tuple[int, int] = (24, 18)
"""Lines assumed per F3 column (left, right) when the readout does not say (a generous mask)."""


def overlay_exclusion_rects(
    frame_size: tuple[int, int],
    gui_scale: int,
    *,
    f3_visible: bool | None,
    f3_lines: tuple[int, int] | None = None,
    hud: bool = True,
    f3_layout: F3Layout | None = None,
    hud_layout: HudLayout | None = None,
) -> list[Rect]:
    """Frame rectangles of the F3 columns (when visible or unknown) and the HUD strip."""
    w, h = frame_size
    s = max(1, int(gui_scale))
    lay = f3_layout or F3Layout()
    out: list[Rect] = []
    if f3_visible is not False:
        nl, nr = f3_lines or DEFAULT_F3_LINES
        for n, x0 in ((nl, 0), (nr, w // 2)):
            hh = min(h, (lay.top_y + n * lay.line_pitch + 1) * s)
            out.append((x0, 0, w - x0 if x0 else w // 2, hh))
    if hud:
        hl = hud_layout or HudLayout()
        sw, sh = -(-w // s), -(-h // s)
        left = hl.hotbar_left(sw) + hl.hotbar.offhand_left_dx
        width = 2 * hl.hotbar.half_width - 2 * hl.hotbar.offhand_left_dx
        top = sh - hl.hotbar.bottom - 3 * 10  # hearts / food / armour / air rows above the hotbar
        out.append((max(0, left * s), max(0, top * s), min(w, width * s), h - max(0, top * s)))
    return out


RENDER_FRAMES = 2.5
"""A turn or tap shows from the frame after the one being rendered when it arrives: wait this many of the
client's frames when that is longer than the configured settle (a cloud machine's software renderer at
~18 fps, 2026-10-22: the 80 ms settle read the frame from before each calibration turn)."""


@dataclass
class PixelView:
    """Latest pixel-derived state the PixelBody acts on. Unknown stays None."""

    fov_deg: float
    gui_scale: int | None = None
    wall: Callable[[], float] = time.monotonic
    facing: Facing | None = None
    facing_wall: float | None = None
    position: Vec3 | None = None
    dimension: Dimension | None = None
    f3_visible: bool | None = None
    f3_lines: tuple[int, int] | None = None
    screen: ScreenState | None = None
    screen_menu: str | None = None
    screen_wall: float | None = None
    frame_size: tuple[int, int] | None = None
    frame_wall: float | None = None
    cursor_px: tuple[float, float] | None = None
    cursor_centred: bool = False  # a screen opened and the client centred the cursor; the body has not moved it since
    hitboxes_on: bool | None = None
    lava_cells: list[tuple[int, int, int]] = field(default_factory=list)  # F3 targeted-fluid lava cells, newest first
    max_lava_cells: int = 32
    sneaking: Callable[[], bool | None] = field(default=lambda: None)
    moving: Callable[[], bool] = field(default=lambda: False)
    pause_requested: Any = None  # PauseVariant the body pressed last (None when running)
    pause_requested_wall: float | None = None
    pause_grace_s: float = 3.0  # a pause press older than this no longer explains a pause screen
    turned_wall: float | None = None  # last relative mouse move sent by the body
    turn_latency_s: float = 0.0  # pixels captured within this of a turn may still show the old facing
    input_wall: float | None = None  # last tapped key (hotbar, inventory, drop ...) sent by the body
    input_latency_s: float = 0.0  # pixels captured within this of a tap may not show its effect yet
    frame_period_s: Callable[[], float | None] = field(default=lambda: None)  # the client's current frame time, when known

    # -- updates ----------------------------------------------------------------------------------
    def update_frame(self, frame: Frame) -> None:
        self.frame_size = frame.size
        self.frame_wall = frame.wall
        if frame.gui_scale:
            self.gui_scale = frame.gui_scale

    def mark_input(self) -> None:
        """The body just tapped a key whose effect is rendered (hotbar selection, screens)."""
        self.input_wall = self.wall()

    def _latency(self, base: float) -> float:
        """``base``, or :data:`RENDER_FRAMES` of the client's frames when it renders slower."""
        period = self.frame_period_s() if base > 0 else None
        return max(base, RENDER_FRAMES * period) if period else base

    def turn_latency(self) -> float:
        return self._latency(self.turn_latency_s)

    def render_ready_at(self) -> float | None:
        """Earliest wall time at which a captured frame reflects every turn and tap sent so far."""
        ts = [t + lat for t, lat in ((self.turned_wall, self.turn_latency()), (self.input_wall, self._latency(self.input_latency_s))) if t is not None and lat > 0]
        return max(ts) if ts else None

    def mark_turned(self) -> None:
        """The body just sent relative mouse counts: earlier facings are invalid."""
        self.turned_wall = self.wall()

    def request_pause(self, variant: Any) -> None:
        """The body pressed the pause chord for ``variant`` (None: running again)."""
        self.pause_requested = variant
        self.pause_requested_wall = None if variant is None else self.wall()

    def pause_request_active(self) -> bool:
        """A pause press is pending or confirmed: pressed less than ``pause_grace_s`` ago, or
        still requested (the caller decides whether the clock being paused makes it current)."""
        if self.pause_requested is None:
            return False
        return self.pause_requested_wall is None or self.wall() - self.pause_requested_wall <= self.pause_grace_s

    @staticmethod
    def _captured_at(frame: Frame) -> float:
        """When the frame's pixels were captured (its wall minus the capture duration)."""
        ms = frame.meta.get("shell.capture_ms") if frame.meta else None
        return frame.wall - (float(ms) / 1000.0 if isinstance(ms, (int, float)) else 0.0)

    def update(self, obs: Observation, frame: Frame | None = None, *, seen: float | None = None) -> None:
        """Fold ``obs`` in. ``seen``: when its pixels were captured (default: ``frame``'s capture
        time, else now); the motor fast path passes its GUI-resolution frame's time."""
        now = self.wall()
        if seen is None:
            seen = self._captured_at(frame) if frame is not None else now
        if frame is not None:
            self.update_frame(frame)
        if ObsChannel.F3 in obs.readings:
            f3: F3Readout | None = obs.f3.value_or_none()
            if f3 is not None:
                self.f3_visible = True
                if f3.facing is not None:
                    self.facing, self.facing_wall = f3.facing, seen
                tf, tid = f3.targeted_fluid, f3.targeted_fluid_id
                if tf is not None and tid is not None and "lava" in tid:
                    cell = (int(tf.x), int(tf.y), int(tf.z))
                    self.lava_cells = [cell, *(c for c in self.lava_cells if c != cell)][: self.max_lava_cells]
                if f3.xyz is not None:
                    self.position = f3.xyz
                if f3.dimension is not None:
                    if self.dimension is not None and f3.dimension != self.dimension:
                        self.lava_cells = []  # cells are per dimension
                    self.dimension = f3.dimension
            elif obs.f3.detail == "F3 overlay not visible":
                self.f3_visible = False
        if ObsChannel.SCREEN in obs.readings:
            r = obs.screen
            st: ScreenState | None = r.value_or_none()
            if st is not None:
                self.set_screen(st, r.detail, now)

    def set_screen(self, st: ScreenState, detail: str | None = None, now: float | None = None) -> None:
        prev = self.screen.screen if self.screen is not None else None
        self.screen = st
        self.screen_menu = detail.split("=", 1)[1] if (detail and detail.startswith("menu=")) else st.screen.value
        self.screen_wall = self.wall() if now is None else now
        if st.screen is ScreenType.IN_GAME:
            self.cursor_px = None  # the camera captures the cursor
            self.cursor_centred = False
            if self.pause_requested is not None and (self.pause_requested_wall is None or self.screen_wall - self.pause_requested_wall > self.pause_grace_s):
                self.request_pause(None)  # the requested pause never took (or was left without the body)
        elif prev in (ScreenType.IN_GAME, None) and st.screen not in (ScreenType.IN_GAME, ScreenType.PAUSE_F3ESC) and self.cursor_px is None and self.frame_size:
            # opening a screen releases the mouse, which the client centres in the window
            w, h = self.frame_size
            self.cursor_px = (w / 2.0, h / 2.0)
            self.cursor_centred = True

    # -- queries ----------------------------------------------------------------------------------
    def facing_valid(self) -> bool:
        """A facing is known and was captured after the last turn had rendered."""
        if self.facing is None or self.facing_wall is None:
            return False
        return self.turned_wall is None or self.facing_wall >= self.turned_wall + self.turn_latency()

    def fresh_facing(self, max_age_s: float) -> Facing | None:
        if not self.facing_valid():
            return None
        assert self.facing_wall is not None
        return self.facing if self.wall() - self.facing_wall <= max_age_s else None

    def fresh_screen(self, max_age_s: float) -> ScreenState | None:
        if self.screen is None or self.screen_wall is None:
            return None
        return self.screen if self.wall() - self.screen_wall <= max_age_s else None

    def scene_visible(self) -> bool | None:
        if self.screen is None:
            return None
        return self.screen.screen in SCENE_SCREENS

    def effective_gui_scale(self) -> int | None:
        if self.gui_scale:
            return self.gui_scale
        if self.frame_size:
            return auto_gui_scale(*self.frame_size)
        return None

    def exclusion_rects(self) -> list[Rect]:
        """Every animated overlay region (F3 columns, HUD): the freeze test ignores them."""
        if self.frame_size is None:
            return []
        scale = self.effective_gui_scale() or 1
        return overlay_exclusion_rects(self.frame_size, scale, f3_visible=self.f3_visible, f3_lines=self.f3_lines)

    def hint_exclusion_rects(self) -> list[Rect]:
        """The ``perception.exclude_rects`` hint: the HUD strip, plus the F3 columns only while the F3
        state is unknown. With it known, the detectors measure the F3 line boxes in each frame
        (``perception.debug_screen`` says whether the overlay is open), so the scene between and
        below the lines and the crosshair stay usable."""
        if self.frame_size is None:
            return []
        scale = self.effective_gui_scale() or 1
        f3 = None if self.f3_visible is None else False
        return overlay_exclusion_rects(self.frame_size, scale, f3_visible=f3, f3_lines=self.f3_lines)

    def frame_meta(self) -> dict[str, Any]:
        """``Frame.meta`` entries: the GUI cursor and the ``perception.*`` view hints (None omitted)."""
        meta: dict[str, Any] = {META_FOV: float(self.fov_deg)}
        optional = {
            CURSOR_META_KEY: self.cursor_px,
            META_FACING: self.facing if self.facing_valid() else None,
            META_POSITION: None if self.moving() else self.position,
            META_DIMENSION: self.dimension,
            META_HITBOXES: self.hitboxes_on,
            META_SCENE_VISIBLE: self.scene_visible(),
            META_SNEAKING: self.sneaking(),
            META_DEBUG_SCREEN: self.f3_visible,
            # exact lava cells; used with the facing and position, so only while both are valid
            META_LAVA_CELLS: tuple(self.lava_cells) if self.lava_cells and self.facing_valid() and not self.moving() else None,
        }
        meta.update({k: v for k, v in optional.items() if v is not None})
        rects = self.hint_exclusion_rects()
        if rects:
            meta[META_EXCLUDE] = rects
        return meta


__all__ = [
    "CONTAINER_SCREENS",
    "DEFAULT_F3_LINES",
    "PAUSE_SCREENS",
    "PixelView",
    "SCENE_SCREENS",
    "overlay_exclusion_rects",
]
