"""Frozen-frame confirmer (masks, motion, sampling) and the pause judgements."""

import numpy as np
import pytest

from rsg.core.clock import PauseVariant
from rsg.core.observation import Frame, ScreenState, ScreenType
from rsg.shell.pause import (
    FreezeTuning,
    FreezeVerdict,
    FrozenFrameConfirmer,
    ink_blocks,
    judge_paused,
    judge_running,
    luminance_blocks,
    rect_blocks,
)


def world(seed: int = 0, h: int = 180, w: int = 320) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 150, size=(h, w, 3), dtype=np.uint8)


def frames(*pixels: np.ndarray, dt: float = 0.08) -> list[Frame]:
    return [Frame(frame_id=i + 1, pixels=p, wall=i * dt) for i, p in enumerate(pixels)]


def test_block_helpers():
    px = np.zeros((8, 8, 3), np.uint8)
    px[0:4, 0:4] = 200
    lum = luminance_blocks(px, 4)
    assert lum.shape == (2, 2) and lum[0, 0] == pytest.approx(200.0, abs=0.1) and lum[1, 1] == 0
    px[5, 5] = (224, 224, 224)
    ink = ink_blocks(px, 4, 190, 24)
    assert ink[1, 1] and ink[0, 0]  # 200 grey counts as ink too (masking is conservative)
    m = rect_blocks((2, 2), [(0, 0, 3, 3)], 4)
    assert m[0, 0] and not m[1, 1]


def test_identical_frames_are_frozen():
    base = world()
    v = FrozenFrameConfirmer().verdict(frames(base, base.copy(), base.copy()))
    assert v.frozen is True and v.max_changed_fraction == 0.0 and v.frames == 3


def test_moving_world_is_not_frozen():
    a = world()
    b = a.copy()
    b[100:130, 100:160] = 255 - b[100:130, 100:160]  # something moved
    v = FrozenFrameConfirmer().verdict(frames(a, b, a))
    assert v.frozen is False and v.max_changed_fraction > 0.002


def test_f3_text_changes_are_masked():
    a = world()
    b = a.copy()
    a[10:19, 10:40] = 224  # "60 fps" ink ...
    b[10:19, 10:40] = 0
    b[10:19, 12:38] = 224  # ... becomes "59 fps": every changed block holds ink in one frame
    v = FrozenFrameConfirmer().verdict(frames(a, b, a))
    assert v.frozen is True


def test_excluded_rects_are_ignored():
    a = world()
    b = a.copy()
    b[0:60, 0:160] = 0  # the F3 column region changes (memory line, box widths)
    v_masked = FrozenFrameConfirmer().verdict(frames(a, b, a), exclude_rects=[(0, 0, 160, 60)])
    v_open = FrozenFrameConfirmer().verdict(frames(a, b, a))
    assert v_masked.frozen is True and v_open.frozen is False


def test_capture_noise_below_the_threshold_is_tolerated():
    a = world()
    rng = np.random.default_rng(5)
    noise = rng.integers(-3, 4, size=a.shape)
    b = np.clip(a.astype(int) + noise, 0, 255).astype(np.uint8)
    assert FrozenFrameConfirmer().verdict(frames(a, b, a)).frozen is True


def test_too_short_a_sample_cannot_decide():
    base = world()
    c = FrozenFrameConfirmer(FreezeTuning(min_frames=3, min_span_ticks=3))
    assert c.verdict(frames(base)).frozen is None
    assert c.verdict(frames(base, base.copy(), dt=0.01)).frozen is None
    assert c.verdict(frames(base, world(h=90))).frozen is None  # sizes differ
    # but motion is conclusive even in a short sample
    moved = base.copy()
    moved[:, :160] = (0, 0, 255)
    assert c.verdict(frames(base, moved, dt=0.01)).frozen is False


def test_ink_masking_is_only_the_fallback_without_overlay_rects():
    a = world()
    b = a.copy()
    b[100:140, 100:200] = 235  # a white block (snow, wool) moves into view: grey-white like F3 ink
    assert FrozenFrameConfirmer().verdict(frames(a, b, a)).frozen is True  # no rects: ink is masked
    assert FrozenFrameConfirmer().verdict(frames(a, b, a), exclude_rects=[(0, 0, 50, 50)]).frozen is False


