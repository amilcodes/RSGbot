"""The pre-run self-test over the toy client: every check, both phases, the start gate."""

from dataclasses import dataclass, field
from typing import Any

import pytest

from rsg.core.config import ClientSettingsProfile, PathsConfig, Settings
from rsg.core.errors import RulesetViolation
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.bodies.pixel.aim import AimGainStore
from rsg.bodies.pixel.events import AimCalibrated, SelfTestCompleted
from rsg.core.units import Vec3
from rsg.bodies.pixel.selftest import (
    BASE_REQUIRED_CHECKS,
    CheckStatus,
    PixelSelfTest,
    SelfTestCheck,
    SelfTestReport,
    SettingsNavigationError,
    combined_ok,
    require_selftest_pass,
    required_checks,
    run_settings_procedure,
    summarise,
)
from rsg.bodies.pixel.testing import FakeClient, shared_kit
from rsg.perception.gui.settings_check import settings_plan

FONT_OK = {"glyphs": 94, "f3_charset": True, "fingerprint": "synthetic"}


@dataclass
class ScriptedMenus:
    """A navigator that walks the settings plan like a client would."""

    start: str
    menu: str | None = None
    clicks: list[str] = field(default_factory=list)
    reads: int = 0
    stuck_on: str | None = None

    NEXT = {
        "title.options": "options", "pause_menu.options": "options", "options.video": "video_settings",
        "video_settings.done": "options", "options.controls": "controls", "controls.mouse_settings": "mouse_settings",
        "mouse_settings.done": "controls", "controls.done": "options", "options.sounds": "sound", "sound.done": "options",
    }  # fmt: skip

    def __post_init__(self) -> None:
        self.menu = self.start

    async def current_menu(self) -> str | None:
        return self.menu

    async def click(self, widget: str) -> bool:
        self.clicks.append(widget)
        if widget == self.stuck_on:
            return True  # the click "worked" but nothing changed
        if widget == "options.done":
            self.menu = self.start
        else:
            self.menu = self.NEXT[widget]
        return True

    async def read(self) -> Any:
        self.reads += 1
        return self.menu


@dataclass
class FakeVerification:
    ok: bool

    def summary(self) -> str:
        return "settings verified" if self.ok else "settings NOT verified | mismatch: fov"


class FakeChecker:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.seen: list[Any] = []

    def verify(self, reads: list[Any], profile: ClientSettingsProfile) -> FakeVerification:
        self.seen = list(reads)
        return FakeVerification(self.ok)


async def test_settings_procedure_follows_the_m04_plan():
    nav = ScriptedMenus("title")
    chk = FakeChecker()
    ver = await run_settings_procedure(nav, chk, Settings(), "title")
    assert ver.ok
    assert nav.clicks == [s.widget for s in settings_plan("title") if s.action == "click"]
    assert chk.seen == ["options", "video_settings", "controls", "mouse_settings", "sound"]
    assert nav.menu == "title"


async def test_settings_procedure_stops_on_an_unexpected_screen():
    nav = ScriptedMenus("pause_menu", stuck_on="options.video")
    with pytest.raises(SettingsNavigationError):
        await run_settings_procedure(nav, FakeChecker(), Settings(), "pause_menu")
    with pytest.raises(SettingsNavigationError):
        await run_settings_procedure(ScriptedMenus("title"), FakeChecker(), Settings(), "pause_menu")


