"""Window discovery: exactly one game window, content geometry, Retina mapping, re-verification."""

import pytest

from rsg.core.config import ClientSettingsProfile, InputConfig
from rsg.shell.errors import AmbiguousWindow, GeometryChanged, WindowNotFound, WindowRefused
from rsg.shell.fakes import StaticWindowLister, game_window
from rsg.shell.window import (
    PRACTICE_TITLE_MARKER,
    GameWindow,
    WindowFinder,
    WindowInfo,
    content_geometry,
    scale_for_rect,
)

REGEX = InputConfig().window_title_regex


def other(title: str, wid: int = 7, pid: int = 70) -> WindowInfo:
    return WindowInfo(window_id=wid, owner_pid=pid, owner_name="x", title=title, bounds_pt=(0, 0, 100, 100))


def test_finder_returns_exactly_one_matching_window():
    gw = game_window()
    finder = WindowFinder(StaticWindowLister([other("Terminal"), gw, other("Minecraft Launcher")]), REGEX)
    assert finder.find() == gw


def test_finder_refuses_none_and_several():
    with pytest.raises(WindowNotFound):
        WindowFinder(StaticWindowLister([other("Terminal")]), REGEX).find()
    two = [game_window(window_id=1, pid=1), game_window(window_id=2, pid=2, title="Minecraft* 1.16.1 - Singleplayer")]
    with pytest.raises(AmbiguousWindow):
        WindowFinder(StaticWindowLister(two), REGEX).find()


def test_finder_ignores_off_screen_and_non_normal_layers():
    hidden = WindowInfo(1, 1, "java", "Minecraft 1.16.1", (0, 0, 10, 10), on_screen=False)
    overlay = WindowInfo(2, 1, "java", "Minecraft 1.16.1", (0, 0, 10, 10), layer=25)
    with pytest.raises(WindowNotFound):
        WindowFinder(StaticWindowLister([hidden, overlay]), REGEX).find()


def test_practice_mod_window_is_refused_when_markers_are_set():
    gw = game_window(title=f"Minecraft 1.16.1 | {PRACTICE_TITLE_MARKER}")
    with pytest.raises(WindowRefused):
        WindowFinder(StaticWindowLister([gw]), REGEX, refuse_markers=(PRACTICE_TITLE_MARKER,)).find()
    assert WindowFinder(StaticWindowLister([gw]), REGEX).find() == gw


def test_content_geometry_infers_the_title_bar_from_the_declared_size():
    prof = ClientSettingsProfile(window_width=1280, window_height=720)
    gw = game_window(content_px=(1280, 720), scale=2.0, title_bar_pt=28.0, origin_pt=(100.0, 50.0))
    geo = content_geometry(gw, prof)
    assert geo.content_pt == (100.0, 78.0, 640.0, 360.0)
    assert geo.size_px == (1280, 720)
    assert geo.frame_to_screen(0, 0) == (100.0, 78.0)
    assert geo.frame_to_screen(640, 360) == (420.0, 258.0)  # frame centre
    assert geo.screen_to_frame(420.0, 258.0) == (640.0, 360.0)
    assert geo.contains_frame_px(1279, 719) and not geo.contains_frame_px(1280, 0)


def test_content_geometry_falls_back_and_handles_fullscreen():
    prof = ClientSettingsProfile(window_width=1920, window_height=1080)  # does not match the window
    gw = game_window(content_px=(1280, 720), scale=1.0, title_bar_pt=22.0)
    assert content_geometry(gw, prof, title_bar_pt=28.0).content_pt[1] == gw.bounds_pt[1] + 28.0
    full = ClientSettingsProfile(fullscreen=True)
    geo = content_geometry(gw, full)
    assert geo.content_pt == gw.bounds_pt


def test_game_window_verify_detects_moves_and_closure():
    gw = game_window()
    lister = StaticWindowLister([gw])
    win = GameWindow(WindowFinder(lister, REGEX), ClientSettingsProfile())
    assert not win.located
    geo = win.verify()
    assert win.located and geo.window == gw
    lister.windows = [WindowInfo(gw.window_id, gw.owner_pid, gw.owner_name, gw.title, (200.0, 50.0, *gw.bounds_pt[2:]), gw.scale)]
    with pytest.raises(GeometryChanged):
        win.verify()
    lister.windows = []
    with pytest.raises(GeometryChanged):
        win.verify()


def test_relocated_keeps_the_size_contract():
    gw = game_window()
    lister = StaticWindowLister([gw])
    win = GameWindow(WindowFinder(lister, REGEX), ClientSettingsProfile())
    win.locate()
    moved = WindowInfo(gw.window_id, gw.owner_pid, gw.owner_name, gw.title, (300.0, 60.0, *gw.bounds_pt[2:]), gw.scale)
    assert win.relocated(moved).content_pt[0] == 300.0
    bigger = WindowInfo(gw.window_id, gw.owner_pid, gw.owner_name, gw.title, (300.0, 60.0, 800.0, 600.0), gw.scale)
    with pytest.raises(GeometryChanged):
        win.relocated(bigger)


def test_scale_for_rect_picks_the_display_under_the_window_centre():
    displays = [((0.0, 0.0, 1440.0, 900.0), 2.0), ((1440.0, 0.0, 1920.0, 1080.0), 1.0)]
    assert scale_for_rect((100, 100, 640, 388), displays) == 2.0
    assert scale_for_rect((1600, 100, 640, 388), displays) == 1.0
    assert scale_for_rect((-5000, 0, 10, 10), displays, default=1.5) == 1.5
