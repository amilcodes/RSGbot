"""Capture: frame ids, BGR pixels, timing recorded (Layer.SHELL_CAPTURE), meta, factories."""

import numpy as np
import pytest

from rsg.core.clock import GameClock
from rsg.core.config import ClientSettingsProfile, InputConfig, Settings
from rsg.core.errors import NotConfigured
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.registry import load_factory
from rsg.core.ruleset import Ruleset
from rsg.core.testing import ManualTickSource, ManualWall
from rsg.shell import capture as capture_mod
from rsg.shell.capture import ScreenCapture, frame_source_from_settings
from rsg.shell.errors import WindowRefused
from rsg.shell.fakes import CallableGrabber, StaticWindowLister, game_window
from rsg.shell.window import PRACTICE_TITLE_MARKER, GameWindow, WindowFinder


def make_capture(px: np.ndarray, *, wall: ManualWall | None = None, grab_ms: float = 7.0, **kw) -> tuple[ScreenCapture, LatencyMonitor]:
    gw = game_window(content_px=(px.shape[1], px.shape[0]))
    win = GameWindow(WindowFinder(StaticWindowLister([gw]), InputConfig().window_title_regex), ClientSettingsProfile(window_width=px.shape[1], window_height=px.shape[0]))
    w = wall or ManualWall(100.0)

    def render(region):
        w.advance(grab_ms / 1000.0)  # the grab itself takes grab_ms
        return px.copy()

    lat = LatencyMonitor()
    cap = ScreenCapture(win, CallableGrabber(render), latency=lat, wall=w, use_thread=False, gui_scale=2, **kw)
    return cap, lat


async def test_frames_carry_ids_pixels_and_capture_timing():
    px = np.zeros((720, 1280, 3), np.uint8)
    cap, lat = make_capture(px)
    f1 = await cap.grab()
    f2 = await cap.grab()
    assert (f1.frame_id, f2.frame_id) == (1, 2)
    assert f1.pixels.shape == (720, 1280, 3) and f1.pixels.dtype == np.uint8
    assert f1.meta["shell.capture_ms"] == pytest.approx(7.0)
    assert f1.meta["shell.size_mismatch"] is False
    assert f1.gui_scale == 2 and f1.source == "shell.capture"
    assert f1.window == (100, 78, 640, 360)
    assert lat.summary()[Layer.SHELL_CAPTURE.value]["n"] == 2
    assert lat.percentile(Layer.SHELL_CAPTURE, 50) == pytest.approx(7.0)
    st = cap.stats()
    assert st.frames == 2 and st.mean_ms == pytest.approx(7.0)


async def test_slow_capture_raises_the_latency_alarm():
    cap, lat = make_capture(np.zeros((72, 128, 3), np.uint8), grab_ms=45.0)
    await cap.grab()
    assert lat.alarms[Layer.SHELL_CAPTURE] == 1


async def test_threaded_grab_and_tick_estimate():
    ticks = ManualTickSource(100)
    clock = GameClock(tick_source=ticks)
    clock.start()
    ticks.advance(40)
    px = np.full((72, 128, 3), 9, np.uint8)
    gw = game_window(content_px=(128, 72))
    win = GameWindow(WindowFinder(StaticWindowLister([gw]), InputConfig().window_title_regex), ClientSettingsProfile(window_width=128, window_height=72))
    cap = ScreenCapture(win, CallableGrabber(px), clock=clock)
    f = await cap.grab()
    assert f.tick_est == 40 and int(f.pixels[0, 0, 0]) == 9


async def test_meta_providers_and_size_mismatch_flag():
    gw = game_window(content_px=(256, 144))  # the window promises 256x144 px ...
    win = GameWindow(WindowFinder(StaticWindowLister([gw]), InputConfig().window_title_regex), ClientSettingsProfile(window_width=256, window_height=144))
    cap = ScreenCapture(win, CallableGrabber(np.zeros((72, 128, 3), np.uint8)), use_thread=False)  # ... the grab is half size
    cap.add_meta_provider(lambda: {"cursor_px": (5.0, 6.0)})
    f = await cap.grab()
    assert f.meta["cursor_px"] == (5.0, 6.0)
    assert f.meta["shell.size_mismatch"] is True


async def test_bad_grabber_output_is_refused():
    cap, _ = make_capture(np.zeros((72, 128, 4), np.uint8))
    with pytest.raises(ValueError):
        await cap.grab()


def test_factory_fails_closed_off_macos(monkeypatch):
    monkeypatch.setattr(capture_mod, "is_macos", lambda: False)
    with pytest.raises(NotConfigured):
        frame_source_from_settings(Settings())