async def test_world_phase_passes_on_a_healthy_client(make_rig, tmp_path):
    r = await make_rig()
    pc = r.pause_controller()
    st = PixelSelfTest(r.body, r.settings, r.ruleset, pause=pc, publish=r.bus.publish, font_check=lambda: FONT_OK, settings_checker=FakeChecker(), navigator=ScriptedMenus("pause_menu"))
    report = await st.run()
    assert report.phase == "world" and report.ok, report.summary()
    assert {c.name for c in report.checks} == {"window", "font_atlas", "f3_read", "aim_gain", "input_latency", "capture_rate", "pause_freeze", "settings"}
    cap = report.get("capture_rate")
    assert cap is not None and cap.status is CheckStatus.PASS and not cap.required and cap.metrics["fps"] >= 20  # advisory in the pause tier
    lat = report.get("input_latency")
    assert lat is not None and lat.metrics["returned"] and lat.metrics["latency_ms"] >= 0
    pf = report.get("pause_freeze")
    assert pf is not None and pf.metrics["freeze"] is True
    assert pf.metrics["position_unchanged"] is None  # F3 is unreadable behind the Esc menu: the frames decide
    assert r.client.screen == "in_game" and not r.clock.paused
    ev = r.sink.of(SelfTestCompleted)
    assert ev and ev[-1].ok and not ev[-1].failed
    require_selftest_pass(report, r.ruleset)  # does not raise


async def test_missing_aim_gain_fails_unless_calibrated_now(make_rig, tmp_path):
    r = await make_rig(aim_gain=None, client=FakeClient(shared_kit(), deg_per_count_yaw=0.12, deg_per_count_pitch=0.1))
    base = dict(pause=r.pause_controller(), publish=r.bus.publish, font_check=lambda: FONT_OK, settings_checker=FakeChecker(), navigator=ScriptedMenus("pause_menu"))
    report = await PixelSelfTest(r.body, r.settings, r.ruleset, **base).run("world")
    aim = report.get("aim_gain")
    assert aim is not None and aim.status is CheckStatus.FAIL and not report.ok
    with pytest.raises(RulesetViolation):
        require_selftest_pass(report, r.ruleset)
    store = AimGainStore(tmp_path / "gains", "test-machine")
    base["navigator"] = ScriptedMenus("pause_menu")
    report = await PixelSelfTest(r.body, r.settings, r.ruleset, aim_store=store, calibrate_aim=True, **base).run("world")
    assert report.ok, report.summary()
    saved = store.load(r.settings.client)
    assert saved is not None and saved.counts_per_degree_yaw == pytest.approx(1 / 0.12, rel=0.01)
    assert saved.counts_per_degree_pitch == pytest.approx(1 / 0.1, rel=0.01)
    assert r.sink.of(AimCalibrated)


async def test_failures_are_reported_not_raised(make_rig, tmp_path):
    big = Settings(paths=PathsConfig(calibration_dir=tmp_path), client=ClientSettingsProfile(window_width=1920, window_height=1080))
    r = await make_rig(settings=big)
    r.client.f3 = False  # debug screen closed
    report = await PixelSelfTest(r.body, r.settings, r.ruleset, pause=r.pause_controller(), navigator=ScriptedMenus("pause_menu"), settings_checker=FakeChecker(ok=False)).run("world")
    st = {c.name: c.status for c in report.checks}
    assert st["window"] is CheckStatus.FAIL  # frame 1280x720, profile says 1920x1080
    assert st["font_atlas"] is CheckStatus.NOT_CONFIGURED  # no client jar configured
    assert st["f3_read"] is CheckStatus.FAIL
    assert st["settings"] is CheckStatus.FAIL
    assert not report.ok
    assert "FAIL" in summarise([report])


async def test_realtime_tier_skips_the_pause_and_needs_the_title_phase(make_rig):
    rs = Ruleset.ruleset_run(TimingTier.REALTIME)
    r = await make_rig(ruleset=rs)
    world = await PixelSelfTest(r.body, r.settings, rs, pause=r.pause_controller(), font_check=lambda: FONT_OK).run("world")
    assert world.get("pause_freeze").status is CheckStatus.SKIPPED and not world.get("pause_freeze").required
    assert world.get("settings").status is CheckStatus.SKIPPED and not world.ok
    r.client.screen = "title"
    title = await PixelSelfTest(r.body, r.settings, rs, font_check=lambda: FONT_OK, settings_checker=FakeChecker(), navigator=ScriptedMenus("title")).run()
    assert title.phase == "title" and title.ok
    ok, missing = combined_ok([title, world])
    assert ok and not missing
    require_selftest_pass([title, world], rs)
    with pytest.raises(RulesetViolation):
        require_selftest_pass([world], rs)


