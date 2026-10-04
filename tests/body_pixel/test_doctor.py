"""Doctor checks: Screen Recording / Accessibility, the game window, capture, input, kill switch."""

import numpy as np
import pytest

from rsg.core.availability import Availability, HealthReport
from rsg.core.config import ClientSettingsProfile, InputConfig, PathsConfig, Settings
from rsg.core.errors import NotConfigured
from rsg.bodies.pixel.aim import AimGain, AimGainStore
from rsg.bodies.pixel.doctor import DoctorProbes, doctor_checks, permission_reports, require_permissions
from rsg.shell.fakes import StaticWindowLister, game_window
from rsg.shell.window import PRACTICE_TITLE_MARKER


def probes(*, mac: bool = True, screen: bool | None = True, access: bool | None = True, windows=None, grab=None, pynput: bool = True) -> DoctorProbes:
    return DoctorProbes(
        platform=lambda: mac,
        screen_recording=lambda: screen,
        accessibility=lambda: access,
        lister=lambda: StaticWindowLister(list(windows if windows is not None else [game_window()])),
        event=lambda post: True,
        grab=grab,
        pynput_available=lambda: pynput,
    )


def by(reports: list[HealthReport]) -> dict[str, HealthReport]:
    return {r.component: r for r in reports}


def test_permissions_granted():
    rep = by(permission_reports(probes()))
    assert rep["shell.screen_recording"].availability is Availability.AVAILABLE
    assert rep["shell.accessibility"].availability is Availability.AVAILABLE
    require_permissions(probes())


def test_missing_permissions_say_how_to_grant_them():
    rep = by(permission_reports(probes(screen=False, access=None)))
    assert rep["shell.screen_recording"].availability is Availability.NOT_CONFIGURED
    assert "Screen Recording" in rep["shell.screen_recording"].enable_hint
    assert rep["shell.accessibility"].availability is Availability.UNAVAILABLE
    with pytest.raises(NotConfigured) as e:
        require_permissions(probes(access=False))
    assert "Accessibility" in str(e.value) and "ENABLING.md" in str(e.value)


def test_not_macos():
    rep = permission_reports(probes(mac=False))
    assert [r.availability for r in rep] == [Availability.NOT_CONFIGURED]
    with pytest.raises(NotConfigured):
        require_permissions(probes(mac=False))


def test_full_doctor_on_a_healthy_machine(tmp_path):
    st = Settings(paths=PathsConfig(calibration_dir=tmp_path))
    AimGainStore(tmp_path, "m1").save(AimGain(counts_per_degree_yaw=6.7, counts_per_degree_pitch=6.7, source="calibrated"), st.client)
    grab = lambda region: np.random.default_rng(0).integers(0, 255, (720, 1280, 3), dtype=np.uint8)  # noqa: E731
    rep = by(doctor_checks(st, probes=probes(grab=grab), live=True, machine_id="m1"))
    assert rep["shell.game_window"].availability is Availability.AVAILABLE
    assert rep["shell.test_capture"].availability is Availability.AVAILABLE
    assert rep["shell.input_event"].availability is Availability.UNTESTED  # created, not posted
    assert rep["shell.kill_switch"].availability is Availability.UNTESTED
    assert rep["body_pixel.aim_gain"].availability is Availability.AVAILABLE
    assert rep["shell.audio"].availability is Availability.NOT_CONFIGURED
    assert "body_pixel" not in rep


def test_doctor_reports_window_problems():
    st = Settings()
    rep = by(doctor_checks(st, probes=probes(windows=[])))
    assert rep["shell.game_window"].availability is Availability.UNAVAILABLE
    two = [game_window(window_id=1, pid=1), game_window(window_id=2, pid=2)]
    assert by(doctor_checks(st, probes=probes(windows=two)))["shell.game_window"].availability is Availability.UNAVAILABLE
    practice = [game_window(title=f"Minecraft 1.16.1 | {PRACTICE_TITLE_MARKER}")]
    r = by(doctor_checks(st, probes=probes(windows=practice)))["shell.game_window"]
    assert r.availability is Availability.UNAVAILABLE and "practice" in r.enable_hint
    assert by(doctor_checks(st, probes=probes(windows=practice), ruleset_run=False))["shell.game_window"].availability is Availability.AVAILABLE
    small = Settings(client=ClientSettingsProfile(window_width=1920, window_height=1080))
    assert by(doctor_checks(small, probes=probes()))["shell.game_window"].availability is Availability.DEGRADED


def test_doctor_without_permissions_blocks_the_body():
    rep = by(doctor_checks(Settings(), probes=probes(screen=False, access=False, pynput=True), machine_id="nobody"))
    assert rep["shell.game_window"].availability is Availability.UNAVAILABLE  # titles need Screen Recording
    assert "shell.input_event" not in rep
    assert rep["shell.kill_switch"].availability is Availability.NOT_CONFIGURED
    assert rep["body_pixel.aim_gain"].availability is Availability.NOT_CONFIGURED
    assert rep["body_pixel"].availability is Availability.NOT_CONFIGURED


def test_blank_capture_and_bad_hotkey():
    st = Settings(input=InputConfig(kill_switch_hotkey="k"))
    rep = by(doctor_checks(st, probes=probes(grab=lambda region: np.zeros((720, 1280, 3), np.uint8)), live=True))
    assert rep["shell.test_capture"].availability is Availability.UNAVAILABLE
    assert rep["shell.kill_switch"].availability is Availability.NOT_CONFIGURED


def test_real_probes_never_raise_here():
    """The real permission probes are side-effect free; whatever this machine grants, they report."""
    reports = permission_reports()
    assert reports and all(isinstance(r, HealthReport) for r in reports)
