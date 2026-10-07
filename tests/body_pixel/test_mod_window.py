"""The mod-described game window of a background session (rsg.shell.mod_window) against the fake frame socket.

The window server is never asked: size and scale come from the frame header, the content sits at a
virtual origin, and capture, cursor mapping and re-verification stay consistent with it.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.shell.capture import ScreenCapture
from rsg.shell.errors import GeometryChanged, WindowNotFound
from rsg.shell.mod_frames import ModFrameClient, ModFrameGrabber
from rsg.shell.mod_window import ModGameWindow, geometry_from_header, header_source
from tests.body_pixel.test_mod_frames import FakeFrameServer


@pytest.fixture
def rs() -> Ruleset:
    r = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, run_id="test-mod-window")
    install_ruleset(r)
    return r


@pytest.fixture
def fake():
    srv = FakeFrameServer((640, 400))
    yield srv
    srv.close()


def test_geometry_from_a_header_is_the_framebuffer_at_a_virtual_origin():
    g = geometry_from_header({"fb": [2992, 1800], "window": [1496, 900], "content_scale": 2.0}, pid=6893)
    assert g.content_pt == (0.0, 0.0, 1496.0, 900.0) and g.scale == 2.0 and g.size_px == (2992, 1800)
    assert g.window.owner_pid == 6893 and g.window.window_id == 0 and g.window.on_screen
    # no content_scale: derived from fb / window
    assert geometry_from_header({"fb": [1708, 960], "window": [854, 480]}).scale == 2.0
    with pytest.raises(WindowNotFound):
        geometry_from_header({"fb": None})


def test_capture_through_the_mod_window_needs_no_window_server(rs, fake):
    g = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=ModFrameClient(fake.endpoint()))
    win = ModGameWindow(header_source(g), pid=lambda: 4321, label="i2")
    g.bind_window(win)
    cap = ScreenCapture(win, g, use_thread=False, meta_providers=[g.frame_meta])
    try:
        geo = win.locate()  # a one-pixel frame.get: no frame grabbed yet
        assert geo.size_px == (640, 400) and geo.window.owner_pid == 4321 and "i2" in geo.window.title
        assert fake.requests[0]["args"]["region"] == [0, 0, 2, 2] and fake.requests[0]["args"]["max_age_ms"] == -1
        fr = cap.grab_sync()
        assert fr.meta["shell.capture_path"] == "mod" and fr.meta["shell.size_mismatch"] is False
        assert np.array_equal(fr.pixels, fake.image)
        n = len(fake.requests)
        assert win.current() is not None and len(fake.requests) == n  # later headers come from the grabbed frame
        sub = g.grab((10.0, 5.0, 40.0, 20.0))  # window points at the virtual origin -> framebuffer px
        assert np.array_equal(sub, fake.image[10:50, 20:100])
    finally:
        cap.close()


def test_mod_input_cursor_points_agree_with_the_virtual_origin():
    from rsg.shell.mod_input import ModInputBackend

    win = ModGameWindow(lambda: {"fb": [640, 400], "window": [320, 200], "content_scale": 2.0})
    geo = win.locate()
    b = ModInputBackend.__new__(ModInputBackend)  # only the coordinate mapping is exercised
    b.window = win
    sx, sy = geo.frame_to_screen(100.0, 60.0)
    assert b.to_window_points(sx, sy) == (50.0, 30.0)


def test_verify_keeps_the_geometry_and_refuses_a_resize():
    hdr = {"fb": [640, 400], "window": [320, 200], "content_scale": 2.0}
    win = ModGameWindow(lambda: dict(hdr))
    g0 = win.locate()
    assert win.verify() is g0
    hdr["fb"] = [400, 300]
    with pytest.raises(GeometryChanged):
        win.verify()
    gone = ModGameWindow(lambda: None)
    assert gone.current() is None
    with pytest.raises(WindowNotFound):
        gone.locate()


def test_mod_input_guard_accepts_the_mod_window_wherever_the_os_window_is():
    from rsg.shell.mod_input import ModInputGuard

    win = ModGameWindow(lambda: {"fb": [640, 400], "window": [320, 200], "content_scale": 2.0})
    win.locate()
    backend = SimpleNamespace(fault=None, engaged=True, last_ack=1e12, status={"fps": 30.0, "last_frame_age_ms": 20}, note_fault_reported=lambda: None)
    st = ModInputGuard(backend, win, wall=lambda: 1e12).check()  # type: ignore[arg-type]
    assert st.ok, st
