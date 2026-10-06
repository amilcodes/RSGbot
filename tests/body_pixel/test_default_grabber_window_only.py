"""The default capture never grabs a screen region (privacy: a covered game window would leak the
operator's own screen into frames, evidence and model calls; live finding 2026-10-06)."""

from __future__ import annotations

import inspect

from rsg.shell import capture
from rsg.shell.capture import default_grabber
from rsg.shell.window_capture import WindowImageGrabber


class _Win:
    pass


def test_default_grabber_is_window_only() -> None:
    g = default_grabber(_Win())  # type: ignore[arg-type]
    assert isinstance(g, WindowImageGrabber)
    assert getattr(g, "covered_safe", False) is True


def test_no_factory_defaults_to_a_screen_region_grab() -> None:
    import rsg.bodies.pixel as pixel

    for mod in (capture, pixel):
        src = inspect.getsource(mod)
        assert "else MssGrabber()" not in src
        assert "or MssGrabber()" not in src
