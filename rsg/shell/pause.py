"""The pause actuator (Esc / F3+Esc) and the frozen-frame confirmer.

Pressing
    :class:`PauseKeys` presses Escape (``ESC_MENU``) or F3+Escape (``F3_ESC``, validation fact
    V20) through the :class:`~rsg.shell.input.InputController` with the Escape reservation, so
    nothing else in the agent can press Escape. Resuming is one Escape from a pause screen.

Confirming
    A pause is confirmed from pixels by TWO independent signals:

    1. the SCREEN reading shows the expected pause screen (``PAUSE_MENU`` for the Esc menu,
       ``PAUSE_F3ESC`` for F3+Esc's menu-free "paused" title), and
    2. the world is frozen: :class:`FrozenFrameConfirmer` diffs consecutive frames spanning at
       least ``min_span_s`` (several game ticks), on a downsampled luminance image, with the
       animated overlay regions masked (F3 text keeps updating fps, memory and timing lines
       while the world is frozen; the F3 and HUD rectangles come from the body; without them,
       any F3-ink-coloured block in either frame is masked instead). Any region that moves means the world is NOT paused
       (an open-to-LAN or multiplayer world shows the menu but keeps running).

    A frozen frame alone never confirms a pause: a static scene looks frozen while running.
    Running is confirmed by the screen reading ``IN_GAME``.

Everything here is pure (numpy) except the key presses; the thresholds live in
:class:`FreezeTuning` and are per-machine calibration values (capture noise, dithering).
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Sequence

import numpy as np

from rsg.core.clock import PauseVariant
from rsg.core.input_policy import Chord
from rsg.core.observation import Frame, ScreenState, ScreenType
from rsg.core.version import TICKS_PER_SECOND

from .input import InputController
from .keys import KeyMap, chord_plan

Rect = tuple[int, int, int, int]  # x, y, w, h in frame pixels

PAUSE_SCREENS: dict[PauseVariant, ScreenType] = {
    PauseVariant.ESC_MENU: ScreenType.PAUSE_MENU,
    PauseVariant.F3_ESC: ScreenType.PAUSE_F3ESC,
}


@dataclass(frozen=True)
class FreezeTuning:
    """Thresholds of the frozen-frame test (calibrate per machine; see docs/modules/body_pixel.md)."""

    downsample: int = 4  # block size of the luminance image
    pixel_threshold: float = 10.0  # grey-level change of a block that counts as motion
    max_changed_fraction: float = 0.002  # of the unmasked blocks, per consecutive frame pair
    min_frames: int = 3
    min_span_ticks: float = 3.0  # first-to-last frame span, in game ticks (TICKS_PER_SECOND)
    frame_interval_s: float = 0.06
    settle_s: float = 0.1  # wait after a key press before sampling (menu render)
    ink_min: int = 190  # F3 text ink: min channel above this ...
    ink_max_spread: int = 24  # ... and grey (max - min channel at most this)
    max_sample_frames: int = 24  # upper bound of one sample (a stalled clock never loops forever)

    @property
    def min_span_s(self) -> float:
        """The minimum first-to-last span in seconds (``min_span_ticks`` game ticks)."""
        return self.min_span_ticks / TICKS_PER_SECOND


@dataclass(frozen=True)
class FreezeVerdict:
    """``frozen`` is None when the sample cannot decide (too few frames, too short, sizes differ)."""

    frozen: bool | None
    max_changed_fraction: float | None
    frames: int
    span_s: float
    unmasked_blocks: int
    detail: str = ""


def luminance_blocks(pixels: np.ndarray, k: int) -> np.ndarray:
    """Mean luminance of every ``k x k`` block (BGR input; the frame is cropped to a multiple of k)."""
    h, w = pixels.shape[:2]
    hh, ww = (h // k) * k, (w // k) * k
    px = pixels[:hh, :ww].astype(np.float32)
    lum = 0.114 * px[:, :, 0] + 0.587 * px[:, :, 1] + 0.299 * px[:, :, 2]
    return lum.reshape(hh // k, k, ww // k, k).mean(axis=(1, 3))


def ink_blocks(pixels: np.ndarray, k: int, ink_min: int, max_spread: int) -> np.ndarray:
    """True for blocks containing any light-grey text-ink pixel (F3 text is 0xE0E0E0)."""
    h, w = pixels.shape[:2]
    hh, ww = (h // k) * k, (w // k) * k
    px = pixels[:hh, :ww]
    lo = px.min(axis=2)
    hi = px.max(axis=2)
    ink = (lo >= ink_min) & ((hi.astype(np.int16) - lo.astype(np.int16)) <= max_spread)
    return ink.reshape(hh // k, k, ww // k, k).any(axis=(1, 3))


def rect_blocks(shape: tuple[int, int], rects: Sequence[Rect], k: int) -> np.ndarray:
    """True for blocks touched by any rectangle (``shape`` = block grid rows, cols)."""
    m = np.zeros(shape, dtype=bool)
    rows, cols = shape
    for x, y, w, h in rects:
        if w <= 0 or h <= 0:
            continue
        c0, r0 = max(0, x // k), max(0, y // k)
        c1, r1 = min(cols, -(-(x + w) // k)), min(rows, -(-(y + h) // k))
        if c1 > c0 and r1 > r0:
            m[r0:r1, c0:c1] = True
    return m


class FrozenFrameConfirmer:
    """Decides from a short frame sequence whether the rendered world is frozen."""

    def __init__(self, tuning: FreezeTuning | None = None) -> None:
        self.tuning = tuning or FreezeTuning()

    def verdict(self, frames: Sequence[Frame], *, exclude_rects: Sequence[Rect] = ()) -> FreezeVerdict:
        t = self.tuning
        n = len(frames)
        span = (frames[-1].wall - frames[0].wall) if n >= 2 else 0.0
        if n < 2:
            return FreezeVerdict(None, None, n, span, 0, "need at least two frames")
        shapes = {f.pixels.shape for f in frames}
        if len(shapes) != 1:
            return FreezeVerdict(None, None, n, span, 0, f"frame sizes differ: {sorted(shapes)}")
        k = max(1, t.downsample)
        lums = [luminance_blocks(f.pixels, k) for f in frames]
        grid = lums[0].shape
        mask = rect_blocks(grid, exclude_rects, k)
        if not exclude_rects:  # no overlay geometry: fall back to masking anything that looks like F3 ink
            for f in frames:
                mask |= ink_blocks(f.pixels, k, t.ink_min, t.ink_max_spread)
        keep = ~mask
        unmasked = int(keep.sum())
        if unmasked == 0:
            return FreezeVerdict(None, None, n, span, 0, "everything is masked")
        worst = 0.0
        for a, b in zip(lums, lums[1:]):
            moved = (np.abs(a - b) > t.pixel_threshold) & keep
            worst = max(worst, float(moved.sum()) / unmasked)
        if worst > t.max_changed_fraction:
            return FreezeVerdict(False, worst, n, span, unmasked, f"{worst:.4f} of the unmasked view changed")
        if n < t.min_frames or span < t.min_span_s:
            return FreezeVerdict(None, worst, n, span, unmasked, f"no motion in {n} frames over {span:.3f} s (need {t.min_frames} over {t.min_span_s} s)")
        return FreezeVerdict(True, worst, n, span, unmasked, "no motion")

    async def sample(
        self,
        grab: Callable[[], Awaitable[Frame]],
        *,
        frames: int | None = None,
        interval_s: float | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> list[Frame]:
        """Grab at least ``frames`` (default ``min_frames``) frames ``interval_s`` apart, and keep
        grabbing until they span ``min_span_s`` (bounded by ``max_sample_frames``), so the
        verdict can decide however fast the capture is."""
        t = self.tuning
        n = max(2, frames if frames is not None else t.min_frames)
        dt = t.frame_interval_s if interval_s is None else interval_s
        cap = max(n, t.max_sample_frames, math.ceil(t.min_span_s / max(dt, 1e-3)) + 2)
        out = [await grab()]
        while len(out) < n or (out[-1].wall - out[0].wall < t.min_span_s and len(out) < cap):
            await sleep(dt)
            out.append(await grab())
        return out


@dataclass(frozen=True)
class PauseCheck:
    confirmed: bool
    screen: ScreenType | None
    freeze: FreezeVerdict | None
    reason: str
    detail: dict[str, object] = field(default_factory=dict)


ANIMATED_TEXTURE_MAX_FRACTION = 0.08
"""Largest per-frame-pair changed fraction a paused 1.16.1 client shows from animated textures.
Water, lava and seagrass keep animating behind the pause screen (live S1 attempt 9, 2026-10-06:
a river in view changed ~3% of the frame between paused frames, so every think pause failed
"the world moves" and the attempt froze). A camera turn or a walk changes far more."""


def judge_paused(
    screen: ScreenState | None,
    freeze: FreezeVerdict | None,
    variant: PauseVariant | None,
    *,
    require_freeze: bool = True,
    animated_max_fraction: float = ANIMATED_TEXTURE_MAX_FRACTION,
) -> PauseCheck:
    """Paused iff the expected pause screen is shown AND (unless waived) the world is frozen.

    With the pause screen read, a small changed fraction (at most ``animated_max_fraction``:
    animated water / lava textures) still counts as frozen; the pause screen is the
    discriminator, the freeze test rejects a world that clearly runs (camera or player motion)."""
    st = screen.screen if screen is not None else None
    wanted = {PAUSE_SCREENS[variant]} if variant is not None else set(PAUSE_SCREENS.values())
    if st not in wanted:
        return PauseCheck(False, st, freeze, f"screen is {st.value if st else 'unread'}, expected {sorted(w.value for w in wanted)}")
    if require_freeze:
        if freeze is None or freeze.frozen is None:
            return PauseCheck(False, st, freeze, f"freeze undecided: {freeze.detail if freeze else 'no frames'}")
        if not freeze.frozen:
            frac = freeze.max_changed_fraction
            # F3+Esc only (the variant the agent thinks with; a pause menu over a running LAN world
            # stays refused, and Open to LAN is banned in every ruleset run)
            if st is ScreenType.PAUSE_F3ESC and frac is not None and frac <= animated_max_fraction and freeze.frames >= 2:
                return PauseCheck(True, st, freeze, f"pause screen shown; only animated textures move ({freeze.detail})")
            return PauseCheck(False, st, freeze, f"pause screen shown but the world moves ({freeze.detail})")
    return PauseCheck(True, st, freeze, "pause screen shown and the world is frozen" if require_freeze else "pause screen shown")


def judge_running(screen: ScreenState | None) -> PauseCheck:
    st = screen.screen if screen is not None else None
    if st is ScreenType.IN_GAME:
        return PauseCheck(True, st, None, "in game")
    return PauseCheck(False, st, None, f"screen is {st.value if st else 'unread'}, expected in_game")


class PauseKeys:
    """Presses the pause chords. The only holder of the Escape reservation besides screen close."""

    def __init__(self, controller: InputController, keymap: KeyMap, *, chord_gap_s: float = 0.06) -> None:
        self.controller = controller
        self.keymap = keymap
        self.chord_gap_s = chord_gap_s
        self._token = controller.issue_reservation("pause")

    async def press_pause(self, variant: PauseVariant) -> None:
        """Esc, or F3+Esc with F3 held for ``chord_gap_s`` before and after the Esc tap.

        Live finding (2026-10-06): F3 down, Esc down/up, F3 up posted back to back paused the
        world only while the F3 overlay was hidden; with the overlay shown the client toggled the
        overlay instead and did not pause. Holding F3 across a rendered frame on each side makes
        the client see a real F3+Esc combo (overlay unchanged, menu-free pause)."""
        chord = Chord.ESC if variant is PauseVariant.ESC_MENU else Chord.F3_ESC
        plan = chord_plan(chord, self.keymap)
        self.controller.release_all()
        async with self.controller.batch(f"pause.{variant.value}") as b:
            if not plan.hold or self.chord_gap_s <= 0:
                b.chord(plan, reservation=self._token)
                return
            pressed: list[str] = []
            try:
                for k in plan.hold:
                    if k not in self.controller.held:
                        b.press(k)
                        pressed.append(k)
                await b.sleep(self.chord_gap_s)
                b.tap(plan.tap, reservation=self._token)
                await b.sleep(self.chord_gap_s)
            finally:
                for k in reversed(pressed):
                    b.release(k)

    async def press_resume(self) -> None:
        plan = chord_plan(Chord.ESC, self.keymap)
        async with self.controller.batch("pause.resume") as b:
            b.tap(plan.tap, reservation=self._token)


__all__ = [
    "FreezeTuning",
    "FreezeVerdict",
    "FrozenFrameConfirmer",
    "PAUSE_SCREENS",
    "PauseCheck",
    "PauseKeys",
    "ink_blocks",
    "judge_paused",
    "judge_running",
    "luminance_blocks",
    "rect_blocks",
]
