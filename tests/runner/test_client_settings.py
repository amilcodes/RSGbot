"""``rsg settings`` (apply / verify / show / rekey-aim), the options.txt preflight and the
per-profile calibration gate."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from rsg.bodies.pixel.aim import AimGain, AimGainStore
from rsg.core.assets import SyntheticAssetSource
from rsg.core.config import ClientSettingsProfile, PathsConfig, Settings
from rsg.core.errors import RulesetViolation
from rsg.core.observation import F3Readout, Frame, ObsChannel, Observation, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Facing, Vec3
from rsg.perception.calibration.store import CalibrationStore
from rsg.perception.overlay import OverlayContext
from rsg.perception.overlay.synth import SYNTHETIC_LANG, F3Scene, render_f3, scene
from rsg.perception.text import BitmapFont
from rsg.runner import client_settings as cs
from rsg.runner.calibration_gate import CalibrationGateError, calibration_status, ensure_profile_calibration

PRACTICE = ClientSettingsProfile.preset("practice")


def _settings(tmp_path: Path, profile: ClientSettingsProfile = PRACTICE) -> Settings:
    return Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration"), client=profile)


def test_cli_apply_verify_show(tmp_path, monkeypatch, capsys) -> None:
    gd = tmp_path / "game"
    gd.mkdir()
    monkeypatch.setattr("rsg.core.client_options.list_processes", lambda runner=None: [])
    assert cs.main(["verify", "--profile", "practice", "--game-dir", str(gd)]) == cs.EXIT_MISMATCH
    assert cs.main(["apply", "--profile", "practice", "--game-dir", str(gd), "--json"]) == cs.EXIT_OK
    capsys.readouterr()
    assert cs.main(["verify", "--profile", "practice", "--game-dir", str(gd), "--json"]) == cs.EXIT_OK
    rep = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rep["ok"] and rep["calibration_key"] == PRACTICE.calibration_key()
    # the ruleset profile differs in pauseOnLostFocus only
    assert cs.main(["verify", "--profile", "ruleset", "--game-dir", str(gd), "--json"]) == cs.EXIT_MISMATCH
    rep = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert [m["key"] for m in rep["mismatches"]] == ["pauseOnLostFocus"]
    # an explicit profile (what a run hands its child process)
    assert cs.main(["verify", "--profile", "active", "--profile-json", PRACTICE.model_dump_json(), "--game-dir", str(gd)]) == cs.EXIT_OK
    assert cs.main(["show", "--profile", "ruleset"]) == cs.EXIT_OK
    assert "pauseOnLostFocus:true" in capsys.readouterr().out
    assert cs.main(["apply", "--profile", "nope", "--game-dir", str(gd)]) == cs.EXIT_USAGE


def test_cli_apply_refuses_while_the_game_runs(tmp_path, monkeypatch, capsys) -> None:
    gd = tmp_path / "game"
    gd.mkdir()
    monkeypatch.setattr("rsg.core.client_options.list_processes", lambda runner=None: [f"java net.minecraft.client.main.Main --gameDir {gd}"])
    assert cs.main(["apply", "--profile", "ruleset", "--game-dir", str(gd)]) == cs.EXIT_GAME_RUNNING
    assert not (gd / "options.txt").exists()
    assert "refused" in capsys.readouterr().out


def test_options_preflight_runs_a_child_and_refuses_mismatches(tmp_path) -> None:
    seen: list[list[str]] = []

    def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        ok = "--profile-json" in cmd
        rep = {"ok": ok, "checked": 34, "mismatches": [] if ok else [{"key": "fov", "expected": "1.0", "observed": "0.0"}], "path": "x"}
        return subprocess.CompletedProcess(cmd, 0 if ok else 1, json.dumps(rep), "")

    res = cs.options_preflight(tmp_path, PRACTICE, run=run)
    assert res.ok and seen[0][1:4] == ["-m", cs.MODULE, "verify"]
    assert json.loads(seen[0][seen[0].index("--profile-json") + 1])["fov_normal"] == 110
    with pytest.raises(RulesetViolation) as e:
        cs.options_preflight(tmp_path, "ruleset", run=run)
    assert "fov expected '1.0' found '0.0'" in str(e.value)
    assert not cs.options_preflight(tmp_path, "ruleset", run=run, refuse=False).ok


def test_options_preflight_child_process_end_to_end(tmp_path) -> None:
    from rsg.core.client_options import apply_profile

    gd = tmp_path / "game"
    gd.mkdir()
    apply_profile(gd, PRACTICE, processes=lambda: [])
    assert cs.options_preflight(gd, PRACTICE).ok
    with pytest.raises(RulesetViolation):
        cs.options_preflight(gd, ClientSettingsProfile.preset("ruleset"))


def test_rekey_aim_gain(tmp_path) -> None:
    old = ClientSettingsProfile(gui_scale=3, window_width=2880, window_height=1744, render_distance=12, mouse_sensitivity=0.5, gamma=0.0, fov_normal=70)
    store = AimGainStore(tmp_path, "m-test")
    store.save(AimGain(counts_per_degree_yaw=6.6667, counts_per_degree_pitch=6.6667, source="calibrated", samples=30), old)
    r = cs.rekey_aim_gain(tmp_path, "m-test", old.calibration_key(), PRACTICE)
    assert r.written
    g = store.load(PRACTICE)
    assert g is not None and g.profile_key == PRACTICE.calibration_key() and g.counts_per_degree_yaw == pytest.approx(6.6667)
    assert not cs.rekey_aim_gain(tmp_path, "m-test", old.calibration_key(), PRACTICE).written  # exists
    assert not cs.rekey_aim_gain(tmp_path, "m-test", "0123456789abcdef", PRACTICE).written  # no source
    store.save(AimGain(counts_per_degree_yaw=1.0, counts_per_degree_pitch=1.0, source="facts"), ClientSettingsProfile())
    assert "provisional" in cs.rekey_aim_gain(tmp_path, "m-test", ClientSettingsProfile().calibration_key(), PRACTICE).detail


# -- calibration gate -------------------------------------------------------------------------------------------------

STAMP = Stamp(tick=None, wall=0.0)
GAIN = 6.6667  # counts per degree (sensitivity 0.5)


class FakeActuator:
    def __init__(self, body: "FakeBody") -> None:
        self.body = body
        self.gain: AimGain | None = None
        self.tuning = None

    async def turn_counts(self, dx: int, dy: int, *, name: str = "turn") -> None:
        b = self.body
        b.yaw = ((b.yaw + dx / GAIN + 180.0) % 360.0) - 180.0
        b.pitch = max(-90.0, min(90.0, b.pitch + dy / GAIN))


class FakeCapture:
    def __init__(self, frame: Frame) -> None:
        self.frame = frame

    async def grab(self) -> Frame:
        return self.frame


class FakeF3Source:
    def __init__(self, ctx: OverlayContext) -> None:
        self.ctx = ctx


class FakeBody:
    def __init__(self, frame: Frame, ctx: OverlayContext | None) -> None:
        self.yaw, self.pitch = 10.0, 5.0
        self.pos = Vec3(1.5, 64.0, -2.5)
        self.actuator = FakeActuator(self)
        self.capture_source = FakeCapture(frame)
        self._src = FakeF3Source(ctx) if ctx is not None else None

    def source(self, channel: ObsChannel) -> Any:
        return self._src if channel is ObsChannel.F3 else None

    async def observe(self, channels: Any = None) -> Observation:
        f3 = F3Readout(xyz=self.pos, facing=Facing(round(self.yaw, 1), round(self.pitch, 1)))
        return Observation(frame_id=1, stamp=STAMP, body_kind="pixel", readings={ObsChannel.F3: Reading.ok(f3, provenance=Provenance.PIXEL_OVERLAY, stamp=STAMP, source="test.f3")})


@pytest.fixture(scope="module")
def font() -> BitmapFont:
    return BitmapFont.from_assets(SyntheticAssetSource(seed=7, lang=SYNTHETIC_LANG))


def _f3_frame(font: BitmapFont, scale: int) -> Frame:
    px = scene(1280, 720, seed=3, kind="gradient")
    sc = F3Scene(Vec3(1.5, 64, -2.5))
    render_f3(px, font, scale, sc.left_lines(), sc.right_lines())
    return Frame(1, px, 0.0, gui_scale=scale)


async def _nosleep(_: float) -> None:
    return None


async def test_calibration_gate_measures_what_the_profile_lacks(tmp_path, font) -> None:
    prof = PRACTICE.model_copy(update={"window_width": 1280, "window_height": 720})
    st = _settings(tmp_path, prof)
    before = calibration_status(st, "m-test")
    assert before.aim_gain == "missing" and before.overlay == "default" and before.hud_gui == "default" and not before.complete
    body = FakeBody(_f3_frame(font, 3), OverlayContext(font, profile=prof))
    truth = {"pos": [1.5, 64.0, -2.5], "yaw": 370.0, "pitch": 5.0}  # oracle yaw unwrapped: 370 == 10

    async def oracle() -> Any:
        return {**truth, "yaw": body.yaw + 360.0, "pitch": body.pitch}

    rep = await ensure_profile_calibration(body, st, machine_id="m-test", oracle=oracle, sleep=_nosleep)
    acts = {a["action"]: a for a in rep["actions"]}
    assert acts["layout"]["gui_scale"] == 3 and acts["layout"]["oracle_check"] == "agrees"
    assert acts["aim_gain"]["counts_per_degree_yaw"] == pytest.approx(GAIN, rel=0.02)
    assert body.actuator.gain is not None and not body.actuator.gain.provisional
    after = calibration_status(st, "m-test")
    assert after.aim_gain == "calibrated" and after.overlay == "measured" and after.complete
    rec = CalibrationStore(tmp_path / "calibration", "m-test").load(prof)
    assert rec.glyph.gui_scale is None and rec.glyph.font_fingerprint == font.fingerprint  # geometry stays adaptive
    assert rec.layout.chat.background_alpha == 1.0 and rec.layout.subtitles.box_alpha == 1.0  # the profile's text background
    # nothing missing: nothing measured again
    again = await ensure_profile_calibration(body, st, machine_id="m-test", sleep=_nosleep)
    assert again["actions"] == []
    # another profile key starts empty
    assert calibration_status(_settings(tmp_path, ClientSettingsProfile.preset("ruleset")), "m-test").aim_gain == "missing"


async def test_calibration_gate_refuses_a_wrong_gui_scale_or_oracle_disagreement(tmp_path, font) -> None:
    prof = PRACTICE.model_copy(update={"window_width": 1280, "window_height": 720})
    st = _settings(tmp_path, prof)
    with pytest.raises(CalibrationGateError, match="GUI scale 2"):
        await ensure_profile_calibration(FakeBody(_f3_frame(font, 2), OverlayContext(font)), st, machine_id="m-test", sleep=_nosleep)
    body = FakeBody(_f3_frame(font, 3), OverlayContext(font))

    async def wrong() -> Any:
        return {"pos": [5.0, 64.0, -2.5], "yaw": body.yaw, "pitch": body.pitch}

    with pytest.raises(CalibrationGateError, match="disagrees"):
        await ensure_profile_calibration(body, st, machine_id="m-test", oracle=wrong, sleep=_nosleep)
    with pytest.raises(CalibrationGateError, match="no F3 overlay source"):
        await ensure_profile_calibration(FakeBody(_f3_frame(font, 3), None), st, machine_id="m-test", sleep=_nosleep)
    assert calibration_status(st, "m-test").overlay == "default"  # nothing saved on a failure


async def test_ruleset_selftest_calibrates_a_missing_aim_gain(tmp_path, monkeypatch) -> None:
    """run_agent's pixel self-test measures the aim gain when the active profile has none."""
    import rsg.bodies.pixel.selftest as st_mod
    from rsg.runner import wiring

    seen: list[dict[str, Any]] = []

    class Report:
        def model_dump(self, mode: str = "json") -> dict[str, Any]:
            return {}

    class FakeSelfTest:
        def __init__(self, body: Any, settings: Any, ruleset: Any, **kw: Any) -> None:
            seen.append(kw)

        async def run(self, phase: str) -> Report:
            return Report()

    monkeypatch.setattr(st_mod, "PixelSelfTest", FakeSelfTest)
    monkeypatch.setattr(st_mod, "require_selftest_pass", lambda reports, ruleset, facts=None: None)
    monkeypatch.setenv("RSG_MACHINE_ID", "m-test")

    class Bus:
        publish = staticmethod(lambda e: None)

    st = _settings(tmp_path)
    await wiring._pixel_selftest(object(), st, None, None, Bus(), None)  # type: ignore[arg-type]
    assert seen[-1].get("calibrate_aim") is True and seen[-1]["aim_store"].machine_id == "m-test"
    AimGainStore(tmp_path / "calibration", "m-test").save(AimGain(counts_per_degree_yaw=6.6, counts_per_degree_pitch=6.6, source="calibrated"), PRACTICE)
    await wiring._pixel_selftest(object(), st, None, None, Bus(), None)  # type: ignore[arg-type]
    assert "calibrate_aim" not in seen[-1]


