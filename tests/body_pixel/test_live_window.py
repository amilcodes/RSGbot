"""Live-window tests (a real 1.16.1 client on this Mac). Skipped unless explicitly enabled.

Enable with ``RSG_LIVE_PIXEL=1`` (plus ``rsg.yaml`` / ``RSG__PATHS__CLIENT_JAR_PATH``), with the
Screen Recording and Accessibility permissions granted, ONE client open in a single-player
world, F3 open, and the window focused when the test starts. The input test turns the camera
a little and back; nothing else is pressed. Uses the VALIDATION mode (no ruleset is claimed).
"""

import os

import pytest

pytestmark = [
    pytest.mark.untested_integration,
    pytest.mark.skipif(not os.environ.get("RSG_LIVE_PIXEL"), reason="needs a live 1.16.1 client window (set RSG_LIVE_PIXEL=1)"),
]


async def test_live_doctor_capture_and_world_selftest():
    from rsg.core.clock import GameClock, PauseController
    from rsg.core.config import Settings
    from rsg.core.events import EventBus
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode
    from rsg.bodies.pixel import build_pixel_body
    from rsg.bodies.pixel.doctor import doctor_checks
    from rsg.bodies.pixel.selftest import PixelSelfTest

    settings = Settings.load()
    reports = doctor_checks(settings)
    assert all(r.availability.value != "not_configured" for r in reports if r.component.startswith("shell.") and r.component != "shell.audio"), reports
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    clock = GameClock()
    clock.start()
    bus = EventBus()
    body = build_pixel_body(settings, rs, clock, bus)
    await body.start()
    try:
        obs = await body.capture()
        assert obs.f3.known, obs.f3.detail
        report = await PixelSelfTest(body, settings, rs, pause=PauseController(rs, clock, body, publish=bus.publish)).run("world")
        print(report.summary())
    finally:
        await body.stop()