def test_factory_fails_closed_without_screen_recording(monkeypatch):
    monkeypatch.setattr(capture_mod, "is_macos", lambda: True)
    monkeypatch.setattr(capture_mod, "screen_capture_preflight", lambda: False)
    with pytest.raises(NotConfigured) as e:
        frame_source_from_settings(Settings())
    assert "Screen Recording" in str(e.value)


async def test_factory_with_injected_parts_and_by_name():
    fn = load_factory("rsg.shell.capture:frame_source_from_settings")  # the name the hybrid body loads
    px = np.zeros((720, 1280, 3), np.uint8)
    src = fn(Settings(), lister=StaticWindowLister([game_window()]), grabber=CallableGrabber(px))
    f = await src.grab()
    assert f.size == (1280, 720)


async def test_ruleset_capture_refuses_the_practice_window():
    gw = game_window(title=f"Minecraft 1.16.1 | {PRACTICE_TITLE_MARKER}")
    src = frame_source_from_settings(Settings(), ruleset=Ruleset.ruleset_run(), lister=StaticWindowLister([gw]), grabber=CallableGrabber(np.zeros((720, 1280, 3), np.uint8)))
    with pytest.raises(WindowRefused):
        await src.grab()


def test_mss_backing_resolution_clears_nominal_option() -> None:
    """Regression (live run 2026-10-06): mss 10 on macOS grabbed the Retina window at point
    resolution (1440x872 for a 2880x1744 content area) because IMAGE_OPTIONS carries
    kCGWindowImageNominalResolution; MssGrabber must clear it."""
    import types

    from rsg.shell.capture import backing_resolution_options

    nominal = 1 << 4
    mod = types.SimpleNamespace(IMAGE_OPTIONS=(1 << 0) | (1 << 8) | nominal, kCGWindowImageNominalResolution=nominal)
    out = backing_resolution_options(mod)
    assert out & nominal == 0
    assert mod.IMAGE_OPTIONS == (1 << 0) | (1 << 8)
    assert backing_resolution_options(mod) == out  # idempotent
    no_const = types.SimpleNamespace(IMAGE_OPTIONS=nominal | 1)
    assert backing_resolution_options(no_const) == 1


def test_installed_mss_darwin_options_are_cleared_by_grabber_setup() -> None:
    import sys

    import pytest

    if sys.platform != "darwin":
        pytest.skip("macOS only")
    darwin = pytest.importorskip("mss.darwin")
    from rsg.shell.capture import backing_resolution_options

    saved = darwin.IMAGE_OPTIONS
    try:
        backing_resolution_options(darwin)
        assert darwin.IMAGE_OPTIONS & darwin.kCGWindowImageNominalResolution == 0
    finally:
        darwin.IMAGE_OPTIONS = saved


class _ModPathGrabber(CallableGrabber):
    capture_path = "mod"


async def test_mod_frames_ignore_os_window_changes():
    """Live W1 2026-10-06: with capture_path 'mod' the user shrinking or minimizing the covered game
    window ("window size changed (1708, 960) -> (410, 188)") must not stop perception; the change is
    only recorded. A window-image grabber still refuses a resized window."""
    px = np.zeros((96, 160, 3), np.uint8)
    gw = game_window(content_px=(160, 96))
    lister = StaticWindowLister([gw])
    win = GameWindow(WindowFinder(lister, InputConfig().window_title_regex), ClientSettingsProfile(window_width=160, window_height=96))
    cap = ScreenCapture(win, _ModPathGrabber(px), use_thread=False, verify_every=1)
    f0 = await cap.grab()
    assert "shell.os_window_changed" not in f0.meta
    lister.windows = [game_window(content_px=(410, 188))]  # the OS window shrank; the mod's framebuffer did not
    f1 = await cap.grab()
    assert f1.pixels.shape == (96, 160, 3) and f1.meta["shell.size_mismatch"] is False
    assert "window size changed" in f1.meta["shell.os_window_changed"] or "resized" in f1.meta["shell.os_window_changed"]
    lister.windows = []  # minimized / off screen
    f2 = await cap.grab()
    assert "gone" in f2.meta["shell.os_window_changed"]
    lister.windows = [gw]  # back: the note clears
    f3 = await cap.grab()
    assert "shell.os_window_changed" not in f3.meta

    lister2 = StaticWindowLister([gw])
    win2 = GameWindow(WindowFinder(lister2, InputConfig().window_title_regex), ClientSettingsProfile(window_width=160, window_height=96))
    cap2 = ScreenCapture(win2, CallableGrabber(px), use_thread=False, verify_every=1)
    await cap2.grab()
    lister2.windows = [game_window(content_px=(410, 188))]
    from rsg.shell.errors import GeometryChanged

    with pytest.raises(GeometryChanged):
        await cap2.grab()