def test_the_gate_only_binds_ruleset_runs():
    bad = SelfTestReport(phase="world", tier="pause", variant="esc_menu", checks=(SelfTestCheck(name="f3_read", status=CheckStatus.FAIL, required=True),), duration_s=0.1)
    require_selftest_pass(bad, Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    with pytest.raises(RulesetViolation):
        require_selftest_pass(bad, Ruleset.ruleset_run())
    with pytest.raises(RulesetViolation):
        require_selftest_pass([], Ruleset.ruleset_run())


def _report(phase: str, tier: str, names: set[str], variant: str | None = "esc_menu") -> SelfTestReport:
    checks = tuple(SelfTestCheck(name=n, status=CheckStatus.PASS, required=True) for n in sorted(names))
    return SelfTestReport(phase=phase, tier=tier, variant=variant, checks=checks, duration_s=0.1)


def test_the_gate_derives_what_must_pass_from_the_ruleset():
    pause_run = Ruleset.ruleset_run()
    realtime_run = Ruleset.ruleset_run(TimingTier.REALTIME)
    assert required_checks(pause_run) == BASE_REQUIRED_CHECKS | {"pause_freeze"}
    assert required_checks(realtime_run) == BASE_REQUIRED_CHECKS | {"capture_rate"}
    title_only = _report("title", "pause", {"window", "font_atlas", "settings"})
    assert title_only.ok and combined_ok([title_only])[0]  # it passes what IT marked required ...
    with pytest.raises(RulesetViolation, match="no world-phase report"):
        require_selftest_pass(title_only, pause_run)  # ... but not what the run needs
    full = _report("world", "pause", set(required_checks(pause_run)))
    require_selftest_pass([title_only, full], pause_run)
    no_pause_check = _report("world", "pause", set(BASE_REQUIRED_CHECKS))
    with pytest.raises(RulesetViolation, match="pause_freeze"):
        require_selftest_pass(no_pause_check, pause_run)


def test_the_gate_rejects_reports_from_another_tier_or_an_unallowed_variant():
    pause_run = Ruleset.ruleset_run()
    realtime_world = _report("world", "realtime", set(BASE_REQUIRED_CHECKS) | {"capture_rate", "pause_freeze"}, variant=None)
    with pytest.raises(RulesetViolation, match="realtime tier"):
        require_selftest_pass(realtime_world, pause_run)
    f3esc = _report("world", "pause", set(required_checks(pause_run)), variant="f3_esc")
    with pytest.raises(RulesetViolation, match="f3_esc"):
        require_selftest_pass(f3esc, pause_run)  # V20 not validated: only the Esc menu
    assert "FAILED" in summarise([f3esc], pause_run) and "PASSED" in summarise([f3esc])


@pytest.mark.parametrize("variant", ["esc_menu", "f3_esc"])
async def test_pause_freeze_reads_the_position_inside_the_pause(make_rig, variant):
    # the player drifts every running tick: readings before / after the pause differ, but the
    # pause itself froze the world and must pass
    from rsg.core.clock import PauseVariant

    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    r = await make_rig(ruleset=rs, client=FakeClient(shared_kit(), drift_per_tick=Vec3(0.0, 0.0, 0.25)))
    pc = r.pause_controller(preferred_variant=PauseVariant(variant), pause_frame_validated=True)
    check = await PixelSelfTest(r.body, r.settings, rs, pause=pc, font_check=lambda: FONT_OK).check_pause()
    assert check.status is CheckStatus.PASS, check.detail
    assert check.metrics["freeze"] is True
    # F3+Esc leaves F3 readable: both readings inside the pause agree; behind the Esc menu it is unreadable
    assert check.metrics["position_unchanged"] is (True if variant == "f3_esc" else None)