async def test_sample_spaces_frames():
    calls = []
    waits = []

    async def grab() -> Frame:
        calls.append(1)
        return Frame(frame_id=len(calls), pixels=world(), wall=float(len(calls)))

    async def sleep(s: float) -> None:
        waits.append(s)

    out = await FrozenFrameConfirmer(FreezeTuning(min_frames=4, frame_interval_s=0.05)).sample(grab, sleep=sleep)
    assert len(out) == 4 and waits == [0.05, 0.05, 0.05]


FROZEN = FreezeVerdict(True, 0.0, 3, 0.2, 100)
MOVING = FreezeVerdict(False, 0.1, 3, 0.2, 100)
UNDECIDED = FreezeVerdict(None, None, 1, 0.0, 0)


def test_judge_paused_needs_the_screen_and_the_freeze():
    menu = ScreenState(screen=ScreenType.PAUSE_MENU)
    f3esc = ScreenState(screen=ScreenType.PAUSE_F3ESC)
    game = ScreenState(screen=ScreenType.IN_GAME)
    assert judge_paused(menu, FROZEN, PauseVariant.ESC_MENU).confirmed
    assert judge_paused(f3esc, FROZEN, PauseVariant.F3_ESC).confirmed
    assert judge_paused(menu, FROZEN, None).confirmed
    assert not judge_paused(f3esc, FROZEN, PauseVariant.ESC_MENU).confirmed  # wrong variant
    assert not judge_paused(game, FROZEN, PauseVariant.ESC_MENU).confirmed  # a static scene is not a pause
    assert not judge_paused(menu, MOVING, PauseVariant.ESC_MENU).confirmed  # menu over a running world (LAN)
    assert not judge_paused(menu, UNDECIDED, PauseVariant.ESC_MENU).confirmed
    assert judge_paused(menu, None, PauseVariant.ESC_MENU, require_freeze=False).confirmed
    assert not judge_paused(None, FROZEN, None).confirmed


def test_judge_running():
    assert judge_running(ScreenState(screen=ScreenType.IN_GAME)).confirmed
    assert not judge_running(ScreenState(screen=ScreenType.PAUSE_MENU)).confirmed
    assert not judge_running(None).confirmed


async def test_default_tuning_confirms_a_freeze_however_fast_the_capture_is():
    """min_frames grabs 0.06 s apart span 0.12 s < 3 ticks: the sample keeps grabbing until it spans enough."""
    t = [0.0]
    base = world()

    async def grab() -> Frame:
        t[0] += 0.01  # a 10 ms capture
        return Frame(frame_id=int(t[0] * 1000), pixels=base.copy(), wall=t[0])

    async def sleep(s: float) -> None:
        t[0] += s

    c = FrozenFrameConfirmer()
    out = await c.sample(grab, sleep=sleep)
    assert out[-1].wall - out[0].wall >= c.tuning.min_span_s and len(out) >= c.tuning.min_frames
    assert c.verdict(out).frozen is True
    assert c.tuning.min_span_s == pytest.approx(3 / 20)  # 3 game ticks


async def test_a_stalled_clock_cannot_keep_the_sample_running():
    base = world()
    n = [0]

    async def grab() -> Frame:
        n[0] += 1
        return Frame(frame_id=n[0], pixels=base, wall=0.0)  # the wall never advances

    async def sleep(s: float) -> None:
        return None

    out = await FrozenFrameConfirmer().sample(grab, sleep=sleep)
    assert len(out) == FreezeTuning().max_sample_frames


def test_animated_water_behind_the_pause_screen_still_counts_as_paused():
    """Live S1 attempt 9 (2026-10-06): a river kept animating behind the F3+Esc screen (~3% of the
    frame per pair); every think pause failed 'the world moves' and the attempt froze."""
    f3esc = ScreenState(screen=ScreenType.PAUSE_F3ESC)
    water = FreezeVerdict(False, 0.03, 3, 0.2, 100, "0.0300 of the unmasked view changed")
    assert judge_paused(f3esc, water, PauseVariant.F3_ESC).confirmed
    assert not judge_paused(ScreenState(screen=ScreenType.IN_GAME), water, PauseVariant.F3_ESC).confirmed
    assert not judge_paused(f3esc, MOVING, PauseVariant.F3_ESC).confirmed  # 10%: the world runs