def test_client_settings_preflight_publishes_and_refuses(tmp_path, monkeypatch) -> None:
    from rsg.runner import wiring

    events: list[Any] = []

    class Bus:
        def publish(self, e: Any) -> None:
            events.append(e)

    reports: list[dict[str, Any]] = []

    def fake(game_dir: Any, profile: Any, **kw: Any) -> Any:
        assert kw.get("refuse") is False
        return cs.OptionsPreflight(False, 1, reports[-1])

    monkeypatch.setattr(cs, "options_preflight", fake)
    st = Settings(paths=PathsConfig(minecraft_dir=tmp_path), client=PRACTICE)
    reports.append({"ok": False, "checked": 34, "mismatches": [{"key": "fov", "expected": "1.0", "observed": "0.0"}]})
    with pytest.raises(RulesetViolation, match="fov expected"):
        wiring.client_settings_preflight(st, bus=Bus())  # type: ignore[arg-type]
    assert "fov expected" in events[-1].detail
    # no options.txt at all (a client never started in the directory): reported, not refused
    reports.append({"ok": False, "missing_file": True, "path": str(tmp_path / "options.txt")})
    n = len(events)
    res = wiring.client_settings_preflight(st, bus=Bus())  # type: ignore[arg-type]
    assert not res.ok and len(events) == n and "no options.txt" in res.summary()
